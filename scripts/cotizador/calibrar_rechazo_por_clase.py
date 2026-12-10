"""Analiza umbrales de abstencion por clase usando solo validation; no modifica pesos."""
import argparse
import json
import os
import sys
from pathlib import Path

import joblib
import numpy as np

from optimizar_clasificadores_siglip import UNKNOWN, matrix, validate_split


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = json.loads((args.dataset / "splits.json").read_bytes())
    validate_split(data)
    labels, val = data["labels"], data["val"]
    unknown = labels.index(UNKNOWN)
    truth = np.asarray([labels.index(r["modelo"]) for r in val], dtype=np.int64)
    features, audit = matrix("siglip", val)
    bundle = joblib.load(args.bundle)
    if bundle.get("identity", {}).get("dataset_split_sha256") != __import__("hashlib").sha256((args.dataset / "splits.json").read_bytes()).hexdigest():
        raise RuntimeError("El artefacto no corresponde al SHA de particiones indicado")
    estimator = bundle["model"]
    local = np.asarray(estimator.predict_proba(features), dtype=np.float64)
    probs = np.zeros((len(val), len(labels)), dtype=np.float64)
    for col, class_id in enumerate(estimator.classes_):
        probs[:, int(class_id)] = local[:, col]
    ranked = np.sort(probs, axis=1)
    top = probs.argmax(axis=1)
    conf = ranked[:, -1]
    margin = ranked[:, -1] - ranked[:, -2]
    baseline_mask = (conf >= bundle["threshold"]) & (margin >= bundle["margin"]) & (top != unknown)

    # Dynamic programming: each predicted class selects at most one (threshold, margin)
    # pair. Each class must reach 95% precision on validation; total unknown FAR <= 5%.
    unknown_rows = truth == unknown
    far_budget = int(np.floor(0.05 * int(unknown_rows.sum())))
    per_class_options = []
    grid_t = np.round(np.arange(0.30, 0.991, 0.01), 2)
    grid_m = (0.02, 0.05, 0.08, 0.12, 0.16, 0.20, 0.25, 0.30, 0.40)
    for class_id, label in enumerate(labels):
        if class_id == unknown:
            continue
        candidates = {(0, 0): {"threshold": 1.01, "margin": 1.01, "count": 0, "correct": 0, "false_unknown": 0}}
        rows_for_class = top == class_id
        for threshold in grid_t:
            for gap in grid_m:
                mask = rows_for_class & (conf >= threshold) & (margin >= gap)
                count = int(mask.sum())
                if not count:
                    continue
                correct = int((truth[mask] == class_id).sum())
                if correct / count < 0.95:
                    continue
                false_unknown = int((mask & unknown_rows).sum())
                key = (count, false_unknown)
                record = {"threshold": float(threshold), "margin": float(gap), "count": count,
                          "correct": correct, "false_unknown": false_unknown,
                          "precision": correct / count}
                if key not in candidates or record["precision"] > candidates[key]["precision"]:
                    candidates[key] = record
        per_class_options.append((class_id, label, list(candidates.values())))

    # dp[false_unknown] = (accepted count, choices)
    dp = {0: (0, {})}
    for class_id, label, options in per_class_options:
        nxt = {}
        for used, (total, choices) in dp.items():
            for option in options:
                budget = used + option["false_unknown"]
                if budget > far_budget:
                    continue
                candidate = (total + option["count"], {**choices, label: option})
                if budget not in nxt or candidate[0] > nxt[budget][0]:
                    nxt[budget] = candidate
        dp = nxt
    best_budget, (best_count, gates) = max(dp.items(), key=lambda item: item[1][0])
    calibrated_mask = np.zeros(len(val), dtype=bool)
    for class_id, label, _ in per_class_options:
        gate = gates[label]
        calibrated_mask |= ((top == class_id) & (conf >= gate["threshold"]) & (margin >= gate["margin"]))

    def measure(mask):
        accepted = int(mask.sum())
        return {"accepted": accepted, "coverage": accepted / len(val),
                "accepted_precision": float((top[mask] == truth[mask]).mean()) if accepted else None,
                "unknown_false_accept_rate": float(mask[unknown_rows].mean()) if unknown_rows.any() else 0.0,
                "unknown_false_accept_count": int(mask[unknown_rows].sum())}

    result = {"dataset": str(args.dataset.resolve()),
              "split_sha256": __import__("hashlib").sha256((args.dataset / "splits.json").read_bytes()).hexdigest(),
              "bundle": str(args.bundle.resolve()), "bundle_sha256": __import__("hashlib").sha256(args.bundle.read_bytes()).hexdigest(),
              "validation_rows": len(val), "validation_unknown_rows": int(unknown_rows.sum()),
              "embedding_audit": audit, "test_read": False, "weights_modified": False,
              "method": "per-predicted-class threshold+margin, per-class precision >=0.95, unknown FAR <=0.05; validation-only DP",
              "baseline_global_gate": {"threshold": bundle["threshold"], "margin": bundle["margin"], **measure(baseline_mask)},
              "per_class_gate": gates, "unknown_false_accept_budget": far_budget,
              "class_gate": measure(calibrated_mask),
              "note": "Metrica seleccionada en validation; optimista por ajuste en el mismo corte. No es prueba independiente."}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.output.with_suffix(args.output.suffix + ".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, args.output)
    print(json.dumps({"output": str(args.output), "baseline": result["baseline_global_gate"],
                      "class_gate": result["class_gate"], "test_read": False}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
