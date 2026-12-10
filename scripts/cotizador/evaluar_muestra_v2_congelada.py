"""One-time evaluation on OpenCode holdout v2; no training or calibration."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
import psutil
import torch
from PIL import Image, ImageOps
from sklearn.metrics import (accuracy_score, classification_report,
                             confusion_matrix, f1_score, precision_score,
                             recall_score)
from torch import nn
from torch.utils.data import DataLoader, Dataset
from transformers import AutoModel, AutoProcessor

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
STATE = ROOT / "dataset-mision-10-20261207"
FROZEN = STATE / "siglip-seleccion-validacion-congelado-20261207"
DELIVERY = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-muestra-independiente-v2"
SAMPLE = DELIVERY / "muestra.csv"
VERIFY = DELIVERY / "verificacion.json"
OLD_SAMPLE = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-muestra-independiente/muestra.csv"
OUTPUT = FROZEN / "independent-holdout-v2-metrics.json"
MODEL_ID = "google/siglip-base-patch16-224"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
UNKNOWN = "__desconocido__"


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def phash_distance(a: str, b: str) -> int:
    if not a or not b:
        return 65
    return (int(a, 16) ^ int(b, 16)).bit_count()


def read_csv(path: Path) -> tuple[bytes, list[dict]]:
    raw = path.read_bytes()
    return raw, list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))


def group_overlap(rows: list[dict], reference: list[dict], field: str) -> int:
    known = {str(row.get(field) or "").strip().casefold() for row in reference
             if str(row.get(field) or "").strip()}
    return sum(1 for row in rows if str(row.get(field) or "").strip().casefold() in known)


class Head(nn.Module):
    def __init__(self, width: int, classes: int):
        super().__init__()
        self.norm = nn.LayerNorm(width)
        self.fc = nn.Linear(width, classes)

    def forward(self, x):
        return self.fc(self.norm(x))


class Sample(Dataset):
    def __init__(self, rows: list[dict], labels: list[str], processor):
        self.rows, self.labels, self.processor = rows, labels, processor

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index: int):
        row = self.rows[index]
        path = Path(row["archivo"])
        if sha(path) != row["sha256"].lower():
            raise RuntimeError(f"SHA no coincide en la muestra v2: {row.get('sample_id')}")
        with Image.open(path) as image_file:
            image = ImageOps.exif_transpose(image_file).convert("RGB")
        pixels = self.processor(images=image, return_tensors="pt")["pixel_values"][0]
        return pixels, self.labels.index(row["modelo_esperado"]), row["sample_id"]


def main() -> None:
    if OUTPUT.exists():
        raise FileExistsError(f"Esta evaluación v2 ya existe y no se repite: {OUTPUT}")
    selection_path = FROZEN / "selection.json"
    selected = json.loads(selection_path.read_text(encoding="utf-8"))
    if selected.get("test_read") is not False:
        raise RuntimeError("La selección fue accedida antes de congelarse; evaluación bloqueada")
    artifact = Path(selected["artifact"])
    artifact_sha_before = sha(artifact)
    if artifact_sha_before != selected.get("artifact_sha256"):
        raise RuntimeError("SHA del modelo congelado no coincide")
    if selected.get("winner") != "siglip_v11_opencode_v2_partial":
        raise RuntimeError("Este evaluador está preparado para el candidato parcial SigLIP congelado")

    verification = json.loads(VERIFY.read_text(encoding="utf-8"))
    if verification.get("estado_verificado") is not True or verification.get("total") != 200 \
            or verification.get("test_leido") is not False or verification.get("votos_humanos_modificados") != 0:
        raise RuntimeError("La entrega independiente v2 no pasa su verificación previa")
    split_path = Path(selected["dataset"]) / "splits.json"
    split_raw = split_path.read_bytes()
    if hashlib.sha256(split_raw).hexdigest() != selected.get("split_sha256"):
        raise RuntimeError("El split congelado cambió")
    split = json.loads(split_raw)
    labels = split["labels"]
    if len(labels) != 11 or UNKNOWN not in labels:
        raise RuntimeError("El split debe contener diez modelos y desconocido")

    holdout_raw, rows = read_csv(SAMPLE)
    if len(rows) != 200:
        raise RuntimeError(f"Tamaño inesperado para el holdout v2: {len(rows)}")
    counts = Counter(row["modelo_esperado"] for row in rows)
    if counts.get("Toyota Corolla", 0) != 0 or set(counts) != set(labels) - {"Toyota Corolla"} \
            or any(counts[name] != 20 for name in set(labels) - {"Toyota Corolla"}):
        raise RuntimeError(f"Muestra v2 inesperada; soporte por clase={dict(counts)}")
    sample_sha = [row["sha256"].lower() for row in rows]
    if len(set(sample_sha)) != len(rows):
        raise RuntimeError("SHA duplicados dentro del holdout v2")

    split_rows = [row for part in ("train", "val", "test") for row in split[part]]
    split_sha = {row["sha256"].lower() for row in split_rows}
    v1_raw, v1_rows = read_csv(OLD_SAMPLE)
    v1_sha = {row["sha256"].lower() for row in v1_rows}
    sha_split = sorted(set(sample_sha) & split_sha)
    sha_v1 = sorted(set(sample_sha) & v1_sha)
    group_split = group_overlap(rows, split_rows, "grupo_fisico")
    group_v1 = group_overlap(rows, v1_rows, "grupo_fisico")
    resource_split = group_overlap(rows, split_rows, "fuente")
    resource_v1 = group_overlap(rows, v1_rows, "fuente")
    split_hashes = [row.get("phash", "") for row in split_rows]
    v1_hashes = [row.get("phash", "") for row in v1_rows]
    min_phash_split = min((phash_distance(row.get("phash", ""), ref) for row in rows for ref in split_hashes), default=65)
    min_phash_v1 = min((phash_distance(row.get("phash", ""), ref) for row in rows for ref in v1_hashes), default=65)
    if sha_split or group_split or resource_split or min_phash_split <= 4:
        raise RuntimeError(f"Muestra v2 no independiente del corte v11: SHA={len(sha_split)}, grupo={group_split}, recurso={resource_split}, pHash_min={min_phash_split}")
    if sha_v1 or group_v1 or resource_v1 or min_phash_v1 <= 4:
        raise RuntimeError(f"Muestra v2 cruza muestra v1: SHA={len(sha_v1)}, grupo={group_v1}, recurso={resource_v1}, pHash_min={min_phash_v1}")

    # At this point SHA/group/resource/pHash independence passed. No labels or
    # pixels from either holdout have been used for training, calibration, or selection.
    base_files = selected["base_files_sha256"]["siglip"]
    base_dir = Path.home() / ".cache/huggingface/hub/models--google--siglip-base-patch16-224/snapshots" / REVISION
    if not base_dir.is_dir() or {p.relative_to(base_dir).as_posix(): sha(p) for p in sorted(base_dir.rglob("*")) if p.is_file()} != base_files:
        raise RuntimeError("Los pesos/preprocesador base cambiaron tras congelar el candidato")
    if torch.cuda.is_available():
        usage = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, check=True).stdout.strip().splitlines()[0].split(",")
        if int(usage[0].strip()) > 512 or int(usage[1].strip()) > 15:
            raise RuntimeError(f"GPU ocupada; prueba no iniciada: VRAM/utilización={usage}")
    elif psutil.virtual_memory().available < int(1.5 * 1024**3):
        raise RuntimeError("RAM disponible bajo el piso de seguridad; prueba no iniciada")

    checkpoint = torch.load(artifact, map_location="cpu", weights_only=False)
    model = AutoModel.from_pretrained(MODEL_ID, revision=REVISION, local_files_only=True,
        use_safetensors=True, low_cpu_mem_usage=True).eval()
    weights = model.state_dict(); weights.update(checkpoint["trainable_weights"]); model.load_state_dict(weights)
    processor = AutoProcessor.from_pretrained(MODEL_ID, revision=REVISION, local_files_only=True, use_fast=False)
    head = Head(int(model.config.vision_config.hidden_size), len(labels))
    head.load_state_dict(checkpoint["head"])
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.to(device); head.to(device).eval()
    torch.set_num_threads(2)
    loader = DataLoader(Sample(rows, labels, processor), batch_size=2, shuffle=False, num_workers=0, pin_memory=False)
    truth, predictions, probabilities, sample_ids = [], [], [], []
    with torch.inference_mode():
        for pixels, target, ids in loader:
            pixels = pixels.to(device)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16,
                                enabled=device.type == "cuda" and torch.cuda.is_bf16_supported()):
                logits = head(model.get_image_features(pixel_values=pixels).float())
            probs = logits.float().softmax(1).cpu().numpy()
            truth.extend(target.numpy().astype(int).tolist())
            predictions.extend(probs.argmax(1).tolist())
            probabilities.extend(probs.tolist()); sample_ids.extend(ids)

    truth_a = np.asarray(truth, dtype=int); pred_a = np.asarray(predictions, dtype=int); probs_a = np.asarray(probabilities)
    gate = selected.get("acceptance_gate_global") or {}
    ranked = np.sort(probs_a, axis=1)
    top = probs_a.argmax(axis=1)
    threshold, margin = float(gate["threshold"]), float(gate["margin"])
    accepted = (ranked[:, -1] >= threshold) & ((ranked[:, -1] - ranked[:, -2]) >= margin) & (top != labels.index(UNKNOWN))
    report = classification_report(truth_a, pred_a, labels=np.arange(len(labels)), target_names=labels,
                                   output_dict=True, zero_division=0)
    present_ids = sorted(set(truth_a.tolist()))
    per_present = [labels.index(name) for name in labels if labels.index(name) in present_ids]
    accepted_precision = float((pred_a[accepted] == truth_a[accepted]).mean()) if accepted.any() else None
    unknown_mask = truth_a == labels.index(UNKNOWN)
    result = {
        "evaluated_at": datetime.now().astimezone().isoformat(), "candidate": selected["winner"],
        "artifact": str(artifact), "artifact_sha256_before": artifact_sha_before,
        "artifact_sha256_after": sha(artifact), "bundle_sha256": selected["bundle_sha256"],
        "device": str(device), "dataset_split_sha256": selected["split_sha256"],
        "holdout_manifest_sha256": hashlib.sha256(holdout_raw).hexdigest(),
        "previous_holdout_manifest_sha256": hashlib.sha256(v1_raw).hexdigest(),
        "samples": len(rows), "per_class_support": {name: counts.get(name, 0) for name in labels},
        "complete_ten_vehicle_evaluation": False, "missing_vehicle_classes": ["Toyota Corolla"],
        "identity_sources": dict(Counter(row["origen_identidad"] for row in rows)),
        "accuracy": float(accuracy_score(truth_a, pred_a)),
        "macro_precision_all_11_including_absent": float(precision_score(truth_a, pred_a, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_recall_all_11_including_absent": float(recall_score(truth_a, pred_a, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_f1_all_11_including_absent": float(f1_score(truth_a, pred_a, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_f1_supported_10_categories": float(f1_score(truth_a, pred_a, labels=per_present, average="macro", zero_division=0)),
        "per_class": {label: report[label] for label in labels},
        "confusion_matrix": {"labels": labels, "counts": confusion_matrix(truth_a, pred_a, labels=np.arange(len(labels))).tolist()},
        "coverage": float(accepted.mean()), "accepted_count": int(accepted.sum()),
        "accepted_precision": accepted_precision,
        "unknown_false_accept_rate": float(accepted[unknown_mask].mean()),
        "acceptance_gate_source": "global threshold/margin frozen from validation; unchanged for this holdout",
        "metadata_independence_audit": {"sha_overlap_split": len(sha_split), "physical_group_overlap_split": group_split,
            "source_resource_overlap_split": resource_split, "minimum_phash_distance_split": min_phash_split,
            "sha_overlap_previous_holdout": len(sha_v1), "physical_group_overlap_previous_holdout": group_v1,
            "source_resource_overlap_previous_holdout": resource_v1, "minimum_phash_distance_previous_holdout": min_phash_v1},
        "used_for_training_calibration_selection": False, "human_decisions_modified": False,
        "test_read": True, "new_partial_holdout_version": "2026-12-07-muestra-independiente-v2",
        "prediction_rows": [{"sample_id": sample_ids[i], "expected": labels[int(truth_a[i])],
            "predicted": labels[int(pred_a[i])], "confidence": float(probs_a[i, pred_a[i]]),
            "accepted": bool(accepted[i])} for i in range(len(truth_a))],
    }
    if result["artifact_sha256_after"] != artifact_sha_before:
        raise RuntimeError("El SHA del modelo cambió durante la evaluación")
    tmp = OUTPUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, OUTPUT)
    print(json.dumps({key: result[key] for key in ("candidate", "artifact_sha256_before", "artifact_sha256_after",
        "samples", "complete_ten_vehicle_evaluation", "accuracy", "macro_f1_supported_10_categories",
        "coverage", "accepted_precision", "unknown_false_accept_rate", "device", "metadata_independence_audit")},
        ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
