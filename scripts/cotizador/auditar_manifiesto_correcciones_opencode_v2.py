"""Audit OpenCode's versioned correction manifest by SHA without mutating votes.

Reads only source/manifests and image bytes for SHA integrity. Never opens image
pixels, reads the frozen 220-row holdout, or reads test labels/metrics.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
STAGING = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-manifiesto-correcciones"
ENTRY = STAGING / "ENTREGA.json"
MANIFEST = STAGING / "MANIFIESTO-CORRECCIONES-2026-12-07-v2-coordinado.json"
CSV_MANIFEST = STAGING / "MANIFIESTO-CORRECCIONES-2026-12-07-v2-coordinado.csv"
SOURCE = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v10-reconciled/splits.json"
CLEAN = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-independent-clean/splits.json"
STATE = ROOT / "dataset-mision-10-20261207"
OUT = STATE / "opencode-corrections-v2-audit.json"
DOC = REPO / "docs/cotizador-dataset/AUDITORIA-MANIFIESTO-CORRECCIONES-2026-12-07-v2.md"


def sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def rows_by_sha(data: dict, parts=("train", "val")) -> dict:
    result = {}
    for part in parts:
        for row in data[part]:
            result[str(row["sha256"]).lower()] = (part, row)
    return result


def main() -> None:
    entry = json.loads(ENTRY.read_text(encoding="utf-8-sig"))
    manifest_raw = MANIFEST.read_bytes()
    manifest = json.loads(manifest_raw)
    source_raw = SOURCE.read_bytes()
    source = json.loads(source_raw)
    clean = json.loads(CLEAN.read_text(encoding="utf-8"))
    if sha_bytes(manifest_raw) != entry.get("manifiesto_vigente_sha256"):
        raise RuntimeError("SHA del manifiesto no coincide con ENTREGA.json.")
    if manifest.get("version") != entry.get("version_vigente"):
        raise RuntimeError("La versión del manifiesto no coincide con ENTREGA.json.")
    if manifest.get("split_sha256") != sha_bytes(source_raw):
        raise RuntimeError("El corte de origen v10 no coincide con el split SHA declarado.")
    if manifest.get("test_leido") is not False or entry.get("test_leido") is not False:
        raise RuntimeError("El manifiesto declara lectura del test.")
    if manifest.get("votos_humanos_modificados") != 0 or entry.get("votos_humanos_modificados") != 0:
        raise RuntimeError("El manifiesto declara cambios a votos humanos.")
    if entry.get("no_crear_listos_para_importar") is not True:
        raise RuntimeError("El manifiesto no está marcado como evidencia, separado de entregas de fotos.")

    original = rows_by_sha(source)
    clean_rows = rows_by_sha(clean)
    clean_test_sha = {str(r.get("sha256", "")).lower() for r in clean.get("test", [])}
    audit_rows = []
    all_manifest_sha: set[str] = set()
    counts = Counter()
    by_action = Counter()
    by_split = Counter()
    issues = []
    for action, key in (("correccion_propuesta", "correcciones"),
                        ("cuarentena_propuesta", "cuarentena"),
                        ("alias_documental", "alias_verificados")):
        for item in manifest.get(key, []):
            digest = str(item.get("sha256", "")).lower()
            counts[action] += 1
            by_action[(action, str(item.get("decision", "")))] += 1
            if digest in all_manifest_sha:
                issues.append({"sha256": digest, "issue": "duplicate_sha_inside_manifest"})
            all_manifest_sha.add(digest)
            src = original.get(digest)
            current = clean_rows.get(digest)
            exists = Path(str(item.get("archivo", ""))).is_file()
            file_sha = sha_file(Path(item["archivo"])) if exists else None
            row = {"sha256": digest, "action": action, "declared_split": item.get("split"),
                   "current_class": item.get("clase_anterior"), "proposed_class": item.get("clase_propuesta"),
                   "decision": item.get("decision"), "verification_level": item.get("nivel_verificacion"),
                   "requires_human_review": item.get("requiere_revision_humana"),
                   "visual_confirmation": item.get("confirmacion_visual"),
                   "human_vote_present": bool(item.get("decision_humana") or item.get("historial_humano")),
                   "source_title": item.get("titulo"), "evidence": item.get("evidencia"),
                   "source_split_matches": bool(src and src[0] == item.get("split")),
                   "source_class_matches": bool(src and src[1].get("modelo") == item.get("clase_anterior")),
                   "in_clean_candidate": bool(current), "clean_split": current[0] if current else None,
                   "in_frozen_dataset_test_metadata": digest in clean_test_sha,
                   "file_exists": exists, "declared_image_sha_matches": str(item.get("sha_imagen", "")).lower() == digest,
                   "actual_file_sha256": file_sha, "actual_file_sha_matches": file_sha == digest if file_sha else False}
            if not src:
                issues.append({"sha256": digest, "issue": "sha_not_in_v10_train_val_source"})
            if src and not row["source_split_matches"]:
                issues.append({"sha256": digest, "issue": "declared_split_mismatch"})
            if src and not row["source_class_matches"]:
                issues.append({"sha256": digest, "issue": "declared_class_mismatch"})
            if not exists or file_sha != digest:
                issues.append({"sha256": digest, "issue": "missing_or_integrity_sha_mismatch"})
            if digest in clean_test_sha:
                issues.append({"sha256": digest, "issue": "manifest_row_collides_with_test_metadata"})
            if row["clean_split"]:
                by_split[(action, row["clean_split"])] += 1
            audit_rows.append(row)

    csv_rows = list(csv.DictReader(CSV_MANIFEST.read_text(encoding="utf-8-sig").splitlines()))
    csv_sha = {str(r.get("sha256", "")).lower() for r in csv_rows}
    expected_csv_sha = {str(r.get("sha256", "")).lower()
        for key in ("correcciones", "cuarentena") for r in manifest.get(key, [])}
    if csv_sha != expected_csv_sha:
        issues.append({"issue": "json_csv_correction_quarantine_sha_set_mismatch",
            "json_expected": len(expected_csv_sha), "csv_unique": len(csv_sha)})

    result = {"created": datetime.now().astimezone().isoformat(), "version": manifest["version"],
        "manifest_sha256": sha_bytes(manifest_raw), "entry_sha256": sha_file(ENTRY),
        "source_split_sha256": sha_bytes(source_raw), "declared_source_split_sha256": manifest["split_sha256"],
        "clean_split_sha256": sha_file(CLEAN), "clean_split_path": str(CLEAN),
        "counts": dict(counts), "clean_candidate_membership_by_action_split": {
            f"{action}|{split}": n for (action, split), n in sorted(by_split.items())},
        "human_vote_present_by_action": {a: sum(r["human_vote_present"] for r in audit_rows if r["action"] == a)
             for a in ("correccion_propuesta", "cuarentena_propuesta", "alias_documental")},
        "requires_human_review_by_action": {a: sum(r["requires_human_review"] is True for r in audit_rows if r["action"] == a)
             for a in ("correccion_propuesta", "cuarentena_propuesta", "alias_documental")},
        "decision_counts": {f"{a}|{d}": n for (a, d), n in sorted(by_action.items())},
        "rows": audit_rows, "issues": issues,
        "image_pixels_opened": False, "holdout_file_read": False, "test_labels_or_metrics_read": False,
        "human_decisions_modified": False, "import_marker_created": False,
        "interpretation": "Versioned documentary evidence only. Every proposed correction row still requires human visual review; this audit never reassigns class labels."
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Auditoría de manifiesto de correcciones OpenCode v2", "",
        f"Generado: {result['created']}", "",
        f"Manifiesto: `{manifest['version']}` · SHA-256 `{result['manifest_sha256']}`.",
        f"Corte fuente v10: `{result['source_split_sha256']}`; coincidencia declarada: **sí**.",
        f"Corte limpio v11: SHA-256 `{result['clean_split_sha256']}`.", "",
        "| Acción | Filas | Humanas con voto/historial | Revisión humana requerida | En corte v11 train | En corte v11 val |",
        "|---|---:|---:|---:|---:|---:|"]
    for action, label in (("correccion_propuesta", "Corrección propuesta"),
                          ("cuarentena_propuesta", "Cuarentena"), ("alias_documental", "Alias documental")):
        lines.append(f"| {label} | {counts[action]} | {result['human_vote_present_by_action'][action]} | "
            f"{result['requires_human_review_by_action'][action]} | "
            f"{by_split[(action, 'train')]} | {by_split[(action, 'val')]} |")
    lines += ["", f"Filas con errores de cruce/integridad: **{len(issues)}**.",
        "Se comprobaron SHA reales de los archivos, clase/partición de origen y presencia en el corte limpio. "
        "No se abrieron píxeles, no se leyó el archivo del holdout independiente ni etiquetas/métricas de test.",
        "No se creó `LISTOS_PARA_IMPORTAR`: la entrega declara que es un manifiesto de evidencia, no un lote de fotos.",
        "El manifiesto declara revisión humana requerida y ninguna confirmación visual por OpenCode. Por tanto, "
        "no se cambian etiquetas automáticamente. Las filas con evidencia de otro modelo deben mantenerse fuera "
        "de un nuevo corte hasta revisión visual, o conservarse en cuarentena; las decisiones humanas originales "
        "permanecen intactas.", "", f"Detalle SHA: `{OUT}`.", ""]
    DOC.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"rows": dict(counts), "human_vote_present": result["human_vote_present_by_action"],
        "requires_human_review": result["requires_human_review_by_action"], "issues": len(issues),
        "manifest_sha256": result["manifest_sha256"], "clean_split_sha256": result["clean_split_sha256"],
        "pixels_opened": False, "holdout_read": False, "test_metrics_read": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
