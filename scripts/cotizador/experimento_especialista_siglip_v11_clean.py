"""Entrena un reranker especializado con embeddings train y mide solo validation.

Los vectores se consultan por SHA exacto. El artefacto es exploratorio y nunca
reemplaza el modelo congelado ni vuelve a evaluar el holdout independiente.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
from sklearn.metrics import (accuracy_score, classification_report,
                             confusion_matrix, f1_score)
from sklearn.svm import SVC

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
STATE = ROOT / "dataset-mision-10-20261207"
DATASET = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-opencode-v2-clean"
OUT = STATE / "siglip-specialist-v11-opencode-v2-20261207"
EMBED_DB = ROOT / "siglip.sqlite"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
FOCUS_NAMES = ["Toyota Corolla", "Hyundai Accent", "Toyota Vitz", "Nissan Sunny",
               "Mazda Familia", "Suzuki Alto", "__desconocido__"]
UNKNOWN = "__desconocido__"


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def load_exact(rows: list[dict]) -> tuple[np.ndarray, dict]:
    """Read exact train/validation keys in indexed batches, never scan test rows.

    The cache can contain several label-version keys for one image SHA. They
    must all contain the same image vector; cached labels are reported, never
    used. Supervision comes only from the clean split.
    """
    wanted = {row["sha256"].lower(): row for row in rows}
    found: dict[str, np.ndarray] = {}
    stale_labels = Counter()
    stale_examples = []
    duplicate_entries = 0
    with sqlite3.connect(EMBED_DB.as_uri() + "?mode=ro", uri=True, timeout=30) as db:
        for digest, row in wanted.items():
            prefix = f"{REVISION}:{digest}:"
            upper = prefix + "\uffff"
            matches = db.execute("SELECT key, vector FROM vectores WHERE key >= ? AND key < ?",
                                 (prefix, upper)).fetchall()
            if not matches:
                continue
            for key, blob in matches:
                stored_revision, stored_sha, cached_label = key.split(":", 2)
                if stored_revision != REVISION or stored_sha != digest:
                    raise RuntimeError("La consulta de rango devolvió una clave no solicitada")
                value = np.frombuffer(blob, dtype="<f4").copy()
                if value.shape != (768,) or not np.isfinite(value).all():
                    raise RuntimeError(f"Embedding inválido para SHA {digest}")
                if cached_label != row["modelo"]:
                    stale_labels[f"{cached_label} -> {row['modelo']}"] += 1
                    if len(stale_examples) < 25:
                        stale_examples.append({"sha256": digest, "cached_label": cached_label,
                                               "clean_split_label": row["modelo"]})
                if digest in found:
                    duplicate_entries += 1
                    if not np.allclose(found[digest], value, rtol=0, atol=1e-4):
                        raise RuntimeError(f"Vectores cacheados conflictivos para SHA {digest}")
                else:
                    found[digest] = value
    missing = sorted(set(wanted) - set(found))
    if missing:
        raise RuntimeError(f"Faltan embeddings exactos para {len(missing)} SHA train/validation; ejemplo {missing[:3]}")
    digests = [row["sha256"].lower() for row in rows]
    if len(set(digests)) != len(rows):
        raise RuntimeError("SHA duplicado en las filas solicitadas")
    return np.stack([found[d] for d in digests]).astype(np.float32), {
        "rows": len(rows), "requested_sha_count": len(digests),
        "sha_order_sha256": sha_bytes("\n".join(digests).encode()),
        "engine_revision": REVISION, "stale_cache_label_count": sum(stale_labels.values()),
        "stale_cache_label_pairs": dict(stale_labels), "stale_cache_label_examples": stale_examples,
        "duplicate_cache_key_entries": duplicate_entries,
    }


def evaluate(probs: np.ndarray, truth: np.ndarray, labels: list[str]) -> dict:
    pred = probs.argmax(1)
    unknown_id = labels.index(UNKNOWN)
    order = np.sort(probs, axis=1)
    gates = []
    for threshold in np.arange(.30, .991, .01):
        for margin in (.02, .05, .08, .12, .16, .20, .25, .30, .40):
            accept = (order[:, -1] >= threshold) & ((order[:, -1] - order[:, -2]) >= margin) & (pred != unknown_id)
            if accept.any():
                precision = float((pred[accept] == truth[accept]).mean())
                unknown_far = float(accept[truth == unknown_id].mean()) if np.any(truth == unknown_id) else 0.0
                if precision >= .95 and unknown_far <= .05:
                    gates.append((int(accept.sum()), float(threshold), float(margin), precision, unknown_far))
    gate = max(gates, default=(0, None, None, None, None))
    report = classification_report(truth, pred, labels=np.arange(len(labels)), target_names=labels,
                                   output_dict=True, zero_division=0)
    return {
        "samples": len(truth), "accuracy": float(accuracy_score(truth, pred)),
        "macro_f1": float(f1_score(truth, pred, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "per_class": {label: report[label] for label in labels},
        "confusion_matrix": {"labels": labels, "counts": confusion_matrix(truth, pred, labels=np.arange(len(labels))).tolist()},
        "acceptance_gate_validation_only": {
            "threshold": gate[1], "margin": gate[2], "accepted_count": gate[0],
            "coverage": gate[0] / len(truth), "accepted_precision": gate[3],
            "unknown_false_accept_rate": gate[4],
        },
    }


def main() -> None:
    if OUT.exists():
        raise FileExistsError(f"No se sobrescribe un experimento: {OUT}")
    split_path = DATASET / "splits.json"
    split_raw = split_path.read_bytes()
    split = json.loads(split_raw)
    labels, train, val = split["labels"], split["train"], split["val"]
    if len(labels) != 11 or UNKNOWN not in labels:
        raise RuntimeError("El split debe tener diez modelos y desconocido")
    tr_sha = [r["sha256"].lower() for r in train]
    va_sha = [r["sha256"].lower() for r in val]
    if len(set(tr_sha + va_sha)) != len(tr_sha) + len(va_sha) or set(tr_sha) & set(va_sha):
        raise RuntimeError("SHA train/validation duplicado o cruzado")
    for field in ("grupo", "grupo_fisico"):
        a = {str(r.get(field) or "").casefold() for r in train if r.get(field)}
        b = {str(r.get(field) or "").casefold() for r in val if r.get(field)}
        if a & b:
            raise RuntimeError(f"Fuga train/validation por {field}")
    if any(r.get("estado_etiqueta") in ("provisional_ia", "alta_confianza_ia")
           or r.get("origen_revision") == "ia_solo_train" for r in val):
        raise RuntimeError("Validation contiene etiquetas IA-only")

    start = time.perf_counter()
    x_train, audit_train = load_exact(train)
    x_val, audit_val = load_exact(val)
    y = np.asarray([labels.index(r["modelo"]) for r in train], dtype=np.int64)
    vy = np.asarray([labels.index(r["modelo"]) for r in val], dtype=np.int64)
    focus = np.asarray([labels.index(name) for name in FOCUS_NAMES], dtype=np.int64)
    train_focus = np.isin(y, focus)
    baseline = SVC(C=3.0, kernel="rbf", class_weight=None, probability=True,
                   random_state=42, cache_size=256).fit(x_train, y)
    baseline_raw = baseline.predict_proba(x_val)
    base = np.zeros((len(val), len(labels)), dtype=np.float64)
    for i, class_id in enumerate(baseline.classes_):
        base[:, int(class_id)] = baseline_raw[:, i]
    reports = []
    for c, weight in ((0.5, None), (3.0, None), (0.5, "balanced"), (3.0, "balanced")):
        specialist = SVC(C=c, kernel="rbf", class_weight=weight, probability=True,
                         random_state=42, cache_size=256).fit(x_train[train_focus], y[train_focus])
        local_raw = specialist.predict_proba(x_val)
        local = np.zeros((len(val), len(labels)), dtype=np.float64)
        for i, class_id in enumerate(specialist.classes_):
            local[:, int(class_id)] = local_raw[:, i]
        local = local[:, focus]
        sums = local.sum(1, keepdims=True)
        local = np.divide(local, sums, out=np.zeros_like(local), where=sums > 0)
        base_focus = base[:, focus]
        base_mass = base_focus.sum(1, keepdims=True)
        base_conditional = np.divide(base_focus, base_mass, out=np.zeros_like(base_focus), where=base_mass > 0)
        variants = []
        for alpha in (.25, .5, .75, 1.0):
            probs = base.copy()
            probs[:, focus] = base_mass * ((1 - alpha) * base_conditional + alpha * local)
            result = evaluate(probs, vy, labels)
            variants.append({"alpha": alpha, "metrics": result})
        best = max(variants, key=lambda row: (row["metrics"]["macro_f1"], row["metrics"]["accuracy"],
                                               row["metrics"]["acceptance_gate_validation_only"]["coverage"]))
        reports.append({"C": c, "class_weight": weight, "focus_classes": FOCUS_NAMES,
                        "focus_train_rows": int(train_focus.sum()), "variants": variants, "best": best})
        print(json.dumps({"C": c, "class_weight": weight, "best_alpha": best["alpha"],
                          "accuracy": best["metrics"]["accuracy"], "macro_f1": best["metrics"]["macro_f1"]},
                         ensure_ascii=False), flush=True)

    best_run = max(reports, key=lambda row: (row["best"]["metrics"]["macro_f1"],
                                              row["best"]["metrics"]["accuracy"],
                                              row["best"]["metrics"]["acceptance_gate_validation_only"]["coverage"]))
    OUT.mkdir(parents=True)
    artifact = OUT / "best-validation-candidate.joblib"
    joblib.dump({"kind": "research_siglip_confusion_specialist", "baseline": baseline,
                 "specialist": SVC(C=best_run["C"], kernel="rbf", class_weight=best_run["class_weight"],
                                   probability=True, random_state=42, cache_size=256).fit(x_train[train_focus], y[train_focus]),
                 "focus_class_ids": focus, "alpha": best_run["best"]["alpha"], "labels": labels,
                 "dataset_split_sha256": sha_bytes(split_raw), "research_only": True, "published": False},
                artifact, compress=3)
    summary = {"created": datetime.now().astimezone().isoformat(), "dataset": str(DATASET),
               "split_sha256": sha_bytes(split_raw), "train_rows": len(train), "validation_rows": len(val),
               "train_embedding_audit": audit_train, "validation_embedding_audit": audit_val,
               "focus_classes": FOCUS_NAMES, "focus_train_rows": int(train_focus.sum()),
               "baseline": evaluate(base, vy, labels), "specialist_runs": reports,
               "selected_validation_only": best_run, "test_read": False, "holdout_read": False,
               "human_decisions_modified": False, "published": False, "research_only": True,
               "artifact": str(artifact), "artifact_sha256": sha_file(artifact),
               "embedding_db_sha256": sha_file(EMBED_DB), "runtime_seconds": time.perf_counter() - start,
               "selection_rule": "validation macro F1, then accuracy, then accepted coverage; never holdout"}
    tmp = OUT / "summary.json.tmp"
    tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, OUT / "summary.json")
    print(json.dumps({"status": "complete", "selected_C": best_run["C"],
                      "class_weight": best_run["class_weight"], "alpha": best_run["best"]["alpha"],
                      "baseline_accuracy": summary["baseline"]["accuracy"],
                      "baseline_macro_f1": summary["baseline"]["macro_f1"],
                      "selected_accuracy": best_run["best"]["metrics"]["accuracy"],
                      "selected_macro_f1": best_run["best"]["metrics"]["macro_f1"],
                      "test_read": False, "published": False,
                      "artifact_sha256": summary["artifact_sha256"]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
