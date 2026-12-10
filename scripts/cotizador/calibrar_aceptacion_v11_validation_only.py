"""Select a candidate's abstention gate on validation only; never reads test."""
from __future__ import annotations

import argparse
import hashlib
import json
import msvcrt
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

# Prevent Transformers from importing TensorFlow: validation only uses PyTorch,
# and the host has a small RAM margin during the overnight CUDA run.
os.environ.setdefault("USE_TF", "0")
os.environ.setdefault("TRANSFORMERS_NO_TF", "1")

import numpy as np
import torch
from PIL import Image, ImageOps
from sklearn.metrics import (accuracy_score, classification_report, confusion_matrix,
                             f1_score, precision_score, recall_score)
from torch import nn
from torch.utils.data import DataLoader, Dataset
from transformers import AutoModel, AutoProcessor

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
DATASET = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-opencode-v2-clean"
MODEL_ID = "google/siglip-base-patch16-224"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
UNKNOWN = "__desconocido__"


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class Head(nn.Module):
    def __init__(self, width: int, classes: int):
        super().__init__()
        self.norm = nn.LayerNorm(width)
        self.fc = nn.Linear(width, classes)

    def forward(self, x):
        return self.fc(self.norm(x))


class ValidationRows(Dataset):
    def __init__(self, rows, labels, processor):
        self.rows, self.labels, self.processor = rows, labels, processor

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        row = self.rows[index]
        path = Path(row["path"])
        if sha(path) != str(row["sha256"]).lower():
            raise RuntimeError(f"SHA de validation no coincide: {row['sha256']}")
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
        pixels = self.processor(images=image, return_tensors="pt")["pixel_values"][0]
        return pixels, self.labels.index(row["modelo"])


def metrics(probs, truth, labels):
    pred = probs.argmax(1)
    report = classification_report(truth, pred, labels=np.arange(len(labels)), target_names=labels,
                                   output_dict=True, zero_division=0)
    return {"samples": len(truth), "accuracy": float(accuracy_score(truth, pred)),
        "macro_precision": float(precision_score(truth, pred, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_recall": float(recall_score(truth, pred, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_f1": float(f1_score(truth, pred, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "per_class": {label: report[label] for label in labels},
        "confusion_matrix": {"labels": labels, "counts": confusion_matrix(truth, pred, labels=np.arange(len(labels))).tolist()}}


def choose_gate(probs, truth, labels):
    pred = probs.argmax(1)
    rank = np.sort(probs, axis=1)
    unknown = labels.index(UNKNOWN)
    best = None
    for threshold in np.arange(.20, .991, .005):
        for margin in (0.0, .01, .02, .03, .05, .08, .12, .16, .20, .25, .30, .40):
            accept = ((pred != unknown) & (rank[:, -1] >= threshold) & ((rank[:, -1] - rank[:, -2]) >= margin))
            if not accept.any():
                continue
            precision = float((pred[accept] == truth[accept]).mean())
            far = float(accept[truth == unknown].mean()) if np.any(truth == unknown) else 0.0
            if precision < .95 or far > .05:
                continue
            candidate = {"threshold": float(threshold), "margin": float(margin),
                "accepted_count": int(accept.sum()), "coverage": float(accept.mean()),
                "accepted_precision": precision, "unknown_false_accept_rate": far}
            if best is None or (candidate["accepted_count"], candidate["accepted_precision"], -candidate["unknown_false_accept_rate"]) > (
                    best["accepted_count"], best["accepted_precision"], -best["unknown_false_accept_rate"]):
                best = candidate
    return best


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.run_dir.resolve()
    split_path = DATASET / "splits.json"
    split_raw = split_path.read_bytes()
    split_sha = hashlib.sha256(split_raw).hexdigest()
    split = json.loads(split_raw)
    labels = split["labels"]
    rows = split["val"]
    identity = json.loads((out / "identity.json").read_text(encoding="utf-8"))
    train_metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    checkpoint = out / "best-validation-candidate.pt"
    result_path = out / "calibration-validation-only.json"
    if result_path.exists():
        raise FileExistsError(f"No se sobrescribe calibración existente: {result_path}")
    if identity.get("identity", {}).get("split_sha256") != split_sha or train_metrics.get("split_sha256") != split_sha:
        raise RuntimeError("El checkpoint no corresponde al split v11 OpenCode v2.")
    if identity.get("test_read") is not False or train_metrics.get("test_read") is not False:
        raise RuntimeError("El entrenamiento declara lectura de test.")
    artifact_sha = sha(checkpoint)
    # Serialize with any collector/trainer using the shared GPU cycle lock.
    lock_path = ROOT / "ciclo.lock"
    lock = lock_path.open("a+b")
    if lock.seek(0, os.SEEK_END) == 0:
        lock.write(b"0"); lock.flush()
    lock.seek(0)
    try:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("La GPU está ocupada; se reintentará después de terminar el worker activo.") from exc
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA no está disponible para la validación SigLIP.")
        os.environ["HF_HOME"] = str(Path.home() / ".cache/huggingface")
        os.environ["HF_HUB_OFFLINE"] = "1"; os.environ["TRANSFORMERS_OFFLINE"] = "1"; os.environ["USE_TF"] = "0"
        torch.set_num_threads(2)
        model = AutoModel.from_pretrained(MODEL_ID, revision=REVISION, local_files_only=True,
            use_safetensors=True, low_cpu_mem_usage=True).to("cuda").eval()
        processor = AutoProcessor.from_pretrained(MODEL_ID, revision=REVISION, local_files_only=True, use_fast=False)
        saved = torch.load(checkpoint, map_location="cpu", weights_only=False)
        if saved.get("identity") != identity.get("identity") or saved.get("config_sha256") != identity.get("config_sha256"):
            raise RuntimeError("Checkpoint y configuración del entrenamiento no coinciden.")
        state = model.state_dict(); state.update(saved["trainable_weights"]); model.load_state_dict(state)
        head = Head(int(model.config.vision_config.hidden_size), len(labels)).to("cuda").eval()
        head.load_state_dict(saved["head"])
        loader = DataLoader(ValidationRows(rows, labels, processor), batch_size=2,
                            shuffle=False, num_workers=0, pin_memory=False)
        probabilities, truth = [], []
        with torch.inference_mode():
            for pixels, target in loader:
                with torch.autocast("cuda", dtype=torch.bfloat16):
                    logits = head(model.get_image_features(pixel_values=pixels.to("cuda")).float())
                probabilities.append(logits.float().softmax(1).cpu().numpy())
                truth.extend(target.numpy().tolist())
        probs = np.concatenate(probabilities); truth = np.asarray(truth, dtype=np.int64)
        raw_metrics = metrics(probs, truth, labels)
        gate = choose_gate(probs, truth, labels)
        if sha(checkpoint) != artifact_sha:
            raise RuntimeError("El checkpoint cambió durante la calibración de validation.")
        result = {"created": datetime.now().astimezone().isoformat(), "run_dir": str(out),
            "checkpoint_sha256": artifact_sha, "split_sha256": split_sha,
            "checkpoint_epoch": saved.get("epoch"), "validation_rows": len(rows), "raw_top1_metrics": raw_metrics,
            "acceptance_gate_global": gate, "gate_selection_rule": "maximize validation coverage subject to accepted precision>=0.95 and unknown FAR<=0.05",
            "test_read": False, "holdout_read": False, "used_for_training": False,
            "used_for_acceptance_calibration": True, "human_decisions_modified": False,
            "images_opened": "validation only"}
        tmp = result_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, result_path)
        print(json.dumps({"status": "calibrated_validation_only", "checkpoint_sha256": artifact_sha,
            "raw_accuracy": raw_metrics["accuracy"], "raw_macro_f1": raw_metrics["macro_f1"],
            "acceptance_gate": gate, "test_read": False}, ensure_ascii=False), flush=True)
    finally:
        try:
            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        lock.close()


if __name__ == "__main__":
    main()
