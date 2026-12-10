"""Summarize existing OpenCode label warnings across all ten vehicle classes."""
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
REPO = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "dataset-mision-10-20261207/auditoria-hallazgos-opencode-v10-train-val.json"
CLASSES = ["Toyota Corolla", "Hyundai Accent", "Suzuki Alto", "Mazda Familia", "Toyota Hiace",
           "Suzuki Swift", "Toyota RAV4", "Toyota Vitz", "Nissan Sunny", "Suzuki Carry"]
data = json.loads(SOURCE.read_text(encoding="utf-8"))
by_class = {name: Counter() for name in CLASSES}
records = defaultdict(list)
for row in data.get("items", []):
    name = row.get("modelo_actual")
    if name not in by_class:
        continue
    cats = set(row.get("warning_categories", []))
    by_class[name]["unique_warning_sha"] += 1
    for split, key in (("train", "train_dudosas"), ("val", "val_dudosas")):
        if key in cats and row.get("split") == split:
            by_class[name][f"{split}_dudosas"] += 1
    if "title_cross_label" in cats:
        by_class[name]["title_cross_label"] += 1
    by_class[name]["with_human_decision"] += bool(row.get("human_decisions"))
    by_class[name]["with_human_history"] += bool(row.get("human_history"))
    records[name].append({"sha256": row.get("sha256"), "split": row.get("split"),
        "categories": sorted(cats), "has_human_decision": bool(row.get("human_decisions")),
        "has_human_history": bool(row.get("human_history"))})
result = {"created": datetime.now().astimezone().isoformat(), "source": str(SOURCE),
    "source_sha256": __import__("hashlib").sha256(SOURCE.read_bytes()).hexdigest(),
    "unique_warning_sha": data.get("warning_union_unique_sha"),
    "corrections_manifest_ready": data.get("corrections_manifest_ready"),
    "test_rows_read": data.get("test_rows_read"), "test_metrics_read": data.get("test_metrics_read"),
    "human_decisions_modified": data.get("human_decisions_modified"),
    "by_class": {k: dict(by_class[k]) for k in CLASSES},
    "sha_by_class": {k: records[k] for k in CLASSES},
    "interpretation": "Un token de título o similitud es una alerta para revisar, no evidencia suficiente para cambiar una etiqueta aprobada. Las filas dudosas se excluyeron temporalmente del corte de entrenamiento/validación; las decisiones humanas originales no cambiaron."}
out = ROOT / "dataset-mision-10-20261207/auditoria-etiquetas-v11-resumen.json"
out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
lines = ["# Auditoría de etiquetas — corte v11", "", f"Generado: {result['created']}",
    f"Fuente: `{SOURCE}` (SHA-256 `{result['source_sha256']}`).", "",
    f"Hallazgos únicos documentados: {result['unique_warning_sha']}; manifiesto de correcciones listo: `{result['corrections_manifest_ready']}`. Test y métricas independientes leídos: `{result['test_rows_read']}` / `{result['test_metrics_read']}`. Decisiones humanas modificadas: `{result['human_decisions_modified']}`.", "",
    "| Clase | SHA señalados | Train dudosas | Val dudosas | Alertas por título | Voto humano presente | Historial presente |", "|---|---:|---:|---:|---:|---:|---:|"]
for name in CLASSES:
    x = by_class[name]
    lines.append(f"| {name} | {x['unique_warning_sha']} | {x['train_dudosas']} | {x['val_dudosas']} | {x['title_cross_label']} | {x['with_human_decision']} | {x['with_human_history']} |")
lines += ["", result["interpretation"], "", "Los SHA de cada fila se conservan en el JSON complementario. El proceso no clasificó imágenes ni editó decisiones.", ""]
(REPO / "docs/cotizador-dataset/AUDITORIA-ETIQUETAS-V11.md").write_text("\n".join(lines), encoding="utf-8")
print(json.dumps({"status": "written", "sha": result["unique_warning_sha"], "manifest_ready": result["corrections_manifest_ready"],
    "output": str(REPO / "docs/cotizador-dataset/AUDITORIA-ETIQUETAS-V11.md"),
    "by_class": result["by_class"], "test_metrics_read": result["test_metrics_read"],
    "human_decisions_modified": result["human_decisions_modified"]}, ensure_ascii=False), flush=True)
