"""Publica en consolidado.csv los lotes ya validados por importar_opencode.

Réplica del paso de copia de ciclo.py (entrada -> importados) y luego
**alta aditiva**: solo se agregan filas que aún no están en consolidado,
verificadas contra los bytes del archivo (SHA-256) y contra el inventario
actual (SHA y pHash con espejo, distancia <= 5 bits).

No reconstruye consolidado.csv: un rebuild completo hoy bajaría el
inventario (filas cuyo manifiesto se encogió y pHash internos ya
publicados), y eso destruiría aprobaciones humanas vigentes. Por eso se
conserva cada fila existente y solo se agrega lo nuevo.

No toca pausar-automatizacion, votos humanos ni decisiones de Codex/Kilo.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import msvcrt  # noqa: E402

from commons import FIELDS  # noqa: E402

MAX_BYTES = 20_000_000
COPIAS = 3


def leer(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("sha256")]


def copiar_lotes(root: Path) -> int:
    """Copia idempotente entrada/entregas-validadas -> importados/ (ciclo.py:291)."""
    inbox = root / "entrada"
    validadas = root / "entregas-validadas"
    manifests: list[Path] = []
    if inbox.is_dir():
        manifests += sorted(inbox.glob("*/para_revision.csv"))
    if validadas.is_dir():
        manifests += sorted(validadas.glob("*/para_revision.csv"))
    copiados = 0
    for manifest in manifests:
        if manifest.parent.name.startswith("opencode-") and not (
            manifest.parent / "LISTOS_PARA_IMPORTAR"
        ).is_file():
            continue
        target = root / "importados" / manifest.parent.name / manifest.name
        target.parent.mkdir(parents=True, exist_ok=True)
        with manifest.open(encoding="utf-8-sig", newline="") as inp, \
                target.with_suffix(".tmp").open("w", encoding="utf8", newline="") as out:
            reader = csv.DictReader(inp)
            writer = csv.DictWriter(out, reader.fieldnames)
            writer.writeheader()
            for row in reader:
                if row.get("archivo"):
                    source = manifest.parent / row["archivo"]
                    if not source.is_file():
                        continue
                    asset = target.parent / "fotos" / row["modelo"] / source.name
                    asset.parent.mkdir(parents=True, exist_ok=True)
                    if not asset.exists():
                        tmp = asset.with_suffix(".tmp")
                        shutil.copyfile(source, tmp)
                        tmp.replace(asset)
                    row["archivo"] = asset.relative_to(target.parent).as_posix()
                writer.writerow(row)
        temporary = target.with_suffix(".tmp")
        nuevas = sum(1 for r in leer(temporary) if r.get("sha256"))
        previas = sum(1 for r in leer(target) if r.get("sha256"))
        if nuevas == 0 and previas > 0:
            temporary.unlink()
            continue
        if nuevas != previas or temporary.read_bytes() != target.read_bytes():
            temporary.replace(target)
            copiados += 1
        else:
            temporary.unlink()
    return copiados


def manifiestos(root: Path) -> list[Path]:
    manifests = sorted((root / "importados").glob("*/*.csv"))
    for provider in ("flickr", "wikimedia", "carimages", "hugging-face"):
        p = root / provider / "para_revision.csv"
        if p.is_file():
            manifests.append(p)
    return [m for m in manifests if m.is_file()]


def bandas(ph: int) -> list[int]:
    return [ph >> s & 0xFFFF for s in (0, 16, 32, 48)]


def huellas(rows: list[dict]) -> tuple[set[str], dict[int, list[int]], list[int]]:
    shas: set[str] = set()
    indice: dict[int, list[int]] = {}
    valores: list[int] = []
    for r in rows:
        sha = (r.get("sha256") or "").strip().lower()
        if sha:
            shas.add(sha)
        p = (r.get("phash") or "").strip()
        if len(p) == 16 and all(c in "0123456789abcdef" for c in p):
            ph = int(p, 16)
            i = len(valores)
            valores.append(ph)
            for b in bandas(ph):
                indice.setdefault(b, []).append(i)
    return shas, indice, valores


def cercano(ph: int, indice: dict[int, list[int]], valores: list[int]) -> bool:
    ids: set[int] = set()
    for b in bandas(ph):
        ids.update(indice.get(b, ()))
    return any((ph ^ valores[i]).bit_count() <= 5 for i in ids)


def phash_archivo(path: Path, cache, sha: str) -> int | None:
    """Misma caché y mismo cálculo que auditar_candidatos (sha + ph + espejo)."""
    try:
        from PIL import Image, ImageOps
        import imagehash
    except ImportError:
        return None
    try:
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        fila = cache.execute(
            "SELECT sha,ph,mirror FROM fingerprints WHERE path=? AND size=? AND mtime=?",
            key).fetchone()
        if fila is None:
            with Image.open(path) as original:
                imagen = ImageOps.exif_transpose(original).convert("RGB")
                ph = str(imagehash.phash(imagen))
                mirror = str(imagehash.phash(ImageOps.mirror(imagen)))
            cache.execute(
                "INSERT OR REPLACE INTO fingerprints VALUES (?,?,?,?,?,?)",
                (str(path), stat.st_size, stat.st_mtime_ns, sha, ph, mirror))
            cache.commit()
            return int(ph, 16)
        return int(fila[1], 16)
    except Exception:  # noqa: BLE001 - imagen ilegible: se omite sin romper
        return None


def respaldar(root: Path) -> Path:
    src = root / "consolidado.csv"
    dst = root / f"consolidado.csv.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copyfile(src, dst)
    for viejo in sorted(root.glob("consolidado.csv.bak-*"))[:-COPIAS]:
        try:
            viejo.unlink()
        except OSError:
            pass
    return dst


def emit(root: Path, msg: str) -> None:
    """Resultado por consola y en el registro central de la misión."""
    print(msg, flush=True)
    try:
        with (root / "descargas-opencode.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("datos", type=Path)
    p.add_argument("--espera", type=int, default=0)
    p.add_argument("--maximo", type=int, default=500,
                   help="Filas nuevas máximo por publicación.")
    args = p.parse_args()
    root = args.datos.resolve()

    lock_path = root / "ciclo.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        fin = time.monotonic() + args.espera
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= fin:
                    emit(root, "PUBLICACION aplazada: ciclo compartido activo")
                    return 0
                time.sleep(2)

        consolidado = root / "consolidado.csv"
        previas = leer(consolidado)
        if not previas:
            emit(root, "PUBLICACION sin consolidado previo")
            return 1

        copiados = copiar_lotes(root)
        shas, indice, valores = huellas(previas)

        import sqlite3
        from contextlib import closing
        db_path = root / "huellas.sqlite"
        nuevas: list[dict] = []
        descartadas: dict[str, int] = {}
        with closing(sqlite3.connect(db_path)) as cache:
            cache.execute(
                "CREATE TABLE IF NOT EXISTS fingerprints (path TEXT, size INTEGER, "
                "mtime INTEGER, sha TEXT, ph TEXT, mirror TEXT, "
                "PRIMARY KEY(path,size,mtime))")
            for manifest in manifiestos(root):
                if len(nuevas) >= args.maximo:
                    break
                with manifest.open(encoding="utf-8-sig", newline="") as f:
                    for row in csv.DictReader(f):
                        if len(nuevas) >= args.maximo:
                            break
                        sha = (row.get("sha256") or "").strip().lower()
                        if not sha or sha in shas:
                            continue
                        archivo = row.get("archivo") or ""
                        if not archivo:
                            continue
                        path = (manifest.parent / archivo).resolve()
                        if not path.is_file() or path.stat().st_size > MAX_BYTES:
                            descartadas["archivo"] = descartadas.get("archivo", 0) + 1
                            continue
                        data = path.read_bytes()
                        digest = hashlib.sha256(data).hexdigest()
                        if digest != sha:
                            descartadas["sha"] = descartadas.get("sha", 0) + 1
                            continue
                        ph = phash_archivo(path, cache, digest)
                        if ph is None:
                            descartadas["phash"] = descartadas.get("phash", 0) + 1
                            continue
                        if cercano(ph, indice, valores):
                            descartadas["pHash_duplicada"] = descartadas.get("pHash_duplicada", 0) + 1
                            continue
                        out = {k: (row.get(k) or "").strip() for k in FIELDS}
                        out["sha256"] = digest
                        out["archivo"] = str(path)
                        out["revisada"] = "no"
                        out["phash"] = f"{ph:016x}"
                        nuevas.append(out)
                        shas.add(digest)
                        i = len(valores)
                        valores.append(ph)
                        for b in bandas(ph):
                            indice.setdefault(b, []).append(i)

        if not nuevas:
            emit(root, f"PUBLICACION nada nuevo; consolidado={len(previas)} "
                       f"copiados={copiados} descartes={json.dumps(descartadas, ensure_ascii=False)}")
            return 0

        respaldo = respaldar(root)
        staged = consolidado.with_suffix(".csv.tmp")
        with staged.open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(previas)
            writer.writerows(nuevas)
        # Otra tarea puede tener consolidado.csv abierto (misión de validación):
        # el reemplazo atómico falla con violación de uso; se reintenta.
        for intento in range(8):
            try:
                os.replace(staged, consolidado)
                break
            except PermissionError:
                if intento == 7:
                    staged.unlink(missing_ok=True)
                    emit(root, "PUBLICACION aplazada: consolidado.csv en uso por otra tarea")
                    return 0
                time.sleep(2)

        por_modelo: dict[str, int] = {}
        for r in nuevas:
            m = r.get("modelo") or "?"
            por_modelo[m] = por_modelo.get(m, 0) + 1
        emit(root, f"PUBLICACION ok consolidado={len(previas) + len(nuevas)} "
                   f"nuevas={len(nuevas)} por_vehiculo={json.dumps(por_modelo, ensure_ascii=False)} "
                   f"descartes={json.dumps(descartadas, ensure_ascii=False)} "
                   f"copiados={copiados} respaldo={respaldo.name}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
