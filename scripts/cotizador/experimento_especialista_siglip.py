"""Prueba un reranker de confusiones prioritarias sobre embeddings SigLIP ya existentes.

Lee exclusivamente train/val del corte v10; nunca consulta test ni cambia etiquetas.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
from sklearn.svm import SVC

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from optimizar_clasificadores_siglip import matrix, metrics, sha256, validate_split  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        raise FileExistsError(f"No se sobrescribe un experimento anterior: {args.output}")
    t0 = time.perf_counter()
    raw = (args.dataset / "splits.json").read_bytes()
    data = json.loads(raw)
    validate_split(data)
    labels = data["labels"]
    tr, va = data["train"], data["val"]
    train_y = np.asarray([labels.index(r["modelo"]) for r in tr], dtype=np.int64)
    val_y = np.asarray([labels.index(r["modelo"]) for r in va], dtype=np.int64)
    x_train, train_audit = matrix("siglip", tr)
    x_val, val_audit = matrix("siglip", va)
    baseline = joblib.load(args.baseline)
    if baseline.get("kind") != "sklearn_pipeline" or baseline.get("identity", {}).get("dataset_split_sha256") != sha256(raw):
        raise RuntimeError("El artefacto v10 no coincide con el corte validado")
    classes = list(baseline["model"].classes_)
    baseline_raw = baseline["model"].predict_proba(x_val)
    base = np.zeros((len(va), len(labels)), dtype=np.float64)
    for col, label in enumerate(classes):
        base[:, int(label)] = baseline_raw[:, col]
    baseline_metrics = metrics(type("P", (), {"classes_": np.arange(len(labels)), "predict_proba": lambda self, _: base})(), x_val, val_y, labels)

    focus_names = ["Toyota Corolla", "Hyundai Accent", "Toyota Vitz", "Nissan Sunny", "Mazda Familia", "Suzuki Alto", "__desconocido__"]
    focus = np.asarray([labels.index(n) for n in focus_names], dtype=np.int64)
    train_mask = np.isin(train_y, focus)
    val_mask = np.isin(val_y, focus)
    sy = train_y[train_mask]
    if set(sy.tolist()) != set(focus.tolist()):
        raise RuntimeError("El subgrupo no contiene todas las clases previstas")

    reports = []
    args.output.mkdir(parents=True, exist_ok=True)
    # Variantes limitadas a una hipótesis: el especialista atiende una confusión
    # conocida y mezcla su distribución solo dentro de ese grupo.
    for c, class_weight in ((0.5, None), (3.0, None), (0.5, "balanced"), (3.0, "balanced")):
        specialist = SVC(C=c, kernel="rbf", probability=True, class_weight=class_weight,
                         random_state=42, cache_size=192)
        specialist.fit(x_train[train_mask], sy)
        local_probs = specialist.predict_proba(x_val)
        aligned = np.zeros((len(va), len(labels)), dtype=np.float64)
        for col, label in enumerate(specialist.classes_):
            aligned[:, int(label)] = local_probs[:, col]
        mix_candidates = []
        for alpha in (0.25, 0.5, 0.75, 1.0):
            probs = base.copy()
            base_mass = probs[:, focus].sum(axis=1, keepdims=True)
            spec_local = aligned[:, focus]
            spec_sum = spec_local.sum(axis=1, keepdims=True)
            spec_local = np.divide(spec_local, spec_sum, out=np.zeros_like(spec_local), where=spec_sum > 0)
            probs[:, focus] = base_mass * ((1.0 - alpha) * np.divide(
                probs[:, focus], base_mass, out=np.zeros_like(probs[:, focus]), where=base_mass > 0
            ) + alpha * spec_local)
            # Leave all probabilities outside the specialist cluster untouched.
            adapter = type("P", (), {"classes_": np.arange(len(labels)), "predict_proba": lambda self, _x, p=probs: p})()
            m = metrics(adapter, x_val, val_y, labels)
            mix_candidates.append({"alpha": alpha, "metrics": m})
        best = max(mix_candidates, key=lambda z: (z["metrics"]["macro_f1"], z["metrics"]["accuracy"], z["metrics"]["coverage"]))
        reports.append({"C": c, "class_weight": class_weight, "focus_classes": focus_names,
                        "focus_train_rows": int(train_mask.sum()), "focus_val_rows": int(val_mask.sum()),
                        "variants": mix_candidates, "best": best})
        print(json.dumps({"C": c, "class_weight": class_weight, "alpha": best["alpha"],
                          "accuracy": best["metrics"]["accuracy"], "macro_f1": best["metrics"]["macro_f1"],
                          "coverage": best["metrics"]["coverage"], "accepted_precision": best["metrics"]["accepted_precision"]}), flush=True)

    best_run = max(reports, key=lambda r: (r["best"]["metrics"]["macro_f1"], r["best"]["metrics"]["accuracy"], r["best"]["metrics"]["coverage"]))
    summary = {
        "created": datetime.now().astimezone().isoformat(), "hypothesis": "specialist reranks only a documented confusion cluster; preserves base probability mass outside it",
        "dataset": str(args.dataset.resolve()), "split_sha256": sha256(raw), "train_rows": len(tr), "val_rows": len(va),
        "test_read": False, "published": False, "decisions_modified": False,
        "embeddings": {"train": train_audit, "val": val_audit},
        "baseline_v10": baseline_metrics, "specialists": reports, "best_validation_variant": best_run,
        "best_improves_macro_f1": best_run["best"]["metrics"]["macro_f1"] > baseline_metrics["macro_f1"],
        "runtime_seconds": time.perf_counter() - t0,
        "baseline_sha256": sha256(args.baseline),
    }
    temp = args.output / "summary.json.tmp"
    temp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, args.output / "summary.json")
    print(json.dumps({"status": "complete", "selected": {"C": best_run["C"], "class_weight": best_run["class_weight"], "alpha": best_run["best"]["alpha"]},
                      "baseline_accuracy": baseline_metrics["accuracy"], "baseline_macro_f1": baseline_metrics["macro_f1"],
                      "best_accuracy": best_run["best"]["metrics"]["accuracy"], "best_macro_f1": best_run["best"]["metrics"]["macro_f1"],
                      "test_read": False, "summary": str(args.output / "summary.json")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
