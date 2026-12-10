"""Valida calibración por clase con StratifiedGroupKFold sobre v10 validation."""
import json, os, sys, time
import argparse
from pathlib import Path
from datetime import datetime

import joblib
import numpy as np
from joblib import dump
from sklearn.metrics import accuracy_score, f1_score
from sklearn.model_selection import StratifiedGroupKFold

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from optimizar_clasificadores_siglip import matrix, sha256, validate_split


def measure(probs, y, labels, accept):
    pred = probs.argmax(1)
    truth = np.asarray(labels)[y]
    guess = np.asarray(labels)[pred]
    unknown = labels.index("__desconocido__")
    return {
        "accuracy": float(accuracy_score(y, pred)),
        "macro_f1": float(f1_score(y, pred, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "coverage": float(accept.mean()), "accepted_count": int(accept.sum()),
        "accepted_precision": float((guess[accept] == truth[accept]).mean()) if accept.any() else None,
        "unknown_false_accept_rate": float(accept[y == unknown].mean()) if np.any(y == unknown) else None,
        "n": int(len(y)),
    }


def options_for_class(probs, y, class_id, threshold_values, margins, precision_min=.95):
    pred = probs.argmax(1)
    rank = np.sort(probs, axis=1)
    top = rank[:, -1]
    margin = rank[:, -1] - rank[:, -2]
    rows = pred == class_id
    options = [{"threshold": 1.01, "margin": 1.01, "count": 0, "correct": 0, "unknown_false": 0}]
    for t in threshold_values:
        for m in margins:
            mask = rows & (top >= t) & (margin >= m)
            count = int(mask.sum())
            if not count:
                continue
            correct = int((y[mask] == class_id).sum())
            if correct / count < precision_min:
                continue
            options.append({"threshold": float(t), "margin": float(m), "count": count,
                            "correct": correct, "unknown_false": int((mask & (y != class_id) & (y == unknown_id)).sum())})
    # Remove identical and dominated options; fewer options keep the small DP fast.
    best = {}
    for o in options:
        key = (o["count"], o["unknown_false"])
        if key not in best or (o["correct"], -o["threshold"], -o["margin"]) > (best[key]["correct"], -best[key]["threshold"], -best[key]["margin"]):
            best[key] = o
    kept = []
    for o in best.values():
        if any(q["count"] >= o["count"] and q["unknown_false"] <= o["unknown_false"]
               and (q["count"] > o["count"] or q["unknown_false"] < o["unknown_false"])
               for q in best.values()):
            continue
        kept.append(o)
    return kept


def fit_gate(probs, y, labels, predicted_classes, precision_min=.95, far_max=.05):
    global unknown_id
    unknown_id = labels.index("__desconocido__")
    n_unknown = int((y == unknown_id).sum())
    budget = int(np.floor(far_max * n_unknown))
    threshold_values = np.round(np.arange(.30, 1.001, .01), 2)
    margins = (.00, .02, .05, .08, .12, .16, .20, .25, .30, .40, .50, .60, .75)
    states = {0: (0, 0, [])}  # unknown false accepts -> accepted count, correct count, choices
    per_class = {}
    for class_id in predicted_classes:
        options = options_for_class(probs, y, class_id, threshold_values, margins, precision_min)
        per_class[str(labels[class_id])] = options
        next_states = {}
        for fp, (count, correct, chosen) in states.items():
            for option in options:
                fp2 = fp + option["unknown_false"]
                if fp2 > budget:
                    continue
                candidate = (count + option["count"], correct + option["correct"], chosen + [option])
                prior = next_states.get(fp2)
                if prior is None or candidate[:2] > prior[:2]:
                    next_states[fp2] = candidate
        states = next_states
    if not states:
        raise RuntimeError("No hubo configuración por clase que respetara la tasa de desconocidos")
    fp, (count, correct, chosen) = max(states.items(), key=lambda item: (item[1][0], item[1][1], -item[0]))
    mapping = {}
    for class_id, choice in zip(predicted_classes, chosen):
        mapping[class_id] = (choice["threshold"], choice["margin"])
    return mapping, {"accepted_calibration": count, "correct_calibration": correct,
                     "unknown_false_calibration": fp, "unknown_budget": budget,
                     "precision_min_per_predicted_class": precision_min,
                     "per_class_options": per_class}


def gate_mask(probs, predicted_classes, mapping):
    pred = probs.argmax(1)
    ranks = np.sort(probs, axis=1)
    confidence, margin = ranks[:, -1], ranks[:, -1] - ranks[:, -2]
    mask = np.zeros(len(probs), dtype=bool)
    for class_id in predicted_classes:
        t, m = mapping[class_id]
        mask |= (pred == class_id) & (confidence >= t) & (margin >= m)
    return mask


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--precision-min", type=float, default=.95)
    parser.add_argument("--unknown-far-max", type=float, default=.05)
    parser.add_argument("--candidate-out", type=Path,
                         help="Opcional: guarda un artefacto versionado con la regla ajustada en toda validation.")
    args = parser.parse_args()
    if not .90 <= args.precision_min <= 1 or not 0 <= args.unknown_far_max <= .1:
        raise ValueError("Calibration bounds outside reviewed safe range")
    started = time.perf_counter()
    repo = Path(__file__).resolve().parents[2]
    dataset = repo / "docs/cotizador-dataset/prioritario-10-20261207-v10-reconciled"
    state = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset/dataset-mision-10-20261207"
    raw = (dataset / "splits.json").read_bytes()
    data = json.loads(raw); validate_split(data)
    labels, rows = data["labels"], data["val"]
    y = np.asarray([labels.index(r["modelo"]) for r in rows], dtype=np.int64)
    groups = np.asarray([r.get("grupo") or r["sha256"] for r in rows])
    x, audit = matrix("siglip", rows)
    bundle = joblib.load(state / "siglip-classifiers-v10-fixed-c3/best-validation-candidate.joblib")
    if bundle["identity"]["dataset_split_sha256"] != sha256(raw):
        raise RuntimeError("Artefacto v10 y particiones no coinciden")
    local = bundle["model"].predict_proba(x)
    probs = np.zeros((len(rows), len(labels)), dtype=np.float64)
    for col, class_id in enumerate(bundle["model"].classes_):
        probs[:, int(class_id)] = local[:, col]
    classes = [i for i, label in enumerate(labels) if label != "__desconocido__"]
    baseline_accept = gate_mask(probs, classes, {i: (bundle["threshold"], bundle["margin"]) for i in classes})
    splitter = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)
    calibrated_accept = np.zeros(len(rows), dtype=bool)
    fold_results = []
    for fold, (cal_idx, eval_idx) in enumerate(splitter.split(x, y, groups), 1):
        gate, audit_gate = fit_gate(probs[cal_idx], y[cal_idx], labels, classes,
                                    precision_min=args.precision_min, far_max=args.unknown_far_max)
        calibrated_accept[eval_idx] = gate_mask(probs[eval_idx], classes, gate)
        fixed = gate_mask(probs[eval_idx], classes, {i: (bundle["threshold"], bundle["margin"]) for i in classes})
        fold_results.append({"fold": fold, "calibration_n": len(cal_idx), "evaluation_n": len(eval_idx),
                             "calibration_gate": {labels[i]: list(v) for i, v in gate.items()},
                             "calibration_gate_audit": audit_gate,
                             "fixed_global_gate_metrics": measure(probs[eval_idx], y[eval_idx], labels, fixed),
                             "per_class_gate_metrics": measure(probs[eval_idx], y[eval_idx], labels,
                                                                gate_mask(probs[eval_idx], classes, gate))})
    final = {"created": datetime.now().astimezone().isoformat(), "dataset": str(dataset),
             "split_sha256": sha256(raw), "strategy": "5-fold StratifiedGroupKFold on validation; class-specific confidence/margin with calibration constraints selected via DP",
             "calibration_constraints": {"per_class_precision_min": args.precision_min,
                                         "unknown_far_max": args.unknown_far_max},
             "train_rows": len(data["train"]), "val_rows": len(rows), "test_read": False,
             "human_decisions_modified": 0, "embeddings": audit,
             "fixed_global_gate_cv_metrics": measure(probs, y, labels, baseline_accept),
             "per_class_gate_cv_metrics": measure(probs, y, labels, calibrated_accept),
             "folds": fold_results, "runtime_seconds": time.perf_counter() - started,
             "published": False}
    if args.candidate_out:
        gate, audit_gate = fit_gate(probs, y, labels, classes,
                                    precision_min=args.precision_min, far_max=args.unknown_far_max)
        final_accept = gate_mask(probs, classes, gate)
        calibrated_bundle = dict(bundle)
        calibrated_bundle["thresholds_by_class"] = {
            labels[i]: {"threshold": value[0], "margin": value[1]} for i, value in gate.items()
        }
        calibrated_bundle["gate_calibration"] = {
            "method": "class-specific confidence and margin thresholds",
            "split_sha256": sha256(raw), "validation_precision_min": args.precision_min,
            "validation_unknown_far_max": args.unknown_far_max,
            "calibration_audit": audit_gate,
            "validation_metrics_in_sample": measure(probs, y, labels, final_accept),
            "cross_validated_metrics": final["per_class_gate_cv_metrics"],
        }
        candidate = args.candidate_out.resolve()
        if candidate.exists():
            raise FileExistsError(f"No se sobrescribe un artefacto de calibraciÃ³n: {candidate}")
        candidate.parent.mkdir(parents=True, exist_ok=True)
        temp_candidate = candidate.with_suffix(candidate.suffix + ".tmp")
        dump(calibrated_bundle, temp_candidate, compress=3)
        os.replace(temp_candidate, candidate)
        final["candidate_artifact"] = str(candidate)
        final["candidate_in_sample_gate_metrics"] = calibrated_bundle["gate_calibration"]["validation_metrics_in_sample"]
    suffix = f"p{int(args.precision_min*1000):03d}-far{int(args.unknown_far_max*1000):03d}"
    name = f"calibracion-clase-{suffix}-candidate-cv.json" if args.candidate_out else f"calibracion-clase-{suffix}-cv.json"
    out = state / "siglip-classifiers-v10-fixed-c3" / name
    if out.exists():
        raise FileExistsError(f"No se sobrescribe una calibracion anterior: {out}")
    tmp = out.with_suffix(".json.tmp"); tmp.write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8"); os.replace(tmp, out)
    print(json.dumps({"status": "complete", "fixed": final["fixed_global_gate_cv_metrics"],
                      "per_class": final["per_class_gate_cv_metrics"], "test_read": False,
                      "published": False, "output": str(out)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
