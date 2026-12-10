"""Partial SigLIP fine-tune on audited train-only v11; compare on frozen v10 val.

The script refuses to read test, requires the existing dataset/GPU lock, caps
batch/worker usage, and checkpoints trainable weights plus optimizer each epoch.
"""
from __future__ import annotations

import hashlib
import argparse
import json
import msvcrt
import os
import random
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import psutil
import torch
import joblib
from PIL import Image, ImageOps
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score
from torch import nn
from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler


MODEL_ID = "google/siglip-base-patch16-224"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
REPO = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
DATASET = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-independent-clean"
OUT = ROOT / "dataset-mision-10-20261207/siglip-partial-v11-sampler-20261207"
V10_ARTIFACT = ROOT / "dataset-mision-10-20261207/siglip-classifiers-v10-fixed-c3/siglip-v10-class-gate-p980-far020.joblib"
SEED = 7122026
RAM_FLOOR = int(1.5 * 1024**3)
VRAM_FLOOR = int(4.0 * 1024**3)


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def get_free_vram() -> int:
    result = os.popen("nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits").read().strip()
    return int(result.splitlines()[0]) * 1024**2


class Images(Dataset):
    def __init__(self, rows: list[dict], labels: list[str], processor, training: bool):
        self.rows, self.labels, self.processor, self.training = rows, labels, processor, training

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, idx):
        row = self.rows[idx]
        path = Path(row["path"])
        with Image.open(path) as im:
            image = ImageOps.exif_transpose(im).convert("RGB")
            if self.training:
                if random.random() < 0.5:
                    image = ImageOps.mirror(image)
                # Keep most of the vehicle while varying framing; no synthetic crops.
                w, h = image.size
                scale = random.uniform(0.88, 1.0)
                cw, ch = int(w * scale), int(h * scale)
                x = random.randint(0, max(0, w - cw)); y = random.randint(0, max(0, h - ch))
                image = image.crop((x, y, x + cw, y + ch))
        pixel = self.processor(images=image, return_tensors="pt")["pixel_values"][0]
        return pixel, self.labels.index(row["modelo"])


class Head(nn.Module):
    def __init__(self, width: int, classes: int):
        super().__init__()
        self.norm = nn.LayerNorm(width)
        self.fc = nn.Linear(width, classes)

    def forward(self, x):
        return self.fc(self.norm(x))


def audit_split(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes(); data = json.loads(raw)
    cleaning_path = path.parent / "audit-cleaning.json"
    cleaning = json.loads(cleaning_path.read_bytes())
    if cleaning.get("split_sha256") != hashlib.sha256(raw).hexdigest():
        raise RuntimeError("El informe de limpieza no coincide con el manifiesto v11.")
    if cleaning.get("test_rows_read") is not False or cleaning.get("human_decisions_modified") is not False:
        raise RuntimeError("La limpieza tocó test o votos humanos; el corte queda bloqueado.")
    if len(data.get("labels", [])) != 11 or "__desconocido__" not in data["labels"]:
        raise RuntimeError("El corte debe contener diez vehículos y desconocido.")
    seen = {}
    for part in ("train", "val", "test"):
        for row in data[part]:
            digest = str(row.get("sha256", "")).lower()
            if len(digest) != 64 or digest in seen:
                raise RuntimeError(f"SHA faltante/duplicado en {part}: {digest}")
            seen[digest] = part
            if not Path(row["path"]).is_file():
                raise RuntimeError(f"Falta imagen {digest}")
    for field in ("grupo", "grupo_fisico"):
        sets = [{str(r.get(field) or "").casefold() for r in data[p] if r.get(field)} for p in ("train", "val", "test")]
        if any(sets[i] & sets[j] for i in range(3) for j in range(i)):
            raise RuntimeError(f"Fuga de {field} entre particiones")
    for split in ("val", "test"):
        if any(r.get("estado_etiqueta") in ("provisional_ia", "alta_confianza_ia") or r.get("origen_revision") == "ia_solo_train" for r in data[split]):
            raise RuntimeError(f"{split} contiene filas IA-only")
    return data, hashlib.sha256(raw).hexdigest()


def collect_trainable(model: nn.Module) -> dict[str, torch.Tensor]:
    names = ("vision_model.encoder.layers.11.", "vision_model.post_layernorm.", "vision_model.head.")
    return {k: v.detach().cpu().clone() for k, v in model.state_dict().items() if k.startswith(names)}


def metric_summary(probs, truth, labels, gates=None):
    y = np.asarray(truth, dtype=np.int64)
    pred = probs.argmax(1)
    report = classification_report(y, pred, labels=np.arange(len(labels)), target_names=labels,
                                   output_dict=True, zero_division=0)
    result = {"samples": len(y), "accuracy": float(accuracy_score(y, pred)),
            "macro_f1": float(f1_score(y, pred, labels=np.arange(len(labels)), average="macro", zero_division=0)),
            "per_class": {name: report[name] for name in labels},
            "confusion_matrix": {"labels": labels, "counts": confusion_matrix(y, pred, labels=np.arange(len(labels))).tolist()}}
    if gates is not None:
        accept = np.zeros(len(y), dtype=bool)
        for i, label_id in enumerate(pred):
            label = labels[int(label_id)]
            gate = gates.get(label, {})
            threshold = gate.get("threshold")
            margin = gate.get("margin")
            ordered = np.sort(probs[i])
            accept[i] = (label != "__desconocido__" and threshold is not None and margin is not None
                         and ordered[-1] >= threshold and ordered[-1] - ordered[-2] >= margin)
        unknown = labels.index("__desconocido__")
        result.update({"coverage": float(accept.mean()), "accepted_count": int(accept.sum()),
                       "accepted_precision": float((pred[accept] == y[accept]).mean()) if accept.any() else 0.0,
                       "unknown_false_accept_rate": float(accept[y == unknown].mean()) if np.any(y == unknown) else 0.0,
                       "acceptance_gates_source": "frozen v10 class gates; no retuning"})
    return result


def baseline_v10_metrics(rows, labels):
    # Compute v10 on the exact same clean validation rows using cached embeddings.
    from optimizar_clasificadores_siglip import matrix
    import joblib
    x, audit = matrix("siglip", rows)
    bundle = joblib.load(V10_ARTIFACT)
    if bundle.get("labels") != labels:
        raise RuntimeError("Las clases del respaldo v10 no coinciden con el corte v11 limpio.")
    raw = np.asarray(bundle["model"].predict_proba(x), dtype=np.float64)
    probs = np.zeros((len(rows), len(labels)), dtype=np.float64)
    for col, class_id in enumerate(bundle["model"].classes_):
        probs[:, int(class_id)] = raw[:, col]
    truth = [labels.index(r["modelo"]) for r in rows]
    return metric_summary(probs, truth, labels, bundle.get("thresholds_by_class")), audit


def evaluate(model, head, loader, labels, device, gates):
    model.eval(); head.eval(); truth, probs_all = [], []
    with torch.inference_mode():
        for pixels, y in loader:
            pixels = pixels.to(device, non_blocking=False)
            with torch.autocast("cuda", dtype=torch.bfloat16):
                feats = model.get_image_features(pixel_values=pixels).float()
                logits = head(feats)
            # CUDA autocast may produce BF16 logits; NumPy has no BF16 dtype.
            probs_all.append(logits.float().softmax(1).cpu().numpy())
            truth.extend(y.numpy().tolist())
    probs = np.concatenate(probs_all); y = np.asarray(truth)
    return metric_summary(probs, y, labels, gates), probs


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true", help="reanuda solo desde checkpoint compatible")
    args = parser.parse_args()
    if OUT.exists() and not args.resume:
        # The persistent supervisor creates this directory and append-only
        # logs before launching a fresh run.  Reuse only that empty run shell;
        # never overwrite metrics, identity, checkpoints, or model artifacts.
        allowed = {"run.log", "run.err.log"}
        present = {p.name for p in OUT.iterdir()}
        if present - allowed:
            raise FileExistsError(f"El destino del experimento ya contiene artefactos; no se sobrescribe: {OUT}")
    if args.resume and not (OUT / "resume-checkpoint.pt").is_file():
        raise FileNotFoundError("No hay checkpoint recuperable para reanudar.")
    OUT.mkdir(parents=True, exist_ok=True)
    data, split_sha = audit_split(DATASET / "splits.json")
    v10 = ROOT / "dataset-mision-10-20261207/siglip-classifiers-v10-fixed-c3/summary.json"
    baseline_v10_record = json.loads(v10.read_text(encoding="utf-8"))["selected"]["metrics"]
    if not torch.cuda.is_available():
        atomic_json(OUT / "state.json", {"state": "blocked_no_cuda", "updated": datetime.now().astimezone().isoformat()})
        return 75
    free_ram = psutil.virtual_memory().available
    free_vram = get_free_vram()
    if free_ram < RAM_FLOOR or free_vram < VRAM_FLOOR:
        state = {"state": "retryable_resource_wait", "ram_available_bytes": free_ram,
                 "ram_safety_floor_bytes": RAM_FLOOR, "vram_available_bytes": free_vram,
                 "vram_safety_floor_bytes": VRAM_FLOOR, "updated": datetime.now().astimezone().isoformat()}
        atomic_json(OUT / "state.json", state)
        print(json.dumps(state), flush=True)
        return 75

    lock_path = ROOT / "ciclo.lock"
    lock = lock_path.open("a+b")
    if lock.seek(0, os.SEEK_END) == 0:
        lock.write(b"0"); lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        atomic_json(OUT / "state.json", {"state": "retryable_cycle_lock_busy", "updated": datetime.now().astimezone().isoformat()})
        return 75

    started = time.time(); seed = SEED
    random.seed(seed); np.random.seed(seed); torch.manual_seed(seed); torch.cuda.manual_seed_all(seed)
    torch.set_num_threads(2); torch.backends.cudnn.benchmark = False
    os.environ["HF_HOME"] = str(Path.home() / ".cache" / "huggingface")
    os.environ["HF_HUB_OFFLINE"] = "1"; os.environ["TRANSFORMERS_OFFLINE"] = "1"; os.environ["USE_TF"] = "0"
    try:
        from transformers import AutoModel, AutoProcessor
        processor = AutoProcessor.from_pretrained(MODEL_ID, revision=REVISION, local_files_only=True, use_fast=False)
        model = AutoModel.from_pretrained(MODEL_ID, revision=REVISION, local_files_only=True,
                                          use_safetensors=True, low_cpu_mem_usage=True).to("cuda")
        if not hasattr(model.vision_model.encoder.layers[-1], "self_attn"):
            raise RuntimeError("La última capa SigLIP tiene estructura distinta a la esperada.")
        for parameter in model.parameters():
            parameter.requires_grad_(False)
        for module in (model.vision_model.encoder.layers[-1], model.vision_model.post_layernorm,
                       model.vision_model.head):
            for parameter in module.parameters():
                parameter.requires_grad_(True)
        # The frozen prefix produces tensors with requires_grad=False. Reentrant
        # checkpointing would silently skip gradients for the trainable last block.
        # Keep only one small batch in memory instead.
        width = int(model.config.vision_config.hidden_size)
        head = Head(width, len(data["labels"])).to("cuda")
        train_ds = Images(data["train"], data["labels"], processor, True)
        val_ds = Images(data["val"], data["labels"], processor, False)
        counts = np.bincount([data["labels"].index(r["modelo"]) for r in data["train"]], minlength=len(data["labels"]))
        # Test one balancing mechanism at a time: inverse-frequency sampling,
        # with ordinary unweighted cross entropy (no class weights).
        sample_weights = torch.tensor(
            [1.0 / max(int(counts[data["labels"].index(r["modelo"])]), 1) for r in data["train"]],
            dtype=torch.double)
        sampler = WeightedRandomSampler(sample_weights, num_samples=len(train_ds), replacement=True)
        train_loader = DataLoader(train_ds, batch_size=2, sampler=sampler, num_workers=0,
                                  pin_memory=False, persistent_workers=False)
        val_loader = DataLoader(val_ds, batch_size=2, shuffle=False, num_workers=0,
                                pin_memory=False, persistent_workers=False)
        criterion = nn.CrossEntropyLoss(label_smoothing=.02)
        last_params = [p for n, p in model.named_parameters() if p.requires_grad]
        optimizer = torch.optim.AdamW([{"params": last_params, "lr": 1e-5},
                                       {"params": head.parameters(), "lr": 5e-4}], weight_decay=.01)
        scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode="max", factor=.5, patience=1, min_lr=1e-6)
        if not torch.cuda.is_bf16_supported():
            raise RuntimeError("RTX/driver no informa soporte BF16; no se inicia fine-tuning numéricamente inseguro.")
        scaler = None
        clean_baseline, baseline_embedding_audit = baseline_v10_metrics(data["val"], data["labels"])
        frozen_bundle = joblib.load(V10_ARTIFACT)
        acceptance_gates = frozen_bundle.get("thresholds_by_class", {})
        max_epochs = 6; accumulation = 4; best_score = (-1.0, -1.0); stale = 0; history=[]; start_epoch=0
        identity = {"model": MODEL_ID, "revision": REVISION, "split_sha256": split_sha,
                    "dataset": str(DATASET), "train_rows": len(train_ds), "val_rows": len(val_ds),
                    "test_rows_read": False, "trainable": "last_vision_transformer_layer+post_layernorm+attention_pooling_head+linear_head",
                    "trainable_layers_frozen": 11, "optimizer": "AdamW", "lr_backbone": 1e-5,
                    "lr_head": 5e-4, "class_weight": None,
                    "sampling_strategy": "inverse_frequency_weighted_random_sampler_replacement",
                    "batch_size": 2, "gradient_accumulation": accumulation, "num_workers": 0,
                    "precision": "cuda_bf16_amp", "gradient_checkpointing": False, "seed": seed}
        config_sha = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        if args.resume:
            saved = torch.load(OUT / "resume-checkpoint.pt", map_location="cpu", weights_only=False)
            if saved.get("identity") != identity or saved.get("config_sha256") != config_sha:
                raise RuntimeError("El checkpoint no corresponde a esta arquitectura, configuración o partición.")
            current = model.state_dict()
            current.update(saved["trainable_weights"])
            model.load_state_dict(current)
            head.load_state_dict(saved["head"])
            optimizer.load_state_dict(saved["optimizer"])
            scheduler.load_state_dict(saved["scheduler"])
            if saved.get("scaler") is not None:
                raise RuntimeError("Checkpoint scaler inesperado para la configuración BF16.")
            history = saved["history"]
            best_score = tuple(saved["best_score"])
            start_epoch = int(saved["epoch"])
            torch.set_rng_state(saved["torch_rng"])
            torch.cuda.set_rng_state_all(saved["cuda_rng"])
            print(json.dumps({"event":"resume_loaded","epoch":start_epoch,"best_score":best_score,
                              "checkpoint":str(OUT/"resume-checkpoint.pt")},ensure_ascii=False),flush=True)
        print(json.dumps({"event": "training_start", "pid": os.getpid(), "identity": identity,
                          "config_sha256": config_sha, "baseline_v10_clean_validation": clean_baseline,
                          "ram_available_gib": round(psutil.virtual_memory().available / 1024**3, 2),
                          "vram_available_mib": round(get_free_vram() / 1024**2), "checkpoint_dir": str(OUT)}, ensure_ascii=False), flush=True)
        atomic_json(OUT / "identity.json", {"identity": identity, "config_sha256": config_sha,
                                             "baseline_v10_clean_validation": clean_baseline,
                                             "v10_embedding_audit": baseline_embedding_audit,
                                             "baseline_v10_full_validation_reference": baseline_v10_record,
                                             "test_read": False})
        gradient_verified = False
        for epoch in range(start_epoch, max_epochs):
            model.train(); head.train(); optimizer.zero_grad(set_to_none=True); loss_sum=0.0
            for step, (pixels, y) in enumerate(train_loader):
                pixels=pixels.to("cuda", non_blocking=False); y=y.to("cuda", non_blocking=False)
                with torch.autocast("cuda", dtype=torch.bfloat16):
                    feats=model.get_image_features(pixel_values=pixels).float()
                    logits=head(feats); loss=criterion(logits, y) / accumulation
                loss.backward(); loss_sum += float(loss.detach()) * len(y) * accumulation
                if (step + 1) % accumulation == 0 or step + 1 == len(train_loader):
                    torch.nn.utils.clip_grad_norm_(last_params + list(head.parameters()), 1.0)
                    if not gradient_verified:
                        grads = [p.grad for p in last_params if p.grad is not None]
                        finite = all(bool(torch.isfinite(g).all()) for g in grads)
                        nonzero = any(bool(torch.count_nonzero(g)) for g in grads)
                        if not grads or not finite or not nonzero:
                            raise RuntimeError("No se obtuvo gradiente válido en la última capa SigLIP; checkpoint inválido.")
                        gradient_verified = True
                    optimizer.step(); optimizer.zero_grad(set_to_none=True)
            ev, _ = evaluate(model, head, val_loader, data["labels"], "cuda", acceptance_gates)
            score=(ev["accuracy"], ev["macro_f1"]); scheduler.step(ev["macro_f1"])
            record={"epoch": epoch+1, "train_loss": loss_sum/len(train_ds), "val": ev,
                    "lr_backbone": optimizer.param_groups[0]["lr"], "lr_head": optimizer.param_groups[1]["lr"],
                    "ram_available_gib": round(psutil.virtual_memory().available/1024**3,2),
                    "vram_allocated_mib": round(torch.cuda.memory_allocated()/1024**2), "time": datetime.now().astimezone().isoformat()}
            history.append(record)
            state={"identity": identity, "config_sha256": config_sha, "epoch": epoch+1,
                   "trainable_weights": collect_trainable(model), "head": head.state_dict(),
                   "optimizer": optimizer.state_dict(), "scheduler": scheduler.state_dict(),
                   "scaler": None, "history": history,
                   "best_score": max(best_score, score),
                   "torch_rng": torch.get_rng_state(), "cuda_rng": torch.cuda.get_rng_state_all()}
            checkpoint=OUT/"resume-checkpoint.pt"; tmp=OUT/"resume-checkpoint.pt.tmp"
            torch.save(state,tmp); os.replace(tmp,checkpoint)
            if score > best_score:
                best_score=score; stale=0
                best={"identity":identity,"config_sha256":config_sha,"trainable_weights":collect_trainable(model),
                      "head":head.state_dict(),"validation":ev,"epoch":epoch+1,
                      "test_read":False,"published":False}
                tmp=OUT/"best-validation-candidate.pt.tmp"; torch.save(best,tmp); os.replace(tmp,OUT/"best-validation-candidate.pt")
            else:
                stale+=1
            atomic_json(OUT/"metrics.json",{"baseline_v10_clean_validation":clean_baseline,"history":history,
                       "best_validation":{"accuracy":best_score[0],"macro_f1":best_score[1]},
                       "test_read":False,"published":False,"split_sha256":split_sha})
            print(json.dumps({"event":"epoch_complete", "epoch":epoch+1,"train_loss":record["train_loss"],
                              "val_accuracy":ev["accuracy"],"val_macro_f1":ev["macro_f1"],
                              "val_coverage":ev.get("coverage"),"accepted_precision":ev.get("accepted_precision"),
                              "baseline_accuracy":clean_baseline.get("accuracy"),"baseline_macro_f1":clean_baseline.get("macro_f1"),
                              "checkpoint":str(checkpoint),"elapsed_min":round((time.time()-started)/60,1)},ensure_ascii=False),flush=True)
            if stale>=2:
                break
        atomic_json(OUT/"state.json",{"state":"complete","pid":os.getpid(),"identity":identity,
                    "best_validation":{"accuracy":best_score[0],"macro_f1":best_score[1]},
                    "test_read":False,"published":False,"elapsed_seconds":time.time()-started,
                    "completed":datetime.now().astimezone().isoformat()})
        return 0
    except torch.cuda.OutOfMemoryError as exc:
        torch.cuda.empty_cache()
        atomic_json(OUT/"state.json",{"state":"retryable_cuda_oom","error":str(exc),"pid":os.getpid(),
                    "checkpoint":str(OUT/"resume-checkpoint.pt"),"updated":datetime.now().astimezone().isoformat()})
        raise
    except Exception as exc:
        atomic_json(OUT/"state.json",{"state":"failed_recoverable","error":repr(exc),"pid":os.getpid(),
                    "checkpoint":str(OUT/"resume-checkpoint.pt"),"updated":datetime.now().astimezone().isoformat()})
        raise
    finally:
        try:
            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
