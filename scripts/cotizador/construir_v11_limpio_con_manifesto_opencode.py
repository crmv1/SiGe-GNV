"""Create a versioned clean train/validation cut from v11 plus OpenCode v2.

Unreviewed documentary correction/quarantine rows are held out of this model
candidate. Existing human-approved labels remain byte-for-byte and are never
relabelled. Test rows and holdout files are not used for training/selection.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
BASE = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-independent-clean"
OUT = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-opencode-v2-clean"
AUDIT = ROOT / "dataset-mision-10-20261207/opencode-corrections-v2-audit.json"
MANIFEST = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-manifiesto-correcciones/MANIFIESTO-CORRECCIONES-2026-12-07-v2-coordinado.json"


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def hamming(a, b):
    try:
        return (int(str(a), 16) ^ int(str(b), 16)).bit_count()
    except (TypeError, ValueError):
        return 999


def audit_partitions(data: dict) -> None:
    parts = ("train", "val", "test")
    for field in ("sha256", "grupo", "grupo_fisico", "path"):
        sets = []
        for part in parts:
            values = {str(r.get(field) or "").strip().casefold() for r in data[part] if r.get(field)}
            sets.append(values)
        for i in range(3):
            for j in range(i):
                if sets[i] & sets[j]:
                    raise RuntimeError(f"Fuga de {field} entre {parts[i]} y {parts[j]}.")
    phashes = [{str(r.get("phash") or "").lower() for r in data[p] if r.get("phash")} for p in parts]
    for i in range(3):
        for j in range(i):
            for value in phashes[i]:
                if any(hamming(value, other) <= 4 for other in phashes[j]):
                    raise RuntimeError(f"pHash<=4 entre {parts[i]} y {parts[j]}.")


def main() -> None:
    if OUT.exists():
        raise FileExistsError(f"No se sobrescribe un corte existente: {OUT}")
    base_raw = (BASE / "splits.json").read_bytes()
    data = json.loads(base_raw)
    audit_raw = AUDIT.read_bytes()
    audit = json.loads(audit_raw)
    manifest_raw = MANIFEST.read_bytes()
    manifest = json.loads(manifest_raw)
    if audit.get("issues") or audit.get("manifest_sha256") != sha(manifest_raw):
        raise RuntimeError("La auditoría SHA del manifiesto no está limpia/coincidente.")
    if audit.get("image_pixels_opened") is not False or audit.get("holdout_file_read") is not False:
        raise RuntimeError("La auditoría empleó imágenes o el holdout independiente.")
    if manifest.get("confirmacion_visual", "").find("no realizada") < 0:
        raise RuntimeError("El manifiesto cambió la declaración de confirmación visual.")
    if manifest.get("votos_humanos_modificados") != 0:
        raise RuntimeError("El manifiesto declara cambios a decisiones humanas.")

    base_split_sha = sha(base_raw)
    clean_sha = sha((BASE / "splits.json").read_bytes())
    rows_by_sha = {str(r["sha256"]).lower(): (part, r)
        for part in ("train", "val") for r in data[part]}
    unreviewed = {}
    human_conflicts = []
    for row in audit["rows"]:
        digest = row["sha256"]
        if row["action"] not in ("correccion_propuesta", "cuarentena_propuesta"):
            continue
        if digest not in rows_by_sha:
            continue
        if row["human_vote_present"]:
            # Preserve the approved identity exactly. Keep it in this candidate
            # and surface the documentary disagreement for later human review.
            human_conflicts.append(digest)
        else:
            unreviewed[digest] = row
    before = {part: len(data[part]) for part in ("train", "val", "test")}
    data["train"] = [r for r in data["train"] if str(r["sha256"]).lower() not in unreviewed]
    data["val"] = [r for r in data["val"] if str(r["sha256"]).lower() not in unreviewed]
    audit_partitions(data)
    data["cleaning"] = {"kind": "v11_opencode_v2_unreviewed_quarantine",
        "base_split_sha256": base_split_sha, "corrections_manifest_sha256": sha(manifest_raw),
        "corrections_audit_sha256": sha(audit_raw),
        "excluded_unreviewed_sha": sorted(unreviewed),
        "excluded_by_action": dict(Counter(row["action"] for row in unreviewed.values())),
        "excluded_by_action_split": dict(Counter(f"{row['action']}|{row['declared_split']}" for row in unreviewed.values())),
        "human_approved_conflict_sha_kept": sorted(human_conflicts),
        "human_decisions_modified": False, "test_rows_read": False,
        "test_metrics_read": False, "test_labels_used": False,
        "holdout_file_read": False, "manifest_visual_confirmation": False,
        "unreviewed_correction_quarantine_policy": "exclude rows lacking human approval; never reassign labels",
        "val_test_unchanged_from_base": data["test"] == json.loads(base_raw)["test"],
        "test_rows_metadata_only": len(data["test"])}
    OUT.mkdir(parents=True)
    split_bytes = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    (OUT / "splits.json").write_bytes(split_bytes)
    cleaning = {"state": "clean_candidate_with_unreviewed_manifest_rows_quarantined",
        "created": datetime.now().astimezone().isoformat(), "base_v11_split_sha256": base_split_sha,
        "manifest_sha256": sha(manifest_raw), "audit_sha256": sha(audit_raw),
        "split_sha256": sha(split_bytes), "excluded_rows": len(unreviewed),
        "excluded_by_action": dict(Counter(row["action"] for row in unreviewed.values())),
        "human_approved_conflict_rows_kept": len(human_conflicts),
        "train_before": before["train"], "train_after": len(data["train"]),
        "val_before": before["val"], "val_after": len(data["val"]),
        "test_rows_before": before["test"], "test_rows_after": len(data["test"]),
        "test_rows_read": False, "test_metrics_read": False, "human_decisions_modified": False,
        "partition_sha_group_path_phash_audit": "passed"}
    (OUT / "audit-cleaning.json").write_text(json.dumps(cleaning, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "quarantine-unreviewed-manifest-rows.json").write_text(
        json.dumps(list(unreviewed.values()), ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "human-conflicts-kept.json").write_text(
        json.dumps([r for r in audit["rows"] if r["sha256"] in human_conflicts], ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(cleaning, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
