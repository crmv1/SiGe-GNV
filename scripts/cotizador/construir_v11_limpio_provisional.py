"""Create a train-only clean v11 cut without changing any source vote/manifest.

OpenCode has issued warning rows, but its correction manifest is not ready yet.
This provisional cut excludes those train/validation SHA until their status is
resolved and adds only Kilo's independently reaudited train-only SHA set.
"""
import hashlib
import csv
import json
import msvcrt
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
BASE = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v10-reconciled"
KILO_CUT = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-kilo-train-groups"
OUT = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-independent-clean"
OPENCODE_AUDIT = ROOT / "dataset-mision-10-20261207/auditoria-hallazgos-opencode-v10-train-val.json"
KILO_AUDIT = ROOT / "dataset-mision-10-20261207/kilo-entrega-v2-audit-1602.json"
KILO_JOIN = KILO_CUT / "audit-kilo-v10.json"
HOLDOUT = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-muestra-independiente/muestra.csv"


def sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def hamming(a, b):
    try:
        return (int(str(a), 16) ^ int(str(b), 16)).bit_count()
    except (TypeError, ValueError):
        return 999


def check_partitions(data):
    parts = ("train", "val", "test")
    for field in ("sha256", "grupo", "grupo_fisico", "path"):
        sets = [{str(r.get(field) or "").casefold() for r in data[p] if r.get(field)} for p in parts]
        if any(sets[i] & sets[j] for i in range(3) for j in range(i)):
            raise RuntimeError(f"Fuga de {field} train/val/test")
    for p1, p2 in (("train", "val"), ("train", "test"), ("val", "test")):
        for a in data[p1]:
            for b in data[p2]:
                if hamming(a.get("phash"), b.get("phash")) <= 4:
                    raise RuntimeError(f"Fuga pHash<=4 entre {p1}/{p2}: {a['sha256']} {b['sha256']}")
    for part in ("val", "test"):
        if any(r.get("estado_etiqueta") in ("provisional_ia", "alta_confianza_ia")
               or r.get("origen_revision") == "ia_solo_train" for r in data[part]):
            raise RuntimeError(f"{part} contiene etiqueta IA-only")


def main():
    if OUT.exists():
        raise FileExistsError(f"No se sobrescribe un corte previo: {OUT}")
    lock_path = ROOT / "ciclo.lock"
    with lock_path.open("a+b") as lock:
        if lock.seek(0, os.SEEK_END) == 0:
            lock.write(b"0"); lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("ciclo.lock ocupado; no se crea corte concurrentemente.") from exc
        try:
            base_raw = (BASE / "splits.json").read_bytes()
            kilo_raw = (KILO_CUT / "splits.json").read_bytes()
            base, data = json.loads(base_raw), json.loads(kilo_raw)
            opencode = json.loads(OPENCODE_AUDIT.read_bytes())
            kilo = json.loads(KILO_JOIN.read_bytes())
            latest_kilo = json.loads(KILO_AUDIT.read_bytes())
            if sha_bytes(base_raw) != opencode.get("base_v10_split_sha256"):
                raise RuntimeError("La auditoría OpenCode y v10 ya no coinciden por SHA.")
            if latest_kilo.get("delivery_sha256") != kilo.get("delivery_sha256"):
                raise RuntimeError("La entrega Kilo cambió después de la auditoría de train.")
            if opencode.get("corrections_manifest_ready") is not False:
                raise RuntimeError("Hay manifiesto de correcciones listo; esta ruta provisional no aplica.")
            old = {part: {str(r["sha256"]).lower() for r in base[part]} for part in ("train", "val", "test")}
            # Use only holdout SHA/pHash metadata to prevent a known exact-image or
            # near-duplicate leak from the newly added Kilo rows. Never inspect labels,
            # predictions, or image pixels for this exclusion.
            holdout_rows = list(csv.DictReader(HOLDOUT.open(encoding="utf-8-sig", newline="")))
            holdout_sha = {str(r.get("sha256", "")).lower() for r in holdout_rows}
            holdout_phash = [r.get("phash") for r in holdout_rows if r.get("phash")]
            if any(str(r.get("sha256", "")).lower() in holdout_sha or
                   min((hamming(r.get("phash"), ph) for ph in holdout_phash), default=999) <= 4
                   for part in ("train", "val", "test") for r in base[part]):
                raise RuntimeError("El holdout ya colisiona con el corte v10; no se permite seleccionar/entrenar con esta base.")
            warn = {str(r["sha256"]).lower(): r for r in opencode["items"]}
            if not warn:
                raise RuntimeError("La auditoría no contiene SHA de advertencia.")
            remove_train = {sha for sha, r in warn.items()
                            if r.get("split") == "train" and "train_dudosas" in r.get("warning_categories", [])}
            remove_val = {sha for sha, r in warn.items()
                          if r.get("split") == "val" and "val_dudosas" in r.get("warning_categories", [])}
            # Only OpenCode's explicit 15-train/22-validation warning lists are
            # excluded automatically. Extra title tokens (e.g. Verna/Sentra
            # aliases) remain in the manifest until their evidence is reviewed.
            if remove_train & old["test"] or remove_val & old["test"]:
                raise RuntimeError("Una advertencia train/val colisiona con el SHA de test.")
            added = set(kilo.get("added_train_sha", []))
            v10_train = {str(r["sha256"]).lower() for r in base["train"]}
            kilo_train = {str(r["sha256"]).lower() for r in data["train"]}
            if kilo_train - v10_train != added or v10_train - kilo_train:
                raise RuntimeError("El corte Kilo agregado no coincide con su SHA auditado.")
            holdout_collision = {str(r["sha256"]).lower() for r in data["train"]
                if str(r["sha256"]).lower() in added and
                (str(r["sha256"]).lower() in holdout_sha or
                 min((hamming(r.get("phash"), ph) for ph in holdout_phash), default=999) <= 4)}
            data["train"] = [r for r in data["train"] if str(r["sha256"]).lower() not in (remove_train | holdout_collision)]
            data["val"] = [r for r in data["val"] if str(r["sha256"]).lower() not in remove_val]
            if not remove_train.issubset(old["train"]) or not remove_val.issubset(old["val"]):
                raise RuntimeError("Los SHA dudosos no corresponden a las particiones registradas.")
            data["cleaning"] = {"kind": "provisional_exclusion_until_verified_corrections",
                "opencode_audit": str(OPENCODE_AUDIT), "opencode_warning_sha": sha_bytes(OPENCODE_AUDIT.read_bytes()),
                "excluded_train_sha": sorted(remove_train), "excluded_val_sha": sorted(remove_val),
                "human_decisions_modified": False, "correction_manifest_ready": False,
                "test_read": False, "test_manifest_unchanged": True,
                "independent_holdout_sha_exclusion": sorted(holdout_collision),
                "independent_holdout_metadata_only": True, "independent_holdout_labels_used": False,
                "independent_holdout_images_opened": False}
            data["kilo_evidence"] = {"delivery_sha256": kilo["delivery_sha256"],
                "audit_sha256": sha_bytes(KILO_AUDIT.read_bytes()),
                "train_split_source_sha256": sha_bytes(kilo_raw), "added_train_sha256": sorted(added - holdout_collision),
                "excluded_for_independent_holdout": sorted(holdout_collision),
                "train_only": True, "val_test_unchanged_from_v10": True}
            check_partitions(data)
            OUT.mkdir(parents=True, exist_ok=False)
            split_path = OUT / "splits.json"
            split_raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            split_path.write_bytes(split_raw)
            report = {"created": datetime.now().astimezone().isoformat(), "state": "provisional_clean_pending_verified_correction_manifest",
                "base_v10_sha256": sha_bytes(base_raw), "kilo_train_source_sha256": sha_bytes(kilo_raw),
                "opencode_audit_sha256": sha_bytes(OPENCODE_AUDIT.read_bytes()), "kilo_delivery_sha256": kilo["delivery_sha256"],
                "excluded_train_suspect_rows": len(remove_train), "excluded_val_suspect_rows": len(remove_val),
                "added_kilo_train_rows": len(added - holdout_collision), "added_kilo_holdout_collision_excluded": len(holdout_collision),
                "holdout_sha_or_phash_le4_collisions": len(holdout_collision),
                "holdout_images_opened": False, "holdout_labels_used": False,
                "added_kilo_by_class": dict(Counter(r["modelo"] for r in data["train"] if str(r.get("sha256", "")).lower() in added - holdout_collision)),
                "train_rows": len(data["train"]), "val_rows": len(data["val"]), "test_rows_metadata_only": len(data["test"]),
                "removed_train_by_class": dict(Counter(warn[s]["modelo_actual"] for s in remove_train)),
                "removed_val_by_class": dict(Counter(warn[s]["modelo_actual"] for s in remove_val)),
                "val_test_sha_unchanged": all(data[p] == base[p] for p in ("test",)) and
                    all(r["sha256"] in old["val"] for r in data["val"]),
                "test_rows_read": False, "test_metrics_read": False, "human_decisions_modified": False,
                "partition_audit": "passed", "split_sha256": sha_bytes(split_raw),
                "title_only_warnings_not_auto_excluded": sum("title_cross_label" in r.get("warning_categories", [])
                    and not ({"train_dudosas", "val_dudosas"} & set(r.get("warning_categories", []))) for r in warn.values()),
                "note": "The explicit 15 train and 22 validation warning SHA are excluded pending verified corrections. Title-token-only findings remain unchanged until reviewed. No identity is silently changed."}
            (OUT / "audit-cleaning.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({k: report[k] for k in ("state", "excluded_train_suspect_rows", "excluded_val_suspect_rows",
                "added_kilo_train_rows", "added_kilo_by_class", "train_rows", "val_rows", "test_rows_read", "split_sha256")}, ensure_ascii=False))
        finally:
            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


if __name__ == "__main__":
    main()
