"""Reaudit Kilo's certified rows against frozen v10 and write a train-only cut.

The script is read-only for decisions.sqlite, the Kilo delivery, and v10. It
creates an isolated dataset directory with v10 val/test byte-for-byte intact.
"""
from __future__ import annotations

import csv
import hashlib
import json
import msvcrt
import os
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from PIL import Image, ImageOps, UnidentifiedImageError

from openverse_flickr import license_matches


ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
BASE = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v10-reconciled"
AUDIT = ROOT / "dataset-mision-10-20261207/kilo-entrega-v2-audit-1602.json"
DELIVERY = ROOT / "entrega-kilo-codex-20261207.json"
OUT = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v11-kilo-train-groups"
AUTHORIZED = "identidad_validada_procedencia_autorizada"


def sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def physical_group_tokens(row: dict) -> set[str]:
    # Shared source/photographer is provenance, not evidence that two photos
    # show the same physical vehicle. Only explicit physical/group IDs gate
    # cross-split separation; pHash handles near-identical views below.
    tokens = set()
    for key in ("grupo", "grupo_fisico"):
        if row.get(key):
            tokens.add(key + ":" + str(row[key]).casefold())
    return tokens


def run_audit() -> int:
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    delivery_sha = sha_file(DELIVERY)
    if delivery_sha != audit.get("delivery_sha256"):
        raise RuntimeError("La entrega actual de Kilo no coincide con la auditoría 09:40.")
    base_bytes = (BASE / "splits.json").read_bytes()
    base = json.loads(base_bytes)
    labels = base["labels"]
    if audit.get("val_test_modified") is not False or audit.get("human_decisions_changed") != 0:
        raise RuntimeError("La auditoría Kilo no garantiza decisiones intactas y holdout sin cambios.")

    by_sha = {}
    with (ROOT / "consolidado.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            digest = str(row.get("sha256", "")).lower()
            if len(digest) == 64:
                by_sha.setdefault(digest, row)

    base_sha = {str(row["sha256"]).lower() for part in ("train", "val", "test") for row in base[part]}
    base_phash: dict[str, list[tuple[int, str]]] = defaultdict(list)
    holdout_tokens: set[str] = set()
    for part in ("train", "val", "test"):
        for row in base[part]:
            try:
                base_phash[part].append((int(str(row.get("phash", "")), 16), str(row["sha256"]).lower()))
            except (ValueError, KeyError):
                pass
            if part in ("val", "test"):
                merged = dict(by_sha.get(str(row["sha256"]).lower(), {}))
                merged.update(row)
                holdout_tokens |= physical_group_tokens(merged)

    human: dict[str, list[tuple[str, str]]] = defaultdict(list)
    decisions = ROOT / "decisiones.sqlite"
    with sqlite3.connect(f"file:{decisions.as_posix()}?mode=ro", uri=True, timeout=30) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, model_col, sha_col, decision_col in (
            ("identidad_revision", "modelo", "sha", "decision"),
            ("identidad_revision_historial", "modelo", "sha", "decision"),
            ("identidad_calibracion", "modelo", "sha", "decision"),
        ):
            if table in tables:
                cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                if {model_col, sha_col, decision_col} <= cols:
                    for model, digest, decision in db.execute(
                        f"SELECT {model_col},{sha_col},{decision_col} FROM {table}"
                    ):
                        human[str(digest).lower()].append((str(model), str(decision).casefold()))

    candidates = []
    rejected = []
    seen_delivery = set()
    for entry in audit.get("entries", []):
        if not entry.get("train_eligible"):
            continue
        row = by_sha.get(str(entry.get("sha256", "")).lower())
        digest = str(entry.get("sha256", "")).lower()
        reasons = []
        if digest in seen_delivery:
            reasons.append("sha_repetido_en_entrega")
        seen_delivery.add(digest)
        if not row:
            reasons.append("sha_fuera_del_consolidado")
            row = {}
        if entry.get("certificada") is not True or entry.get("estado_kilo") != AUTHORIZED:
            reasons.append("sin_certificacion_kilo_explicita")
        if entry.get("sha_verificado") is not True:
            reasons.append("auditoria_sha_no_verificada")
        if digest in base_sha:
            reasons.append("sha_ya_en_v10")
        if row and (row.get("modelo") != entry.get("modelo") or row.get("archivo") != entry.get("archivo")):
            reasons.append("metadatos_no_coinciden_con_consolidado")
        path = Path(str(entry.get("archivo", "")))
        if not path.is_file():
            reasons.append("archivo_ausente")
        else:
            try:
                if sha_file(path) != digest:
                    reasons.append("sha_archivo_distinto")
                with Image.open(path) as image:
                    image = ImageOps.exif_transpose(image)
                    if min(image.size) < 224:
                        reasons.append("resolucion_menor_224")
                    image.verify()
            except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
                reasons.append("imagen_invalida")
        merged = dict(row)
        merged.update(entry)
        if not entry.get("fuente", "").startswith("https://") or not str(entry.get("autor", "")).strip():
            reasons.append("fuente_o_autor_ausente")
        if not license_matches(str(entry.get("licencia", "")), str(entry.get("licencia_url", ""))):
            reasons.append("licencia_no_verificable")
        try:
            phash = int(str(entry.get("phash", "")), 16)
        except ValueError:
            phash = None
            reasons.append("phash_ausente")
        decisions_for_sha = human.get(digest, [])
        if any(model != entry.get("modelo") or decision not in ("correcto", "aceptado") for model, decision in decisions_for_sha):
            reasons.append("decision_humana_conflictiva")
        if physical_group_tokens(merged) & holdout_tokens:
            reasons.append("grupo_fisico_en_val_test")
        near = []
        if phash is not None:
            for part in ("train", "val", "test"):
                near.extend((part, sha) for old_ph, sha in base_phash[part] if (phash ^ old_ph).bit_count() <= 4)
            if near:
                reasons.append("phash_cercano_v10_" + ",".join(sorted({part for part, _ in near})))
        result = {"sha256": digest, "modelo": entry.get("modelo"), "path": str(path),
                  "phash": entry.get("phash"), "origen_revision": entry.get("origen_revision"),
                  "evidencia_periodo": entry.get("evidencia_periodo"), "motivos": reasons}
        if reasons:
            rejected.append(result)
        else:
            row_out = dict(row)
            row_out.update(path=str(path), estado_etiqueta="kilo_certificada",
                               origen_revision="kilo_certificada", grupo=(
                                   row.get("grupo") or "kilo:" + digest))
            candidates.append((result, row_out))

    # Collapse perceptual neighbors inside the Kilo proposal, keeping the best
    # documented original by pixel area. Existing v10 representatives always win.
    parent = list(range(len(candidates)))
    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    for i, (entry_a, _) in enumerate(candidates):
        ha = int(entry_a["phash"], 16)
        for j in range(i + 1, len(candidates)):
            hb = int(candidates[j][0]["phash"], 16)
            if (ha ^ hb).bit_count() <= 4:
                union(i, j)
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(len(candidates)):
        groups[find(i)].append(i)
    keep = []
    for indices in groups.values():
        def quality(idx: int):
            path = Path(candidates[idx][1]["path"])
            with Image.open(path) as image:
                area = image.width * image.height
            row = candidates[idx][1]
            return (area, bool(row.get("autor")), bool(row.get("licencia_url")), row["sha256"])
        winner = max(indices, key=quality)
        keep.append(candidates[winner])
        for idx in indices:
            if idx != winner:
                rejected.append({**candidates[idx][0], "motivos": ["phash_duplicado_kilo_conservado=" + candidates[winner][0]["sha256"]]})

    split = json.loads(base_bytes)
    original_train = len(split["train"])
    split["train"].extend(row for _, row in keep)
    # val/test remain the exact original JSON values; unknown holdout content is untouched.
    OUT.mkdir(parents=True, exist_ok=False)
    split_bytes = json.dumps(split, ensure_ascii=False, indent=2).encode("utf-8")
    (OUT / "splits.json").write_bytes(split_bytes)
    by_model = Counter(row["modelo"] for _, row in keep)
    report = {
        "created": datetime.now().astimezone().isoformat(),
        "base_dataset": str(BASE), "base_split_sha256": hashlib.sha256(base_bytes).hexdigest(),
        "delivery": str(DELIVERY), "delivery_sha256": delivery_sha,
        "kilo_audit": str(AUDIT), "audit_eligible_rows": sum(bool(e.get("train_eligible")) for e in audit.get("entries", [])),
        "kept_train_rows": len(keep), "kept_by_vehicle": dict(sorted(by_model.items())),
        "rejected_rows": len(rejected), "rejection_counts": dict(Counter(reason.split(":", 1)[0] for row in rejected for reason in row["motivos"])),
        "rejected_sha": rejected, "added_train_sha": [e["sha256"] for e, _ in keep],
        "train_rows_before": original_train, "train_rows_after": len(split["train"]),
        "val_rows": len(split["val"]), "test_rows": len(split["test"]),
        "val_json_unchanged": split["val"] == json.loads(base_bytes)["val"],
        "test_json_unchanged": split["test"] == json.loads(base_bytes)["test"],
        "test_metrics_read": False, "human_decisions_modified": False,
        "split_sha256": hashlib.sha256(split_bytes).hexdigest(),
        "note": "Kilo photos are train-only. Existing v10 val/test and decisions were preserved; physical group IDs and pHash were checked. A shared photographer/source alone is provenance, not a physical-vehicle group.",
    }
    (OUT / "audit-kilo-v10.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("kept_train_rows", "kept_by_vehicle", "rejected_rows", "rejection_counts", "train_rows_after", "val_rows", "test_rows", "val_json_unchanged", "test_json_unchanged", "test_metrics_read", "split_sha256")}, ensure_ascii=False))
    return 0


def main() -> int:
    lock_path = ROOT / "ciclo.lock"
    with lock_path.open("a+b") as lock:
        if lock.seek(0, os.SEEK_END) == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("ciclo.lock está ocupado; no se procesa la entrega en paralelo.") from exc
        try:
            return run_audit()
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


if __name__ == "__main__":
    raise SystemExit(main())
