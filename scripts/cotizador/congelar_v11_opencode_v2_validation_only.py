"""Freeze the winner on the exact OpenCode-v2-clean validation partition only."""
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
RUN = STATE / "siglip-partial-v11-opencode-v2-20261207"
RUN_LAST2 = STATE / "siglip-partial-v11-opencode-v2-last2-20261207"
DATASET = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-opencode-v2-clean"
EMBEDDING_DIR = STATE / "siglip-classifiers-v11-opencode-v2-clean"
V10 = STATE / "siglip-classifiers-v10-fixed-c3/siglip-v10-class-gate-p980-far020.joblib"
FROZEN = STATE / "siglip-seleccion-validacion-congelado-20261207"
MODEL_ID = "google/siglip-base-patch16-224"
REVISION = "7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed"
MODEL_SPECS = {
    "siglip": (MODEL_ID, REVISION),
    "clip": ("laion/CLIP-ViT-B-32-laion2B-s34B-b79K", "1a25a446712ba5ee05982a381eed697ef9b435cf"),
}


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def base_fingerprint(feature_order: list[str]) -> dict:
    result = {}
    for engine in feature_order:
        model, revision = MODEL_SPECS[engine]
        cache = Path.home() / ".cache/huggingface/hub" / ("models--" + model.replace("/", "--")) / "snapshots" / revision
        if not cache.is_dir():
            raise FileNotFoundError(cache)
        files = {p.relative_to(cache).as_posix(): sha(p) for p in sorted(cache.rglob("*")) if p.is_file()}
        if not files:
            raise RuntimeError(f"No hay pesos base locales para {engine}.")
        result[engine] = files
    return result


def main() -> None:
    if FROZEN.exists():
        raise FileExistsError(f"No se sobrescribe selección congelada: {FROZEN}")
    split_path = DATASET / "splits.json"
    audit = json.loads((DATASET / "audit-cleaning.json").read_text(encoding="utf-8"))
    split_sha = sha(split_path)
    if audit.get("split_sha256") != split_sha or audit.get("test_rows_read") is not False:
        raise RuntimeError("El corte limpio cambió o el registro indica lectura de test.")
    identity = json.loads((RUN / "identity.json").read_text(encoding="utf-8"))
    metrics = json.loads((RUN / "metrics.json").read_text(encoding="utf-8"))
    if identity.get("test_read") is not False or metrics.get("test_read") is not False:
        raise RuntimeError("El entrenamiento declara lectura de test.")
    if identity.get("identity", {}).get("split_sha256") != split_sha:
        raise RuntimeError("El modelo no fue entrenado en el corte OpenCode v2.")
    if metrics.get("split_sha256") != split_sha or not metrics.get("history"):
        raise RuntimeError("Métricas sin el split esperado.")
    if not (metrics.get("v10_embedding_audit", {}).get("test_read") is False
            or metrics.get("baseline_v10_clean_validation")):
        raise RuntimeError("Falta comparación de v10 sobre esta misma validación.")

    v10_metrics = metrics["baseline_v10_clean_validation"]
    import joblib
    v10_bundle = joblib.load(V10)
    candidates = [{"winner": "siglip_v10_rbf_svc", "source": V10, "validation": v10_metrics,
         "kind": "sklearn_pipeline", "feature_order": ["siglip"],
         "acceptance_gates_by_class": v10_bundle.get("thresholds_by_class", {})}]
    candidate_metrics = None
    if metrics.get("history") and (RUN / "best-validation-candidate.pt").is_file():
        best = max(metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
        candidate_metrics = dict(best["val"], epoch=best["epoch"])
        calibration_path = RUN / "calibration-validation-only.json"
        if calibration_path.is_file():
            calibration = json.loads(calibration_path.read_text(encoding="utf-8"))
            if (calibration.get("split_sha256") != split_sha or calibration.get("checkpoint_sha256") != sha(RUN / "best-validation-candidate.pt")
                    or calibration.get("test_read") is not False):
                raise RuntimeError("La calibración no corresponde a este checkpoint/split o declara test.")
            gate = calibration.get("acceptance_gate_global")
            if gate:
                val = dict(calibration["raw_top1_metrics"], epoch=calibration.get("checkpoint_epoch"),
                    coverage=gate["coverage"], accepted_count=gate["accepted_count"],
                    accepted_precision=gate["accepted_precision"],
                    unknown_false_accept_rate=gate["unknown_false_accept_rate"],
                    acceptance_gate_source="validation-only global candidate gate")
                candidates.append({"winner": "siglip_v11_opencode_v2_partial", "source": RUN / "best-validation-candidate.pt",
                    "validation": val, "kind": "partial_finetune_cleaned_v11", "feature_order": ["siglip"],
                    "acceptance_gate_global": {"threshold": gate["threshold"], "margin": gate["margin"]}})
    last2_metrics_path = RUN_LAST2 / "metrics.json"
    if last2_metrics_path.is_file():
        last2_metrics = json.loads(last2_metrics_path.read_text(encoding="utf-8"))
        last2_identity = json.loads((RUN_LAST2 / "identity.json").read_text(encoding="utf-8"))
        if (last2_metrics.get("test_read") is not False or last2_identity.get("test_read") is not False
                or last2_identity.get("identity", {}).get("split_sha256") != split_sha
                or last2_metrics.get("split_sha256") != split_sha):
            raise RuntimeError("Fine-tuning de dos capas no usa el split validado o declara lectura de test.")
        if last2_metrics.get("history") and (RUN_LAST2 / "best-validation-candidate.pt").is_file():
            last2_best = max(last2_metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
            calibration_path = RUN_LAST2 / "calibration-validation-only.json"
            if calibration_path.is_file():
                calibration = json.loads(calibration_path.read_text(encoding="utf-8"))
                if (calibration.get("split_sha256") != split_sha or calibration.get("checkpoint_sha256") != sha(RUN_LAST2 / "best-validation-candidate.pt")
                        or calibration.get("test_read") is not False):
                    raise RuntimeError("Calibración last2 sin match de SHA/split o con lectura de test.")
                gate = calibration.get("acceptance_gate_global")
                if gate:
                    val = dict(calibration["raw_top1_metrics"], epoch=calibration.get("checkpoint_epoch"),
                        coverage=gate["coverage"], accepted_count=gate["accepted_count"],
                        accepted_precision=gate["accepted_precision"],
                        unknown_false_accept_rate=gate["unknown_false_accept_rate"],
                        acceptance_gate_source="validation-only global candidate gate")
                    candidates.append({"winner": "siglip_v11_opencode_v2_last2", "source": RUN_LAST2 / "best-validation-candidate.pt",
                        "validation": val, "kind": "partial_finetune_two_visual_layers_cleaned_v11", "feature_order": ["siglip"],
                        "acceptance_gate_global": {"threshold": gate["threshold"], "margin": gate["margin"]}})
    embedding_summary_path = EMBEDDING_DIR / "summary.json"
    if embedding_summary_path.is_file():
        embedding_summary = json.loads(embedding_summary_path.read_text(encoding="utf-8"))
        candidate_path = EMBEDDING_DIR / "best-validation-candidate.joblib"
        import joblib
        embedding_bundle = joblib.load(candidate_path)
        if (embedding_summary.get("split_sha256") != split_sha or embedding_summary.get("test_read") is not False
                or embedding_summary.get("published") is not False
                or embedding_bundle.get("labels") != json.loads(split_path.read_text(encoding="utf-8"))["labels"]):
            raise RuntimeError("El clasificador de embeddings no corresponde a v11 OpenCode v2 o declara acceso a test.")
        candidates.append({"winner": "siglip_v11_opencode_v2_embedding_classifier", "source": candidate_path,
            "validation": embedding_summary["selected"]["metrics"], "kind": embedding_bundle.get("kind"),
            "feature_order": embedding_bundle.get("feature_order", ["siglip"]),
            "candidate_name": embedding_summary["selected"]["name"],
            "acceptance_gate_global": {"threshold": embedding_summary["selected"]["metrics"].get("threshold"),
                                       "margin": embedding_summary["selected"]["metrics"].get("margin")}})
    eligible = [c for c in candidates if c["source"].is_file()
        and float(c["validation"].get("accepted_precision") or 0) >= .95
        and c["validation"].get("unknown_false_accept_rate") is not None
        and float(c["validation"]["unknown_false_accept_rate"]) <= .05]
    if not eligible:
        raise RuntimeError("Ningún candidato cumple precision aceptada>=95% y FAR desconocido<=5% en validation.")
    winner = max(eligible, key=lambda c: (float(c["validation"].get("macro_f1", 0)),
        float(c["validation"].get("accuracy", 0)), float(c["validation"].get("coverage", 0))))
    FROZEN.mkdir(parents=True, exist_ok=False)
    partial_winners = ("siglip_v11_opencode_v2_partial", "siglip_v11_opencode_v2_last2")
    ext = ".pt" if winner["winner"] in partial_winners else ".joblib"
    artifact = FROZEN / ("selected-model" + ext)
    shutil.copy2(winner["source"], artifact)
    artifact_sha = sha(artifact)
    if artifact_sha != sha(winner["source"]):
        raise RuntimeError("SHA de copia congelada no coincide con candidato.")
    feature_order = winner["feature_order"]
    base_files = base_fingerprint(feature_order)
    base_models = {engine: {"model": MODEL_SPECS[engine][0], "revision": MODEL_SPECS[engine][1]}
                   for engine in feature_order}
    preprocess = ("SigLIP AutoProcessor(use_fast=False), EXIF transpose, RGB, processor resize/crop"
        if winner["winner"] in partial_winners else
        "Local AutoProcessor per encoder, EXIF transpose, RGB; normalized get_image_features in declared feature order")
    bundle_payload = {"winner": winner["winner"], "artifact_sha256": artifact_sha,
        "base_models": base_models, "base_files": base_files, "preprocess": preprocess,
        "feature_order": feature_order, "kind": winner["kind"]}
    bundle_sha = hashlib.sha256(json.dumps(bundle_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    record = {"winner": winner["winner"], "artifact": str(artifact), "artifact_sha256": artifact_sha,
        "source_artifact": str(winner["source"]), "source_artifact_sha256": sha(winner["source"]),
        "bundle_sha256": bundle_sha,
        "base_files_sha256": base_files, "base_models": base_models,
        "feature_order": feature_order, "kind": winner["kind"],
        "acceptance_gates_by_class": winner.get("acceptance_gates_by_class", {}),
        "acceptance_gate_global": winner.get("acceptance_gate_global"),
        "preprocess": preprocess,
        "validation": winner["validation"], "v10_clean_common_validation": v10_metrics,
        "v11_partial_best_validation": candidate_metrics,
        "candidates_validation_only": [{"winner": c["winner"], "validation": c["validation"],
            "acceptance_gate_global": c.get("acceptance_gate_global"),
            "acceptance_gates_by_class": c.get("acceptance_gates_by_class")} for c in candidates],
        "selection_rule": "same clean validation only; require accepted precision >= .95 and unknown FAR <= .05; maximize macro F1, accuracy, coverage",
        "dataset": str(DATASET), "split_sha256": split_sha,
        "cleaning_manifest_sha256": audit.get("manifest_sha256"), "test_read": False, "published": False,
        "frozen_at": datetime.now().astimezone().isoformat()}
    tmp = FROZEN / "selection.json.tmp"
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, FROZEN / "selection.json")
    artifact.chmod(stat.S_IREAD)
    print(json.dumps({"status": "frozen", "winner": record["winner"], "artifact": str(artifact),
        "artifact_sha256": artifact_sha, "bundle_sha256": record["bundle_sha256"],
        "split_sha256": split_sha, "validation": winner["validation"], "test_read": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
