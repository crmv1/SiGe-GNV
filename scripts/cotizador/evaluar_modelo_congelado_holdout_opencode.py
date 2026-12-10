"""Evaluate the frozen validation winner once on OpenCode's independent 220-row holdout."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import psutil
import torch
from PIL import Image, ImageOps
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score, precision_score, recall_score
from torch import nn
from torch.utils.data import DataLoader, Dataset
from transformers import AutoModel, AutoProcessor

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
STATE = ROOT / "dataset-mision-10-20261207"
FROZEN = STATE / "siglip-seleccion-validacion-congelado-20261207"
SAMPLE = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-muestra-independiente/muestra.csv"
VERIFY = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-muestra-independiente/verificacion.json"
AUDIT = STATE / "holdout-v11-opencode-v2-metadata-audit.json"
MODEL_SPECS = {
    "siglip": ("google/siglip-base-patch16-224", "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"),
    "clip": ("laion/CLIP-ViT-B-32-laion2B-s34B-b79K", "1a25a446712ba5ee05982a381eed697ef9b435cf"),
}
UNKNOWN = "__desconocido__"


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def base_files_sha(feature_order: list[str]) -> dict:
    result = {}
    for engine in feature_order:
        model_id, revision = MODEL_SPECS[engine]
        base = Path.home() / ".cache/huggingface/hub" / ("models--" + model_id.replace("/", "--")) / "snapshots" / revision
        if not base.is_dir():
            raise FileNotFoundError(base)
        result[engine] = {p.relative_to(base).as_posix(): sha(p) for p in sorted(base.rglob("*")) if p.is_file()}
    return result


class Head(nn.Module):
    def __init__(self, width: int, classes: int):
        super().__init__()
        self.norm = nn.LayerNorm(width)
        self.fc = nn.Linear(width, classes)

    def forward(self, x):
        return self.fc(self.norm(x))


class Holdout(Dataset):
    def __init__(self, rows, labels, siglip_processor, clip_processor=None):
        self.rows, self.labels = rows, labels
        self.siglip_processor, self.clip_processor = siglip_processor, clip_processor

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        row = self.rows[i]
        path = Path(row["archivo"])
        if sha(path) != row["sha256"].lower():
            raise RuntimeError(f"Integridad SHA falló en muestra {row['sample_id']}")
        with Image.open(path) as im:
            image = ImageOps.exif_transpose(im).convert("RGB")
        sig_pixels = self.siglip_processor(images=image, return_tensors="pt")["pixel_values"][0]
        clip_pixels = (self.clip_processor(images=image, return_tensors="pt")["pixel_values"][0]
                       if self.clip_processor else torch.empty(0))
        return sig_pixels, clip_pixels, self.labels.index(row["modelo_esperado"]), row["sample_id"]


def main() -> None:
    result_path = FROZEN / "independent-holdout-metrics.json"
    if result_path.exists():
        raise FileExistsError(f"No se repite la evaluación independiente: {result_path}")
    selected_path = FROZEN / "selection.json"
    if not selected_path.is_file():
        raise FileNotFoundError("Primero se congela el candidato usando exclusivamente validation.")
    selected = json.loads(selected_path.read_text(encoding="utf-8"))
    if selected.get("test_read") is not False:
        raise RuntimeError("La selección ya leyó test; evaluación bloqueada.")
    artifact = Path(selected["artifact"])
    artifact_sha_before = sha(artifact)
    if artifact_sha_before != selected["artifact_sha256"]:
        raise RuntimeError("El artefacto no coincide con el SHA congelado.")
    feature_order = selected["feature_order"]
    base_before = base_files_sha(feature_order)
    if base_before != selected["base_files_sha256"]:
        raise RuntimeError("Los pesos base o preprocesadores cambiaron tras el congelamiento.")

    # Selection is frozen on disk before reading the holdout CSV or pixels.
    holdout_raw = SAMPLE.read_bytes()
    verify = json.loads(VERIFY.read_text(encoding="utf-8"))
    if verify.get("estado_verificado") is not True or verify.get("total") != 220 or verify.get("test_leido") is not False:
        raise RuntimeError("La verificación previa del holdout no cumple los controles.")
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    if (audit.get("sha_overlap") or audit.get("group_overlap") or audit.get("phash_le_4_overlap")
            or audit.get("images_opened") is not False or audit.get("labels_used") is not False
            or audit.get("split_sha256") != selected.get("split_sha256")):
        raise RuntimeError("El corte v11 cruza el holdout; prueba independiente bloqueada.")
    split_path = Path(selected["dataset"]) / "splits.json"
    split = json.loads(split_path.read_text(encoding="utf-8"))
    if hashlib.sha256(split_path.read_bytes()).hexdigest() != selected.get("split_sha256"):
        raise RuntimeError("Cambió el split tras el congelamiento.")
    rows = list(csv.DictReader(holdout_raw.decode("utf-8-sig").splitlines()))
    labels = split["labels"]
    counts = Counter(row["modelo_esperado"] for row in rows)
    if len(rows) != 220 or set(counts) != set(labels) or any(counts[x] != 20 for x in labels):
        raise RuntimeError(f"Holdout inesperado: n={len(rows)}, clases={counts}")
    split_sha_set = {r["sha256"].lower() for part in ("train", "val", "test") for r in split[part]}
    if split_sha_set & {r["sha256"].lower() for r in rows}:
        raise RuntimeError("Un SHA del holdout aparece en el corte congelado.")

    winner = selected["winner"]
    partial_winners = ("siglip_v11_partial", "siglip_v11_partial_lr3e6", "siglip_v11_partial_sampler",
        "siglip_v11_opencode_v2_partial", "siglip_v11_opencode_v2_last2")
    global_gate = selected.get("acceptance_gate_global") or {}
    sig_model_id, sig_revision = MODEL_SPECS["siglip"]
    model = AutoModel.from_pretrained(sig_model_id, revision=sig_revision, local_files_only=True,
        use_safetensors=True, low_cpu_mem_usage=True).eval()
    sig_processor = AutoProcessor.from_pretrained(sig_model_id, revision=sig_revision, local_files_only=True,
        **({"use_fast": False} if winner in ("siglip_v11_partial", "siglip_v11_partial_lr3e6", "siglip_v11_partial_sampler", "siglip_v11_opencode_v2_partial", "siglip_v11_opencode_v2_last2") else {}))
    clip_model = clip_processor = bundle = head = None
    if winner in partial_winners:
        checkpoint = torch.load(artifact, map_location="cpu", weights_only=False)
        state = model.state_dict(); state.update(checkpoint["trainable_weights"]); model.load_state_dict(state)
        head = Head(int(model.config.vision_config.hidden_size), len(labels))
        head.load_state_dict(checkpoint["head"])
        gates = selected.get("acceptance_gates_by_class", {})
    elif winner in ("siglip_v10_rbf_svc", "siglip_v11_embedding_classifier", "siglip_v11_opencode_v2_embedding_classifier"):
        bundle = joblib.load(artifact)
        if bundle.get("feature_order", ["siglip"]) != feature_order or bundle.get("labels") != labels:
            raise RuntimeError("El bundle o el orden de clases no coincide con el congelamiento.")
        if "clip" in feature_order:
            clip_id, clip_revision = MODEL_SPECS["clip"]
            clip_model = AutoModel.from_pretrained(clip_id, revision=clip_revision, local_files_only=True,
                use_safetensors=True, low_cpu_mem_usage=True).eval()
            clip_processor = AutoProcessor.from_pretrained(clip_id, revision=clip_revision, local_files_only=True)
        gates = bundle.get("thresholds_by_class", {})
    else:
        raise RuntimeError(f"Modelo congelado no reconocido: {winner}")

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if device.type == "cuda":
        usage = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True).stdout.strip().splitlines()[0].split(",")
        if int(usage[0].strip()) > 512 or int(usage[1].strip()) > 15:
            raise RuntimeError(f"GPU ocupada por otro trabajo; test no iniciado: {usage}")
    elif psutil.virtual_memory().available < 3 * 1024**3:
        raise RuntimeError("RAM insuficiente para inferencia CPU; test no iniciado.")
    model.to(device)
    if clip_model is not None:
        clip_model.to(device)
    if head is not None:
        head.to(device).eval()
    loader = DataLoader(Holdout(rows, labels, sig_processor, clip_processor), batch_size=2,
        shuffle=False, num_workers=0, pin_memory=False)
    truth, pred, probs_rows, sample_ids = [], [], [], []
    torch.set_num_threads(2)
    with torch.inference_mode():
        for sig_pixels, clip_pixels, y, ids in loader:
            sig_pixels = sig_pixels.to(device)
            if head is not None:
                with torch.autocast(device_type="cuda", dtype=torch.bfloat16,
                    enabled=device.type == "cuda" and torch.cuda.is_bf16_supported()):
                    logits = head(model.get_image_features(pixel_values=sig_pixels).float())
                probs = logits.float().softmax(1).cpu().numpy()
            else:
                with torch.autocast(device_type="cuda", dtype=torch.bfloat16,
                    enabled=device.type == "cuda" and torch.cuda.is_bf16_supported()):
                    features = torch.nn.functional.normalize(model.get_image_features(pixel_values=sig_pixels).float(), dim=1).cpu().numpy()
                    if clip_model is not None:
                        clip_pixels = clip_pixels.to(device)
                        clip_features = torch.nn.functional.normalize(clip_model.get_image_features(pixel_values=clip_pixels).float(), dim=1).cpu().numpy()
                    else:
                        clip_features = None
                if bundle.get("kind") == "cosine_prototype":
                    logits = (features @ bundle["prototypes"].T) / bundle["temperature"]
                    counts_by_class = bundle["class_counts"]
                    logits -= bundle.get("prior_bias", 0.0) * np.log(counts_by_class / counts_by_class.sum())[None, :]
                    logits -= logits.max(axis=1, keepdims=True)
                    exp_logits = np.exp(logits); probs = exp_logits / exp_logits.sum(axis=1, keepdims=True)
                else:
                    features_all = (np.concatenate([features, clip_features], axis=1).astype(np.float32)
                                    if clip_features is not None else features)
                    local = np.asarray(bundle["model"].predict_proba(features_all), dtype=np.float64)
                    probs = np.zeros((len(y), len(labels)), dtype=np.float64)
                    for col, class_id in enumerate(bundle["model"].classes_):
                        probs[:, int(class_id)] = local[:, col]
            y_np = y.numpy().astype(int)
            truth.extend(y_np.tolist()); pred.extend(probs.argmax(1).tolist())
            probs_rows.extend(probs.tolist()); sample_ids.extend(list(ids))

    truth_a = np.asarray(truth, dtype=int); pred_a = np.asarray(pred, dtype=int); probs_a = np.asarray(probs_rows)
    report = classification_report(truth_a, pred_a, labels=np.arange(len(labels)), target_names=labels,
        output_dict=True, zero_division=0)
    unknown_id = labels.index(UNKNOWN)
    accepted = np.zeros(len(truth_a), dtype=bool)
    for i, class_id in enumerate(pred_a):
        label = labels[int(class_id)]; gate = gates.get(label, {})
        order = np.sort(probs_a[i])
        threshold = (global_gate.get("threshold") if global_gate else
            gate.get("threshold", bundle.get("threshold") if bundle else None))
        margin = (global_gate.get("margin") if global_gate else
            gate.get("margin", bundle.get("margin") if bundle else None))
        accepted[i] = label != UNKNOWN and threshold is not None and margin is not None and order[-1] >= threshold and order[-1] - order[-2] >= margin
    bundle_payload = {"winner": winner, "artifact_sha256": artifact_sha_before,
        "base_models": selected["base_models"], "base_files": base_before,
        "preprocess": selected["preprocess"], "feature_order": feature_order, "kind": selected.get("kind")}
    bundle_sha = hashlib.sha256(json.dumps(bundle_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if bundle_sha != selected["bundle_sha256"]:
        raise RuntimeError("SHA del bundle modelo no coincide con el manifiesto congelado.")
    if sha(artifact) != artifact_sha_before or base_files_sha(feature_order) != base_before:
        raise RuntimeError("El artefacto o los pesos base cambiaron durante el test.")
    result = {"evaluated_at": datetime.now().astimezone().isoformat(), "winner": winner,
        "artifact_sha256_before": artifact_sha_before, "artifact_sha256_after": sha(artifact),
        "bundle_sha256": bundle_sha, "base_models": selected["base_models"], "feature_order": feature_order,
        "device": str(device), "holdout_manifest_sha256": hashlib.sha256(holdout_raw).hexdigest(),
        "holdout_verification_sha256": sha(VERIFY), "split_sha256": selected["split_sha256"],
        "samples": len(truth_a), "per_class_support": {labels[i]: int((truth_a == i).sum()) for i in range(len(labels))},
        "accuracy": float(accuracy_score(truth_a, pred_a)),
        "macro_precision": float(precision_score(truth_a, pred_a, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_recall": float(recall_score(truth_a, pred_a, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "macro_f1": float(f1_score(truth_a, pred_a, labels=np.arange(len(labels)), average="macro", zero_division=0)),
        "weighted_precision": float(precision_score(truth_a, pred_a, labels=np.arange(len(labels)), average="weighted", zero_division=0)),
        "weighted_recall": float(recall_score(truth_a, pred_a, labels=np.arange(len(labels)), average="weighted", zero_division=0)),
        "weighted_f1": float(f1_score(truth_a, pred_a, labels=np.arange(len(labels)), average="weighted", zero_division=0)),
        "per_class": {label: report[label] for label in labels},
        "confusion_matrix": {"labels": labels, "counts": confusion_matrix(truth_a, pred_a, labels=np.arange(len(labels))).tolist()},
        "coverage": float(accepted.mean()), "accepted_count": int(accepted.sum()),
        "accepted_precision": float((pred_a[accepted] == truth_a[accepted]).mean()) if accepted.any() else 0.0,
        "unknown_false_accept_rate": float(accepted[truth_a == unknown_id].mean()),
        "acceptance_gates_source": "validation-frozen gates only; no calibration on holdout",
        "by_identity_source": {source: {"n": sum(rows[i]["origen_identidad"] == source for i in range(len(rows))),
            "accuracy": float(np.mean([pred_a[i] == truth_a[i] for i in range(len(rows)) if rows[i]["origen_identidad"] == source]))}
            for source in sorted({r["origen_identidad"] for r in rows})},
        "test_read": True, "used_for_training_calibration_selection": False,
        "thresholds_changed": False, "human_decisions_modified": False,
        "prediction_rows": [{"sample_id": sample_ids[i], "expected": labels[int(truth_a[i])],
            "predicted": labels[int(pred_a[i])], "confidence": float(probs_a[i, pred_a[i]]),
            "accepted": bool(accepted[i])} for i in range(len(truth_a))]}
    temp = result_path.with_suffix(".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, result_path)
    keys = ("winner", "artifact_sha256_before", "artifact_sha256_after", "bundle_sha256", "samples", "accuracy",
        "macro_f1", "coverage", "accepted_precision", "unknown_false_accept_rate", "device", "test_read")
    print(json.dumps({k: result[k] for k in keys}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
