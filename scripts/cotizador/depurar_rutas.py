import csv
from pathlib import Path

base = Path.home() / "AppData/Local/SIGE-GNV-Dataset/entrada"
for lote_name in ["opencode-2026-11-25-entrega-002", "opencode-2026-11-24-commons", "flickr-prioritarios"]:
    lote = base / lote_name
    if not lote.is_dir():
        continue
    csv_path = lote / "para_revision.csv"
    if not csv_path.is_file():
        csv_path = lote / "candidatos.csv"
    if not csv_path.is_file():
        continue
    fotos_dir = lote / "fotos"
    print(f"=== {lote_name} ===")
    print(f"fotos dir exists: {fotos_dir.exists()}")
    if fotos_dir.exists():
        fotos = list(fotos_dir.iterdir())[:3]
        print(f"primeras 3 fotos: {[f.name for f in fotos]}")
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for i, row in enumerate(reader):
            if i >= 3:
                break
            print("  archivo:", row.get("archivo"))
            print("  descarga:", row.get("descarga"))
            print("  grupo:", row.get("grupo"))
    print()
