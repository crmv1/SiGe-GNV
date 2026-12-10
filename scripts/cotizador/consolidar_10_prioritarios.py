import csv
import hashlib
import json
import shutil
import sys
from pathlib import Path

BASE = Path.home() / "AppData/Local/SIGE-GNV-Dataset"
ENTRADA = BASE / "entrada"
CONSOLIDADO = BASE / "consolidado.csv"
DESTINO_FOTOS = BASE / "importados"

PRIORITARIOS = {
    "Toyota Corolla", "Hyundai Accent", "Suzuki Alto", "Mazda Familia",
    "Toyota Hiace", "Suzuki Swift", "Toyota RAV4", "Toyota Vitz",
    "Nissan Sunny", "Suzuki Carry",
}

FIELDS = [
    "modelo", "generacion", "angulo", "grupo", "fuente", "autor",
    "licencia", "revisada", "archivo", "descarga", "licencia_url",
    "titulo", "sha256", "phash", "evidencia_identificacion",
    "metadatos_disponibles", "grupo_fisico", "url_original", "url_licencia",
]

LICENSES = {"CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "CC-BY-3.0", "CC-BY-SA-3.0",
            "CC-BY-2.0", "CC-BY-SA-2.0", "PERMISO-ESCRITO"}

def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def cargar_shas_existentes():
    shas = set()
    if not CONSOLIDADO.is_file():
        return shas
    with CONSOLIDADO.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            s = (row.get("sha256") or "").strip()
            if s:
                shas.add(s)
    return shas

def main():
    shas_existentes = cargar_shas_existentes()
    shas_vistos = set(shas_existentes)
    total_nuevas = 0
    total_duplicadas = 0
    total_rechazadas = 0
    lotes_procesados = 0

    modo = "a" if CONSOLIDADO.is_file() else "w"
    with CONSOLIDADO.open(modo, encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, FIELDS)
        if modo == "w":
            writer.writeheader()

        for lote_dir in sorted(ENTRADA.iterdir()):
            if not lote_dir.is_dir():
                continue
            csv_path = lote_dir / "para_revision.csv"
            if not csv_path.is_file():
                csv_path = lote_dir / "candidatos.csv"
            if not csv_path.is_file():
                continue

            fotos_dir = lote_dir / "fotos"
            lote_nuevas = 0
            lote_duplicadas = 0
            lote_rechazadas = 0

            with csv_path.open(encoding="utf-8-sig", newline="") as src:
                reader = csv.DictReader(src)
                for row in reader:
                    modelo = (row.get("modelo") or "").strip()
                    if modelo not in PRIORITARIOS:
                        continue
                    licencia = (row.get("licencia") or "").strip()
                    if licencia not in LICENSES:
                        total_rechazadas += 1
                        lote_rechazadas += 1
                        continue
                    campos = ("autor", "fuente", "grupo", "generacion", "angulo")
                    if any(not (row.get(c) or "").strip() for c in campos):
                        total_rechazadas += 1
                        lote_rechazadas += 1
                        continue

                    archivo_rel = (row.get("archivo") or "").strip()
                    if not archivo_rel:
                        total_rechazadas += 1
                        lote_rechazadas += 1
                        continue

                    path = (fotos_dir / archivo_rel).resolve()
                    try:
                        path = path.resolve(strict=True)
                    except FileNotFoundError:
                        total_rechazadas += 1
                        lote_rechazadas += 1
                        continue

                    if not path.is_relative_to(fotos_dir.resolve()) or not path.is_file():
                        total_rechazadas += 1
                        lote_rechazadas += 1
                        continue

                    if path.stat().st_size > 20_000_000:
                        total_rechazadas += 1
                        lote_rechazadas += 1
                        continue

                    sha = sha256_file(path)
                    if sha in shas_vistos:
                        total_duplicadas += 1
                        lote_duplicadas += 1
                        continue

                    valores = {k: (row.get(k) or "").strip() for k in FIELDS}
                    valores["sha256"] = sha
                    valores["revisada"] = "no"
                    dest_rel = Path("fotos") / modelo / f"{sha}{path.suffix.lower()}"
                    dest_path = DESTINO_FOTOS / dest_rel
                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    if not dest_path.exists():
                        shutil.copy2(path, dest_path)
                    valores["archivo"] = dest_rel.as_posix()
                    writer.writerow(valores)
                    shas_vistos.add(sha)
                    total_nuevas += 1
                    lote_nuevas += 1

            lotes_procesados += 1
            print(f"Lote {lote_dir.name}: nuevas={lote_nuevas} duplicadas={lote_duplicadas} rechazadas={lote_rechazadas}", flush=True)

    print(f"\nTotal: lotes={lotes_procesados} nuevas={total_nuevas} duplicadas={total_duplicadas} rechazadas={total_rechazadas}", flush=True)

if __name__ == "__main__":
    main()
