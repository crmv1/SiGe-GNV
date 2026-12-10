"""Exploratory vehicle-box crop embeddings; only train/validation, never holdout."""
from __future__ import annotations

import hashlib
import json
import msvcrt
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("USE_TF", "0")
os.environ.setdefault("TRANSFORMERS_NO_TF", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import joblib
import numpy as np
import torch
from PIL import Image, ImageOps
from sklearn.calibration import CalibratedClassifierCV
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, classification_report,
                             confusion_matrix, f1_score, precision_score,
                             recall_score)
from sklearn.svm import LinearSVC
from torchvision.models.detection import (SSDLite320_MobileNet_V3_Large_Weights,
                                          ssdlite320_mobilenet_v3_large)
from torchvision.transforms.functional import pil_to_tensor
from transformers import AutoModel, AutoProcessor

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
STATE = ROOT / "dataset-mision-10-20261207"
DATASET = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-opencode-v2-clean"
OUT = STATE / "siglip-crop-v11-opencode-v2"
DB_PATH = OUT / "crop-vectors.sqlite"
IDENTITY_PATH = OUT / "identity.json"
SUMMARY_PATH = OUT / "summary.json"
ARTIFACT_PATH = OUT / "best-validation-candidate.joblib"
MODEL_ID = "google/siglip-base-patch16-224"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
DETECTOR_WEIGHTS = ROOT / "fuentes/ssdlite320_mobilenet_v3_large_coco-a79551df.pth"
UNKNOWN = "__desconocido__"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_json(path: Path, value: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def acquire_cycle_lock():
    path = ROOT / "ciclo.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.open("a+b")
    if lock.seek(0, os.SEEK_END) == 0:
        lock.write(b"0"); lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        lock.close()
        raise RuntimeError("Recolector/entrenamiento tiene el bloqueo GPU ciclo.lock.") from exc
    return lock


def open_db(path: Path):
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("CREATE TABLE IF NOT EXISTS crop_vectors (sha TEXT PRIMARY KEY, split TEXT NOT NULL, box TEXT NOT NULL, fallback INTEGER NOT NULL, vector BLOB NOT NULL)")
    return db


def crop_from_detection(image: Image.Image, result: dict, categories: list[str]):
    width, height = image.size
    small = image.copy()
    small.thumbnail((640, 640))
    sx, sy = width / small.width, height / small.height
    labels = result["labels"].detach().cpu().tolist()
    scores = result["scores"].detach().float().cpu().tolist()
    boxes = result["boxes"].detach().float().cpu().tolist()
    candidates = []
    for label, score, box in zip(labels, scores, boxes):
        if score < 0.35 or categories[label] not in {"car", "truck", "bus"}:
            continue
        x1, y1, x2, y2 = box
        area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        candidates.append((score * (area / max(1.0, small.width * small.height)) ** 0.5,
                           score, box))
    if not candidates:
        return image, None, True
    _, score, box = max(candidates, key=lambda item: (item[0], item[1]))
    x1, y1, x2, y2 = box
    pad_x, pad_y = (x2 - x1) * 0.12, (y2 - y1) * 0.12
    x1 = max(0, int((x1 - pad_x) * sx)); y1 = max(0, int((y1 - pad_y) * sy))
    x2 = min(width, int((x2 + pad_x) * sx)); y2 = min(height, int((y2 + pad_y) * sy))
    if x2 <= x1 or y2 <= y1 or ((x2 - x1) * (y2 - y1)) < width * height * 0.08:
        return image, None, True
    return image.crop((x1, y1, x2, y2)), {"box": [x1, y1, x2, y2], "score": float(score)}, False


def load_crop_matrix(db: sqlite3.Connection, rows: list[dict]):
    wanted = {row["sha256"].lower(): row for row in rows}
    found = {}
    for digest, vector in db.execute("SELECT sha, vector FROM crop_vectors"):
        if digest in wanted:
            values = np.frombuffer(vector, dtype="<f4").copy()
            if values.shape != (768,) or not np.isfinite(values).all():
                raise RuntimeError(f"Embedding crop inválido para {digest}")
            found[digest] = values
    missing = set(wanted) - set(found)
    if missing:
        raise RuntimeError(f"Faltan embeddings crop para {len(missing)} filas; ejemplo {next(iter(missing))}")
    return np.stack([found[row["sha256"].lower()] for row in rows]).astype(np.float32)


def gate_for(probs: np.ndarray, truth: np.ndarray, labels: list[str]):
    ranked = np.sort(probs, axis=1)
    predicted = probs.argmax(axis=1)
    unknown = labels.index(UNKNOWN)
    best = None
    for threshold in np.arange(0.20, 0.991, 0.005):
        for margin in (0.0, .01, .02, .03, .05, .08, .12, .16, .20, .25, .30, .40):
            accepted = ((predicted != unknown) & (ranked[:, -1] >= threshold)
                        & ((ranked[:, -1] - ranked[:, -2]) >= margin))
            if not accepted.any():
                continue
            precision = float((predicted[accepted] == truth[accepted]).mean())
            far = float(accepted[truth == unknown].mean()) if np.any(truth == unknown) else 0.0
            if precision < .95 or far > .05:
                continue
            candidate = {"threshold": float(threshold), "margin": float(margin),
                "accepted_count": int(accepted.sum()), "coverage": float(accepted.mean()),
                "accepted_precision": precision, "unknown_false_accept_rate": far}
            if best is None or (candidate["accepted_count"], candidate["accepted_precision"],
                    -candidate["unknown_false_accept_rate"]) > (best["accepted_count"],
                    best["accepted_precision"], -best["unknown_false_accept_rate"]):
                best = candidate
    return best


def evaluate(model, features, truth, labels):
    probs = np.zeros((len(truth), len(labels)), dtype=np.float64)
    local = np.asarray(model.predict_proba(features), dtype=np.float64)
    for column, class_id in enumerate(model.classes_):
        probs[:, int(class_id)] = local[:, column]
    predicted = probs.argmax(axis=1)
    per = classification_report(truth, predicted, labels=np.arange(len(labels)),
        target_names=labels, output_dict=True, zero_division=0)
    gate = gate_for(probs, truth, labels)
    return {"samples": len(truth), "accuracy": float(accuracy_score(truth, predicted)),
        "macro_precision": float(precision_score(truth, predicted, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_recall": float(recall_score(truth, predicted, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_f1": float(f1_score(truth, predicted, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "per_class": {label: per[label] for label in labels},
        "confusion_matrix": {"labels": labels, "counts": confusion_matrix(truth, predicted, labels=np.arange(len(labels))).tolist()},
        "acceptance_gate_global": gate}


def main():
    if SUMMARY_PATH.exists() or ARTIFACT_PATH.exists():
        raise FileExistsError(f"No se sobrescriben experimentos de recortes: {OUT}")
    split_path = DATASET / "splits.json"
    raw = split_path.read_bytes(); split = json.loads(raw)
    split_sha = hashlib.sha256(raw).hexdigest()
    cleaning = json.loads((DATASET / "audit-cleaning.json").read_bytes())
    if (cleaning.get("split_sha256") != split_sha or cleaning.get("test_rows_read") is not False
            or cleaning.get("human_decisions_modified") is not False):
        raise RuntimeError("Corte o auditoría incompatibles; entrenamiento bloqueado.")
    holdout_audit_path = STATE / "holdout-v11-opencode-v2-metadata-audit.json"
    holdout_audit = json.loads(holdout_audit_path.read_bytes())
    if (holdout_audit.get("split_sha256") != split_sha or holdout_audit.get("sha_overlap")
            or holdout_audit.get("group_overlap") or holdout_audit.get("phash_le_4_overlap")
            or holdout_audit.get("images_opened") is not False
            or holdout_audit.get("labels_used") is not False):
        raise RuntimeError("El corte no está separado del holdout independiente.")
    seen = set()
    for part in ("train", "val"):
        for row in split[part]:
            digest = str(row.get("sha256", "")).lower()
            if len(digest) != 64 or digest in seen or row.get("modelo") not in split["labels"]:
                raise RuntimeError(f"SHA duplicado/inválido o etiqueta ausente en {part}: {digest}")
            seen.add(digest)
            if not Path(row["path"]).is_file():
                raise FileNotFoundError(row["path"])
    for field in ("grupo", "grupo_fisico"):
        sets = [{str(row.get(field) or "").casefold() for row in split[part] if row.get(field)}
                for part in ("train", "val")]
        if sets[0] & sets[1]:
            raise RuntimeError(f"Fuga train/validation en {field}.")
    if any(row.get("estado_etiqueta") in ("provisional_ia", "alta_confianza_ia")
           or row.get("origen_revision") == "ia_solo_train" for row in split["val"]):
        raise RuntimeError("Validation contiene fotos aprobadas solo por IA.")
    if set(row["modelo"] for row in split["train"]) != set(split["labels"]):
        raise RuntimeError("Hay clases sin datos train.")
    rows = [("train", row) for row in split["train"]] + [("val", row) for row in split["val"]]
    if len({row["sha256"].lower() for _, row in rows}) != len(rows):
        raise RuntimeError("SHA duplicados entre train y validation.")
    if not DETECTOR_WEIGHTS.is_file():
        raise FileNotFoundError(DETECTOR_WEIGHTS)
    detector_sha = sha256(DETECTOR_WEIGHTS)
    identity = {"experiment": "siglip_crop_classifier_v11_opencode_v2", "dataset": str(DATASET),
        "split_sha256": split_sha, "model": MODEL_ID, "revision": REVISION,
        "detector": "SSDLite320-MobileNetV3 COCO_V1", "detector_weights_sha256": detector_sha,
        "rows_train": len(split["train"]), "rows_validation": len(split["val"]),
        "test_rows_read": False, "holdout_read": False, "human_decisions_modified": False}
    OUT.mkdir(parents=True, exist_ok=True)
    if IDENTITY_PATH.exists() and json.loads(IDENTITY_PATH.read_bytes()) != identity:
        raise RuntimeError("El cache de recortes pertenece a otra partición/configuración.")
    atomic_json(IDENTITY_PATH, identity)

    try:
        lock = acquire_cycle_lock()
    except RuntimeError as exc:
        atomic_json(OUT / "state.json", {"state": "waiting_lock", "reason": str(exc),
            "updated": datetime.now().astimezone().isoformat(), "test_read": False})
        print(json.dumps({"status": "waiting_lock", "test_read": False}, ensure_ascii=False), flush=True)
        return
    try:
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA no está disponible para detector/encoder.")
        torch.set_num_threads(2)
        device = torch.device("cuda")
        detector = ssdlite320_mobilenet_v3_large(weights=None, weights_backbone=None)
        detector.load_state_dict(torch.load(DETECTOR_WEIGHTS, map_location="cpu", weights_only=True))
        detector.to(device).eval()
        categories = SSDLite320_MobileNet_V3_Large_Weights.COCO_V1.meta["categories"]
        encoder = AutoModel.from_pretrained(MODEL_ID, revision=REVISION, local_files_only=True,
            use_safetensors=True, low_cpu_mem_usage=True).to(device).eval()
        processor = AutoProcessor.from_pretrained(MODEL_ID, revision=REVISION,
            local_files_only=True, use_fast=False)
        db = open_db(DB_PATH)
        metadata = dict(db.execute("SELECT key, value FROM sqlite_master WHERE 0")) if False else {}
        del metadata
        existing = {digest for (digest,) in db.execute("SELECT sha FROM crop_vectors")}
        started = time.time(); fallback_count = sum(int(fallback) for (fallback,) in db.execute("SELECT fallback FROM crop_vectors"))
        batch_rows = []; batch_crops = []; batch_boxes = []

        def flush_batch():
            nonlocal fallback_count
            if not batch_rows:
                return
            pixels = processor(images=batch_crops, return_tensors="pt")["pixel_values"].to(device)
            with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16,
                    enabled=torch.cuda.is_bf16_supported()):
                vectors = torch.nn.functional.normalize(encoder.get_image_features(pixel_values=pixels).float(), dim=1)
            for (part, row), crop, box, vector in zip(batch_rows, batch_crops, batch_boxes, vectors.cpu().numpy()):
                db.execute("INSERT OR REPLACE INTO crop_vectors(sha,split,box,fallback,vector) VALUES(?,?,?,?,?)",
                    (row["sha256"].lower(), part, json.dumps(box, separators=(",", ":")),
                     int(box is None), np.asarray(vector, dtype="<f4").tobytes()))
                if box is None:
                    fallback_count += 1
            db.commit()
            batch_rows.clear(); batch_crops.clear(); batch_boxes.clear()

        with torch.inference_mode():
            for part, row in rows:
                digest = row["sha256"].lower()
                if digest in existing:
                    continue
                path = Path(row["path"])
                if sha256(path) != digest:
                    raise RuntimeError(f"SHA no coincide: {digest}")
                try:
                    with Image.open(path) as source:
                        image = ImageOps.exif_transpose(source).convert("RGB")
                    detector_input = image.copy(); detector_input.thumbnail((640, 640))
                    tensor = pil_to_tensor(detector_input).float().div_(255).to(device)
                    detected = detector([tensor])[0]
                    crop, box, fallback = crop_from_detection(image, detected, categories)
                except (OSError, ValueError, Image.DecompressionBombError) as exc:
                    raise RuntimeError(f"No se pudo procesar {digest}: {exc}") from exc
                batch_rows.append((part, row)); batch_crops.append(crop); batch_boxes.append(box)
                existing.add(digest)
                if len(batch_rows) >= 2:
                    flush_batch()
                if len(existing) % 64 == 0:
                    atomic_json(OUT / "progress.json", {"processed": len(existing), "expected": len(rows),
                        "fallback_count": fallback_count, "updated": datetime.now().astimezone().isoformat(),
                        "test_read": False})
            flush_batch()
        if {d for (d,) in db.execute("SELECT sha FROM crop_vectors")} != {row["sha256"].lower() for _, row in rows}:
            raise RuntimeError("El cache no cubre exactamente train+validation.")
        crop_train = load_crop_matrix(db, split["train"]); crop_val = load_crop_matrix(db, split["val"])
        db.close()

        # Full-image embeddings are read only for train and validation from the existing immutable cache.
        import sys
        sys.path.insert(0, str(REPO / "scripts/cotizador"))
        from optimizar_clasificadores_siglip import matrix
        full_train, full_audit = matrix("siglip", split["train"])
        full_val, _ = matrix("siglip", split["val"])
        crop_a = {"database_sha256": sha256(DB_PATH), "rows": len(rows),
            "sha_order_sha256": hashlib.sha256("\n".join(r["sha256"].lower() for _, r in rows).encode()).hexdigest(),
            "fallback_count": fallback_count}
        y = np.asarray([split["labels"].index(row["modelo"]) for row in split["train"]], dtype=np.int64)
        vy = np.asarray([split["labels"].index(row["modelo"]) for row in split["val"]], dtype=np.int64)
        # Normalize both modalities and scale concatenation to keep equal energy.
        crop_train = torch.nn.functional.normalize(torch.from_numpy(crop_train), dim=1).numpy()
        crop_val = torch.nn.functional.normalize(torch.from_numpy(crop_val), dim=1).numpy()
        full_train = torch.nn.functional.normalize(torch.from_numpy(full_train), dim=1).numpy()
        full_val = torch.nn.functional.normalize(torch.from_numpy(full_val), dim=1).numpy()
        candidates = []
        feature_sets = {"crop": (crop_train, crop_val),
            "full_plus_crop": (np.concatenate((full_train, crop_train), 1) / np.sqrt(2),
                               np.concatenate((full_val, crop_val), 1) / np.sqrt(2))}
        factories = {
            "logreg_c1": lambda: LogisticRegression(C=1.0, max_iter=700, solver="lbfgs", random_state=42),
            "logreg_balanced_c1": lambda: LogisticRegression(C=1.0, class_weight="balanced", max_iter=700, solver="lbfgs", random_state=42),
            "linear_svc_calibrated_c1": lambda: CalibratedClassifierCV(LinearSVC(C=1.0, dual="auto", max_iter=4000, random_state=42), cv=3, method="sigmoid", n_jobs=1),
        }
        for feature_name, (x_train, x_val) in feature_sets.items():
            for model_name, factory in factories.items():
                estimator = factory().fit(x_train, y)
                result = evaluate(estimator, x_val, vy, split["labels"])
                candidates.append({"name": f"{feature_name}_{model_name}", "feature_order":
                    ["siglip_crop"] if feature_name == "crop" else ["siglip", "siglip_crop"],
                    "metrics": result})
                print(json.dumps({"candidate": candidates[-1]["name"], "accuracy": result["accuracy"],
                    "macro_f1": result["macro_f1"], "coverage": (result.get("acceptance_gate_global") or {}).get("coverage")},
                    ensure_ascii=False), flush=True)
        selected = max(candidates, key=lambda item: (item["metrics"]["macro_f1"],
            item["metrics"]["accuracy"], (item["metrics"].get("acceptance_gate_global") or {}).get("coverage", 0)))
        chosen_x = feature_sets["crop" if selected["feature_order"] == ["siglip_crop"] else "full_plus_crop"][0]
        chosen_model_name = selected["name"].rsplit("_", 3)[-3:]
        # Fit exactly the selected configuration using train only, never validation or test.
        factory_key = selected["name"].split("_", 2)[-2:]
        if selected["name"].endswith("logreg_c1"):
            final_model = factories["logreg_c1"]()
        elif selected["name"].endswith("logreg_balanced_c1"):
            final_model = factories["logreg_balanced_c1"]()
        else:
            final_model = factories["linear_svc_calibrated_c1"]()
        final_model.fit(chosen_x, y)
        gate = selected["metrics"].get("acceptance_gate_global") or {}
        bundle = {"kind": "crop_embedding_classifier", "model": final_model,
            "feature_order": selected["feature_order"], "labels": split["labels"],
            "threshold": gate.get("threshold"), "margin": gate.get("margin"),
            "dataset_split_sha256": split_sha, "detector_weights_sha256": detector_sha,
            "full_embedding_database_sha256": full_audit["database_sha256"],
            "crop_embedding_database_sha256": crop_a["database_sha256"],
            "research_only": True, "published": False}
        joblib.dump(bundle, ARTIFACT_PATH, compress=3)
        summary = {"created": datetime.now().astimezone().isoformat(), "dataset": str(DATASET),
            "split_sha256": split_sha, "train_rows": len(split["train"]), "val_rows": len(split["val"]),
            "models_compared": len(candidates), "selected": selected, "candidates": candidates,
            "artifact": str(ARTIFACT_PATH), "artifact_sha256": sha256(ARTIFACT_PATH),
            "detector_weights_sha256": detector_sha, "full_embeddings": full_audit,
            "crop_embeddings": crop_a, "runtime_seconds": time.time() - started,
            "test_read": False, "holdout_read": False, "published": False, "research_only": True,
            "human_decisions_modified": False,
            "selection_rule": "validation macro F1, then accuracy, then accepted coverage; gate requires precision>=.95 and unknown FAR<=.05"}
        atomic_json(SUMMARY_PATH, summary)
        atomic_json(OUT / "state.json", {"state": "complete", "completed": datetime.now().astimezone().isoformat(),
            "test_read": False, "research_only": True, "artifact_sha256": summary["artifact_sha256"]})
        print(json.dumps({"status": "complete", "selected": selected["name"],
            "metrics": selected["metrics"], "artifact_sha256": summary["artifact_sha256"],
            "test_read": False, "research_only": True}, ensure_ascii=False), flush=True)
    except Exception as exc:
        atomic_json(OUT / "state.json", {"state": "failed", "error": repr(exc),
            "updated": datetime.now().astimezone().isoformat(), "test_read": False,
            "research_only": True})
        raise
    finally:
        try:
            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        lock.close()


if __name__ == "__main__":
    main()
