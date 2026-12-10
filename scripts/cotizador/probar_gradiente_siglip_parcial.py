"""One-batch CUDA autograd probe on one v11 train image (no test access)."""
import hashlib
import json
import msvcrt
import os
from pathlib import Path

import torch
from PIL import Image, ImageOps
from torch import nn

MODEL = "google/siglip-base-patch16-224"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
DATASET = Path(__file__).resolve().parents[2] / "docs/cotizador-dataset/prioritario-10-20261207-v11-provisional-clean/splits.json"


def main():
    os.environ["HF_HOME"] = str(Path.home() / ".cache" / "huggingface")
    os.environ["HF_HUB_OFFLINE"] = "1"; os.environ["TRANSFORMERS_OFFLINE"] = "1"; os.environ["USE_TF"] = "0"
    torch.set_grad_enabled(True); torch.set_num_threads(2)
    lock = (ROOT / "ciclo.lock").open("a+b")
    if lock.seek(0, os.SEEK_END) == 0: lock.write(b"0"); lock.flush()
    lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    try:
        from transformers import AutoModel, AutoProcessor
        split = json.loads(DATASET.read_bytes()); labels = split["labels"]; row = split["train"][0]
        path = Path(row["path"]); digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != row["sha256"]: raise RuntimeError("SHA del ejemplo train incorrecto")
        processor = AutoProcessor.from_pretrained(MODEL, revision=REVISION, local_files_only=True, use_fast=False)
        model = AutoModel.from_pretrained(MODEL, revision=REVISION, local_files_only=True,
                                          use_safetensors=True, low_cpu_mem_usage=True).to("cuda")
        model.requires_grad_(False)
        for module in (model.vision_model.encoder.layers[-1], model.vision_model.post_layernorm, model.vision_model.head):
            module.requires_grad_(True)
        model.train()
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            pixels = processor(images=image, return_tensors="pt")["pixel_values"].to("cuda")
        feats_width = int(model.config.vision_config.hidden_size)
        classifier = nn.Linear(feats_width, len(labels)).to("cuda")
        optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad] + list(classifier.parameters()), lr=1e-5)
        optimizer.zero_grad(set_to_none=True)
        with torch.autocast("cuda", dtype=torch.bfloat16):
            feats = model.get_image_features(pixel_values=pixels).float()
            loss = nn.CrossEntropyLoss()(classifier(feats), torch.tensor([labels.index(row["modelo"])], device="cuda"))
        loss.backward()
        trainable = []
        for name, param in model.named_parameters():
            if param.requires_grad:
                grad = param.grad
                trainable.append({"name": name, "grad_none": grad is None,
                    "grad_finite": bool(torch.isfinite(grad).all()) if grad is not None else False,
                    "grad_nonzero": bool(torch.count_nonzero(grad)) if grad is not None else False})
        print(json.dumps({"loss": float(loss.detach()), "feature_shape": list(feats.shape),
            "amp": "bfloat16", "scale": None,
            "model_grad_enabled": torch.is_grad_enabled(), "trainable_parameters": len(trainable),
            "with_grad": sum(not x["grad_none"] for x in trainable),
            "nonzero_grad": sum(x["grad_nonzero"] for x in trainable), "probe_sha": digest,
            "split": "train", "test_read": False, "details": trainable}, ensure_ascii=False), flush=True)
    finally:
        lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1); lock.close()


if __name__ == "__main__": main()
