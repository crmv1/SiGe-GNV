"""Read-only leakage check for OpenCode's frozen 220-row holdout; no images opened."""
import csv
import json
import os
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
root = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
holdout = root / "opencode-staging/entregas-evidencia/2026-12-07-muestra-independiente/muestra.csv"
split_path = repo / "docs/cotizador-dataset/prioritario-10-20261207-v11-opencode-v2-clean/splits.json"
rows = list(csv.DictReader(holdout.open(encoding="utf-8-sig", newline="")))
split = json.loads(split_path.read_text(encoding="utf-8"))
reference = [row for part in ("train", "val", "test") for row in split[part]]
sha_index = {str(row.get("sha256", "")).casefold() for row in reference}
groups = {field: {str(row.get(field, "")).strip().casefold() for row in reference if row.get(field)}
          for field in ("grupo", "grupo_fisico")}
phashes = [int(str(row.get("phash", "")), 16) for row in reference if row.get("phash")]
sha_hits = []
group_hits = []
phash_hits = []
for row in rows:
    digest = row.get("sha256", "").casefold()
    if digest in sha_index:
        sha_hits.append(digest)
    for field in groups:
        value = str(row.get(field, "")).strip().casefold()
        if value and value in groups[field]:
            group_hits.append((digest, field, value))
    if row.get("phash"):
        value = int(row["phash"], 16)
        distances = [(value ^ other).bit_count() for other in phashes]
        best = min(distances, default=65)
        if best <= 4:
            phash_hits.append((digest, best))
result = {"holdout_rows": len(rows), "reference_rows": len(reference), "sha_overlap": len(sha_hits),
          "group_overlap": len(group_hits), "phash_le_4_overlap": len(phash_hits),
          "sha_examples": sha_hits[:10], "group_examples": group_hits[:10],
          "phash_examples": phash_hits[:10], "images_opened": False, "labels_used": False,
          "test_metrics_read": False, "human_decisions_modified": False,
          "holdout_manifest": str(holdout), "split_sha256": __import__("hashlib").sha256(split_path.read_bytes()).hexdigest()}
out = root / "dataset-mision-10-20261207/holdout-v11-opencode-v2-metadata-audit.json"
out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(result, ensure_ascii=False), flush=True)
if sha_hits or group_hits or phash_hits:
    raise SystemExit(2)
