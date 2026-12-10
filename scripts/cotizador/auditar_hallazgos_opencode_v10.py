"""Join OpenCode's v10 label-warning manifests to human decisions read-only.

Only train/validation evidence is consumed. Test images and metrics are never read.
"""
import hashlib
import json
import os
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "opencode-staging/entregas-evidencia/2026-12-07-analisis-etiquetas"
OUT = ROOT / "dataset-mision-10-20261207/auditoria-hallazgos-opencode-v10-train-val.json"
EXPECTED_SPLIT = "1e2e09bdd3f76acc46d31ab5d319268d9fdb1bb3446179b26881fc7c7ae5cffb"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stable_json(path: Path):
    before = path.stat()
    raw = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"OpenCode cambió el archivo durante lectura: {path}")
    return json.loads(raw), sha(raw)


def main():
    if OUT.exists():
        raise FileExistsError(f"No se sobrescribe auditoría previa: {OUT}")
    entrega, entrega_sha = stable_json(EVIDENCE / "ENTREGA.json")
    if entrega.get("estado") != "EVIDENCIA_NO_ENTRENAMIENTO" or entrega.get("test_leido") is not False:
        raise RuntimeError("La entrega OpenCode no es el paquete de análisis esperado.")
    source_specs = {
        "train_dudosas": "TRAIN-ETIQUETAS-DUDOSAS.json",
        "val_dudosas": "VAL-ETIQUETAS-DUDOSAS.json",
        "sospechosas": "ETIQUETAS-SOSPECHOSAS-v10.json",
    }
    sources = {name: stable_json(EVIDENCE / filename) for name, filename in source_specs.items()}
    for name, (obj, _) in sources.items():
        split_sha = obj.get("split_sha256")
        if split_sha and split_sha != EXPECTED_SPLIT:
            raise RuntimeError(f"{name} usa otra partición: {split_sha}")

    warnings = {}
    for name in ("train_dudosas", "val_dudosas"):
        warnings[name] = sources[name][0].get("items", [])
    raw_title_warnings = sources["sospechosas"][0].get("titulos_que_nombran_otro_vehiculo", [])
    split_path = REPO / "docs/cotizador-dataset/prioritario-10-20261207-v10-reconciled/splits.json"
    split_raw = split_path.read_bytes()
    if sha(split_raw) != EXPECTED_SPLIT:
        raise RuntimeError("El corte v10 ya no coincide con el SHA de las advertencias.")
    split = json.loads(split_raw)
    by_sha = {str(row["sha256"]).lower(): {"split": part, **row}
              for part in ("train", "val") for row in split[part]}

    # Stay strictly inside known train/validation rows. Title warnings outside
    # those manifests are counted but never joined to a test partition.
    warnings["title_cross_label"] = [item for item in raw_title_warnings
                                     if str(item.get("sha256", "")).lower() in by_sha]
    out_of_scope_title_rows = len(raw_title_warnings) - len(warnings["title_cross_label"])
    for category in ("train_dudosas", "val_dudosas"):
        out_of_scope = [item for item in warnings[category]
                        if str(item.get("sha256", "")).lower() not in by_sha]
        if out_of_scope:
            raise RuntimeError(f"{category} contiene filas fuera de train/val v10")
    all_sha = {str(item.get("sha256", "")).lower() for values in warnings.values() for item in values}
    all_sha.discard("")
    decisions = defaultdict(list); history = defaultdict(list)
    db_path = ROOT / "decisiones.sqlite"
    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30) as db:
        for table, target in (("identidad_revision", decisions), ("identidad_revision_historial", history)):
            cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            if {"modelo", "sha", "decision"} <= cols:
                for model, digest, vote, date in db.execute(f"SELECT modelo,sha,decision,fecha FROM {table}"):
                    digest = str(digest).lower()
                    if digest in all_sha:
                        target[digest].append({"modelo": model, "decision": vote, "fecha": date})

    items = {}
    for category, values in warnings.items():
        for item in values:
            digest = str(item.get("sha256", "")).lower()
            if not digest:
                continue
            row = by_sha.get(digest, {})
            entry = items.setdefault(digest, {"sha256": digest, "split": row.get("split"),
                "modelo_actual": row.get("modelo"), "titulo": row.get("titulo"),
                "fuente": row.get("fuente"), "phash": row.get("phash"), "grupo": row.get("grupo"),
                "warning_categories": [], "open_code_evidence": [], "human_decisions": decisions.get(digest, []),
                "human_history": history.get(digest, [])})
            entry["warning_categories"].append(category)
            entry["open_code_evidence"].append({k: item.get(k) for k in
                ("modelo_actual", "token", "identidad_sugerida", "confianza", "accion_sugerida", "titulo", "evidencia", "motivo") if k in item})

    by_class_split = Counter((x.get("modelo_actual"), x.get("split")) for x in items.values())
    summary = {
        "created": datetime.now().astimezone().isoformat(),
        "opencode_delivery_state": entrega.get("estado"), "opencode_delivery_sha256": entrega_sha,
        "source_hashes": {name: digest for name, (_, digest) in sources.items()},
        "base_v10_split_sha256": sha(split_raw),
        "warning_union_unique_sha": len(items),
        "title_warning_rows_out_of_train_val_scope": out_of_scope_title_rows,
        "warning_counts_unique": {name: len({str(x.get("sha256", "")).lower() for x in rows}) for name, rows in warnings.items()},
        "warning_by_current_class_and_split": {f"{model}|{part}": count for (model, part), count in
            sorted(by_class_split.items(), key=lambda pair: (str(pair[0][0]), str(pair[0][1])))},
        "unique_sha_with_human_decision": sum(bool(x["human_decisions"]) for x in items.values()),
        "unique_sha_with_human_history": sum(bool(x["human_history"]) for x in items.values()),
        "test_rows_read": False, "test_metrics_read": False, "human_decisions_modified": False,
        "corrections_manifest_ready": False,
        "items": list(items.values()),
        "note": "These are warning/evidence rows only, not approved label corrections. Title tokens can be aliases; no vote or label is changed here.",
    }
    temp = OUT.with_suffix(".json.tmp")
    temp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, OUT)
    print(json.dumps({k: summary[k] for k in ("warning_union_unique_sha", "warning_counts_unique",
        "warning_by_current_class_and_split", "unique_sha_with_human_decision", "unique_sha_with_human_history",
        "test_rows_read", "corrections_manifest_ready")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
