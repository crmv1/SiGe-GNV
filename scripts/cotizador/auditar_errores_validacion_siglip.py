"""Coteja errores de validación v10 con SHA y decisiones humanas, solo lectura."""
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import joblib
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from optimizar_clasificadores_siglip import matrix, sha256, validate_split


def main():
    repo = Path(__file__).resolve().parents[2]
    dataset = repo / "docs/cotizador-dataset/prioritario-10-20261207-v10-reconciled"
    state = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset/dataset-mision-10-20261207"
    raw = (dataset / "splits.json").read_bytes()
    data = json.loads(raw)
    validate_split(data)
    val = data["val"]
    labels = data["labels"]
    y = np.asarray([labels.index(r["modelo"]) for r in val])
    x, audit = matrix("siglip", val)
    bundle = joblib.load(state / "siglip-classifiers-v10-fixed-c3/best-validation-candidate.joblib")
    if bundle["identity"]["dataset_split_sha256"] != sha256(raw):
        raise RuntimeError("El artefacto no corresponde al corte v10")
    estimator = bundle["model"]
    local = estimator.predict_proba(x)
    probs = np.zeros((len(val), len(labels)), dtype=np.float64)
    for col, class_id in enumerate(estimator.classes_):
        probs[:, int(class_id)] = local[:, col]
    pred = probs.argmax(1)
    top = np.argsort(probs, axis=1)[:, ::-1][:, :3]
    decisions_path = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset/decisiones.sqlite"
    human = {}
    if decisions_path.is_file():
        with sqlite3.connect(decisions_path.as_uri() + "?mode=ro", uri=True, timeout=20) as db:
            columns = {r[1] for r in db.execute("PRAGMA table_info(identidad_revision)")}
            if {"sha", "decision", "modelo"} <= columns:
                for sha, modelo, decision in db.execute("SELECT sha,modelo,decision FROM identidad_revision"):
                    human.setdefault(str(sha).lower(), []).append({"modelo": modelo, "decision": decision})

    target = {"Toyota Corolla", "Hyundai Accent", "Suzuki Alto", "Mazda Familia", "Nissan Sunny"}
    errors = []
    counts = Counter()
    for i, row in enumerate(val):
        actual, predicted = labels[y[i]], labels[pred[i]]
        if actual == predicted or actual not in target:
            continue
        digest = row["sha256"].lower()
        record = {
            "actual": actual, "predicted": predicted, "top3": [
                {"label": labels[int(j)], "score": float(probs[i, j])} for j in top[i]],
            "sha256": digest, "path": row.get("path") or row.get("archivo"),
            "group": row.get("grupo"), "source": row.get("fuente"),
            "author": row.get("autor"), "license": row.get("licencia"),
            "label_status": row.get("estado_etiqueta"), "review_origin": row.get("origen_revision"),
            "reviewed": row.get("revisada"), "human_decisions_readonly": human.get(digest, []),
            "label_was_modified": False,
        }
        errors.append(record)
        counts[(actual, predicted)] += 1
    errors.sort(key=lambda r: (-r["top3"][0]["score"], r["actual"], r["sha256"]))
    out = state / "auditoria-errores-validacion-v10"
    out.mkdir(parents=True, exist_ok=True)
    (out / "errores.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in errors), encoding="utf-8")
    result = {
        "dataset_split_sha256": sha256(raw), "rows_val": len(val), "test_read": False,
        "embedding_audit": audit, "target_classes": sorted(target), "target_errors": len(errors),
        "confusions": [{"actual": a, "predicted": p, "count": n} for (a,p),n in sorted(counts.items())],
        "human_approval_rows_found": sum(bool(r["human_decisions_readonly"]) for r in errors),
        "human_decisions_modified": 0, "label_changes": 0,
        "records": str(out / "errores.jsonl"),
    }
    (out / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
