"""Select and freeze a validation winner; never reads the independent holdout."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
STATE = ROOT / "dataset-mision-10-20261207"
V11 = STATE / "siglip-partial-v11-independent-20261207"
V11_LR = STATE / "siglip-partial-v11-lr3e6-20261207"
V11_SAMPLER = STATE / "siglip-partial-v11-sampler-20261207"
V11_CLASSIFIER = STATE / "siglip-classifiers-v11-independent-clean-v1"
V10_ARTIFACT = STATE / "siglip-classifiers-v10-fixed-c3/siglip-v10-class-gate-p980-far020.joblib"
FROZEN = STATE / "siglip-seleccion-validacion-congelado-20261207"
MODEL_SPECS = {
    "siglip": {"model": "google/siglip-base-patch16-224", "revision": "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"},
    "clip": {"model": "laion/CLIP-ViT-B-32-laion2B-s34B-b79K", "revision": "1a25a446712ba5ee05982a381eed697ef9b435cf"},
}


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def base_fingerprints(feature_order: list[str]) -> dict:
    result = {}
    for engine in feature_order:
        if engine not in MODEL_SPECS:
            raise RuntimeError(f"Encoder no soportado: {engine}")
        spec = MODEL_SPECS[engine]
        cache = Path.home() / ".cache/huggingface/hub" / ("models--" + spec["model"].replace("/", "--")) / "snapshots" / spec["revision"]
        if not cache.is_dir():
            raise FileNotFoundError(f"No existe snapshot local: {cache}")
        files = {p.relative_to(cache).as_posix(): sha(p) for p in sorted(cache.rglob("*")) if p.is_file()}
        if not files:
            raise RuntimeError(f"Snapshot vacío: {engine}")
        result[engine] = files
    return result


def main() -> None:
    if FROZEN.exists():
        raise FileExistsError(f"No se sobrescribe selección congelada: {FROZEN}")
    identity = json.loads((V11 / "identity.json").read_text(encoding="utf-8"))
    metrics = json.loads((V11 / "metrics.json").read_text(encoding="utf-8"))
    if identity.get("test_read") is not False or metrics.get("test_read") is not False:
        raise RuntimeError("La selección declara lectura de test.")
    split_sha = identity["identity"]["split_sha256"]
    if split_sha != "dccbd44e66d1bf0fe5e06dea88a1ac3753c30b8f10937ecaff804db1f52ad00c":
        raise RuntimeError("El split limpio independiente cambió; auditar antes de congelar.")
    v10_metrics = metrics["baseline_v10_clean_validation"]
    best_epoch = max(metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
    v11_metrics = dict(best_epoch["val"], epoch=best_epoch["epoch"])
    candidates = [
        {"winner": "siglip_v10_rbf_svc", "source": V10_ARTIFACT, "validation": v10_metrics,
         "feature_order": ["siglip"], "kind": "sklearn_pipeline"},
        {"winner": "siglip_v11_partial", "source": V11 / "best-validation-candidate.pt",
         "validation": v11_metrics, "feature_order": ["siglip"], "kind": "partial_finetune"},
    ]
    lr_metrics_path = V11_LR / "metrics.json"
    if lr_metrics_path.is_file():
        lr_metrics = json.loads(lr_metrics_path.read_text(encoding="utf-8"))
        lr_identity = json.loads((V11_LR / "identity.json").read_text(encoding="utf-8"))
        if lr_metrics.get("test_read") is not False or lr_identity.get("test_read") is not False:
            raise RuntimeError("El fine-tuning con LR bajo declara lectura de test.")
        lr_best = max(lr_metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
        candidates.append({"winner": "siglip_v11_partial_lr3e6", "source": V11_LR / "best-validation-candidate.pt",
            "validation": dict(lr_best["val"], epoch=lr_best["epoch"]),
            "feature_order": ["siglip"], "kind": "partial_finetune_lr3e6"})
    sampler_metrics_path = V11_SAMPLER / "metrics.json"
    if sampler_metrics_path.is_file():
        sampler_metrics = json.loads(sampler_metrics_path.read_text(encoding="utf-8"))
        sampler_identity = json.loads((V11_SAMPLER / "identity.json").read_text(encoding="utf-8"))
        if (sampler_metrics.get("test_read") is not False or sampler_identity.get("test_read") is not False
                or sampler_identity.get("identity", {}).get("split_sha256") != split_sha):
            raise RuntimeError("El experimento sampler leyó test o usa otro split.")
        sampler_best = max(sampler_metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
        candidates.append({"winner": "siglip_v11_partial_sampler", "source": V11_SAMPLER / "best-validation-candidate.pt",
            "validation": dict(sampler_best["val"], epoch=sampler_best["epoch"]),
            "feature_order": ["siglip"], "kind": "partial_finetune_weighted_sampler"})
    summary_path = V11_CLASSIFIER / "summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if summary.get("split_sha256") != split_sha or summary.get("test_read") is not False or summary.get("published") is not False:
            raise RuntimeError("El clasificador de embeddings usa otro split o no declaró test_read=false.")
        candidate_path = V11_CLASSIFIER / "best-validation-candidate.joblib"
        import joblib
        fitted = joblib.load(candidate_path)
        candidates.append({"winner": "siglip_v11_embedding_classifier", "source": candidate_path,
            "validation": summary["selected"]["metrics"],
            "feature_order": fitted.get("feature_order", ["siglip"]),
            "kind": fitted.get("kind"), "candidate_name": summary["selected"]["name"]})
    for item in candidates:
        if not item["source"].is_file():
            raise FileNotFoundError(item["source"])
        if item["validation"].get("test_read", False):
            raise RuntimeError(f"{item['winner']} declara lectura de test.")
    # Holdout suitability and accuracy are not part of this selection rule.
    eligible = [item for item in candidates
        if float(item["validation"].get("accepted_precision") or 0) >= .95
        and item["validation"].get("unknown_false_accept_rate") is not None
        and float(item["validation"]["unknown_false_accept_rate"]) <= .05]
    if not eligible:
        raise RuntimeError("No hay candidato que cumpla los límites de aceptación fijados en validation.")
    winner = max(eligible, key=lambda item: (float(item["validation"].get("macro_f1", 0)),
        float(item["validation"].get("accuracy", 0)), float(item["validation"].get("coverage", 0))))
    source = Path(winner["source"])
    FROZEN.mkdir(parents=True, exist_ok=False)
    partial_winners = ("siglip_v11_partial", "siglip_v11_partial_lr3e6", "siglip_v11_partial_sampler")
    artifact = FROZEN / ("selected-model" + (".pt" if winner["winner"] in partial_winners else ".joblib"))
    shutil.copy2(source, artifact)
    artifact_sha = sha(artifact)
    source_sha = sha(source)
    if artifact_sha != source_sha:
        raise RuntimeError("Copia de artefacto congelado no coincide con el original.")
    feature_order = winner["feature_order"]
    base_hashes = base_fingerprints(feature_order)
    preprocessing = ("SigLIP AutoProcessor(use_fast=False), EXIF transpose, RGB, processor resize/crop"
        if winner["winner"] in partial_winners else
        "AutoProcessor local del encoder, EXIF transpose, RGB; get_image_features normalizado para clasificadores de embeddings")
    identity_payload = {"winner": winner["winner"], "artifact_sha256": artifact_sha,
        "base_models": {engine: MODEL_SPECS[engine] for engine in feature_order},
        "base_files": base_hashes, "preprocess": preprocessing,
        "feature_order": feature_order, "kind": winner["kind"]}
    bundle_sha = hashlib.sha256(json.dumps(identity_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    record = {"winner": winner["winner"], "candidate_name": winner.get("candidate_name"),
        "artifact": str(artifact), "artifact_sha256": artifact_sha,
        "bundle_sha256": bundle_sha, "base_files_sha256": base_hashes,
        "source_artifact": str(source), "source_artifact_sha256": source_sha,
        "kind": winner["kind"], "feature_order": feature_order,
        "validation": winner["validation"], "candidates_validation_only": [
            {"winner": item["winner"], "candidate_name": item.get("candidate_name"),
             "feature_order": item["feature_order"], "validation": item["validation"]} for item in candidates],
        "selection_rule": "validation only: accepted precision >= 0.95 and unknown FAR <= 0.05; maximize macro F1, then accuracy, then coverage",
        "v10_clean_common_validation": v10_metrics, "v11_partial_best_validation": v11_metrics,
        "dataset": str(REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-independent-clean"),
        "split_sha256": split_sha, "base_models": {engine: MODEL_SPECS[engine] for engine in feature_order},
        "preprocess": preprocessing, "test_read": False, "published": False,
        "frozen_at": datetime.now().astimezone().isoformat()}
    tmp = FROZEN / "selection.json.tmp"
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, FROZEN / "selection.json")
    artifact.chmod(stat.S_IREAD)
    print(json.dumps({"status": "frozen", "winner": winner["winner"], "artifact": str(artifact),
        "artifact_sha256": artifact_sha, "bundle_sha256": bundle_sha,
        "validation": winner["validation"], "test_read": False}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
