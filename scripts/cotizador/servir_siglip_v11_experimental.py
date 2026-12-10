"""Servicio experimental de inferencia del freeze SigLIP v11; no modifica v10."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageOps, UnidentifiedImageError
from torch import nn

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
STATE = ROOT / "dataset-mision-10-20261207"
FROZEN = STATE / "siglip-seleccion-validacion-congelado-20261207"
MODEL_ID = "google/siglip-base-patch16-224"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
MAX_BYTES = 8 * 1024 * 1024
INFER_LOCK = threading.Lock()


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class Head(nn.Module):
    def __init__(self, width: int, classes: int):
        super().__init__()
        self.norm = nn.LayerNorm(width)
        self.fc = nn.Linear(width, classes)

    def forward(self, features):
        return self.fc(self.norm(features))


class Predictor:
    def __init__(self, artifact: Path, selection: Path):
        os.environ.setdefault("USE_TF", "0")
        from transformers import AutoModel, AutoProcessor

        self.selection = json.loads(selection.read_text(encoding="utf-8"))
        if self.selection.get("test_read") is not False:
            raise RuntimeError("La selección declara lectura previa del test")
        self.artifact = artifact.resolve()
        self.artifact_sha = sha(self.artifact)
        if self.artifact_sha != self.selection.get("artifact_sha256"):
            raise RuntimeError("SHA del artefacto no coincide con el freeze")
        if self.selection.get("winner") != "siglip_v11_opencode_v2_partial":
            raise RuntimeError("El artefacto no es el candidato congelado v11 esperado")
        self.labels = list(self.selection["validation"]["confusion_matrix"]["labels"])
        if len(self.labels) != 11 or "__desconocido__" not in self.labels:
            raise RuntimeError("El freeze no contiene las 10 clases y desconocido")

        revision_dir = Path.home() / ".cache/huggingface/hub/models--google--siglip-base-patch16-224/snapshots" / REVISION
        expected_files = self.selection["base_files_sha256"]["siglip"]
        actual_files = {p.relative_to(revision_dir).as_posix(): sha(p)
                        for p in sorted(revision_dir.rglob("*")) if p.is_file()}
        if actual_files != expected_files:
            raise RuntimeError("Pesos o preprocesador base no coinciden con el freeze")

        checkpoint = torch.load(self.artifact, map_location="cpu", weights_only=False)
        self.model = AutoModel.from_pretrained(
            MODEL_ID, revision=REVISION, local_files_only=True,
            use_safetensors=True, low_cpu_mem_usage=True,
        ).eval()
        state = self.model.state_dict()
        state.update(checkpoint["trainable_weights"])
        self.model.load_state_dict(state)
        self.processor = AutoProcessor.from_pretrained(
            MODEL_ID, revision=REVISION, local_files_only=True, use_fast=False,
        )
        self.head = Head(int(self.model.config.vision_config.hidden_size), len(self.labels))
        self.head.load_state_dict(checkpoint["head"])
        self.head.eval()
        self.device = torch.device("cpu")
        self.model.to(self.device)
        torch.set_num_threads(2)
        torch.set_grad_enabled(False)
        gate = self.selection.get("acceptance_gate_global") or {}
        self.threshold = float(gate["threshold"])
        self.margin = float(gate["margin"])

    def predict(self, raw: bytes) -> dict:
        if not raw or len(raw) > MAX_BYTES:
            raise ValueError("Imagen vacía o mayor a 8 MB")
        Image.MAX_IMAGE_PIXELS = 20_000_000
        try:
            with Image.open(io.BytesIO(raw)) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((4096, 4096))
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError("No se pudo leer la imagen; prueba JPEG, PNG o WebP") from exc
        started = time.perf_counter()
        with INFER_LOCK, torch.inference_mode():
            pixels = self.processor(images=image, return_tensors="pt")["pixel_values"]
            logits = self.head(self.model.get_image_features(pixel_values=pixels).float())
            probs = logits.softmax(dim=1)[0].cpu().numpy()
        order = np.argsort(probs)[::-1]
        best, second = int(order[0]), int(order[1])
        label = self.labels[best]
        accepted = (label != "__desconocido__" and probs[best] >= self.threshold
                    and probs[best] - probs[second] >= self.margin)
        top = [{"label": self.labels[int(i)], "score": float(probs[int(i)])}
               for i in order if self.labels[int(i)] != "__desconocido__"][:3]
        return {
            "top": top, "accepted": bool(accepted),
            "unknown_score": float(probs[self.labels.index("__desconocido__")]),
            "confidence": float(probs[best]), "acceptance_threshold": self.threshold,
            "acceptance_margin": self.margin,
            "ms": round((time.perf_counter() - started) * 1000, 1),
            "model": "SigLIP v11 experimental (freeze validación)",
            "model_sha256": self.artifact_sha,
            "requires_human_confirmation": True,
            "technical_compatibility_assessed": False,
        }


class Handler(BaseHTTPRequestHandler):
    predictor: Predictor | None = None
    def log_message(self, *_):
        pass
    def respond(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path != "/health":
            return self.respond(404, {"ready": False})
        p = self.predictor
        self.respond(200, {"ready": True, "labels": p.labels,
            "model_sha256": p.artifact_sha, "candidate": "siglip_v11_opencode_v2_partial",
            "device": str(p.device), "experimental": True})
    def do_POST(self):
        if self.path != "/predict":
            return self.respond(404, {"success": False})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            mime = self.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if size <= 0 or size > MAX_BYTES:
                return self.respond(413, {"success": False, "message": "Imagen vacía o mayor a 8 MB"})
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                return self.respond(415, {"success": False, "message": "Formato no permitido"})
            self.respond(200, {"success": True, "data": self.predictor.predict(self.rfile.read(size))})
        except ValueError as exc:
            self.respond(400, {"success": False, "message": str(exc)})
        except Exception as exc:
            self.respond(500, {"success": False, "message": "Fallo de inferencia experimental", "detail": str(exc)[:200]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=3189)
    parser.add_argument("--artifact", type=Path, default=FROZEN / "selected-model.pt")
    parser.add_argument("--selection", type=Path, default=FROZEN / "selection.json")
    args = parser.parse_args()
    predictor = Predictor(args.artifact, args.selection)
    Handler.predictor = predictor
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    state_path = STATE / "siglip-v11-experimental-service.json"
    state = {"ready": True, "pid": os.getpid(), "port": args.port,
        "artifact": str(predictor.artifact), "artifact_sha256": predictor.artifact_sha,
        "device": str(predictor.device), "experimental": True,
        "started": datetime.now().astimezone().isoformat()}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(state, ensure_ascii=False), flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        state_path.write_text(json.dumps({**state, "ready": False,
            "stopped": datetime.now().astimezone().isoformat()}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
