"""Extrae candidatos por clase de un snapshot de Hugging Face con atribución individual."""
import argparse
import csv
import hashlib
import io
import json
import time
from collections import Counter
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, urlsplit
from zipfile import ZipFile

from PIL import Image
from remotezip import RemoteZip

from commons import FIELDS
from dataset import LABELS, LICENSES
from openverse_flickr import license_matches

BASE = 'https://huggingface.co/datasets/timdwms/us-car-models-1948-2026/resolve/063a8a846d4797c520447bf29ddf51318a4e792c/images/'


def eligible_row(r):
    license_id=r['license'].upper()
    return (r['filter']=='ok' and bool(r['generation'] and r['author'])
            and license_id in LICENSES and urlsplit(r['commons_url']).hostname=='commons.wikimedia.org'
            and license_matches(license_id,r['license_url'])
            and r['zip']==f"{r['make']}.zip" and r['file_name'].startswith(f"{r['make']}/{r['model']}/"))


def retry_time(error):
    now = time.time()
    until = None
    while error:
        response = getattr(error, 'response', None)
        headers = getattr(response, 'headers', None) or getattr(error, 'headers', {})
        value = headers.get('Retry-After', '') if headers else ''
        if value:
            try:
                advised = now + int(value) if value.isdigit() else parsedate_to_datetime(value).timestamp()
                until = max(until or now+60, advised)
            except (TypeError, ValueError, OverflowError):
                pass
        error = error.__cause__ or error.__context__
    return until if until is not None else now+86400


def main(args):
    cooldown = args.output/'reintento.json'
    if not args.zips and cooldown.is_file():
        until = json.loads(cooldown.read_text(encoding='utf8'))['retry_at']
        if time.time() < until:
            print('Hugging Face: espera hasta', time.ctime(until), flush=True)
            return
    selected = {}
    counts = Counter()
    with args.metadata.open(encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            label = f"{r['make']} {r['model']}"
            if label not in args.labels or not eligible_row(r):
                continue
            counts[label] += 1
            selected.setdefault(r['zip'], {}).setdefault(label, []).append(r)
    print('Candidatos por clase:', dict(counts), flush=True)
    args.output.mkdir(parents=True, exist_ok=args.reanudar)
    downloaded = Counter()
    sources, hashes = set(), set()
    manifest = args.output/'para_revision.csv'
    for known in [*args.conocidos, *([manifest] if manifest.is_file() else [])]:
        with known.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                if not row.get('archivo'): continue
                sources.add(row['fuente'].rstrip('/'))
                if row.get('sha256'): hashes.add(row['sha256'])
                if known == manifest: downloaded[row['modelo']] += 1
    new_manifest = not manifest.exists() or manifest.stat().st_size == 0
    limits = {label: min(args.maximo, downloaded[label]+args.incremento) if args.incremento else args.maximo
              for label in args.labels}
    exhausted_file = args.output/'agotadas.json'
    exhausted = set(json.loads(exhausted_file.read_text(encoding='utf8'))) if args.incremento and exhausted_file.is_file() else set()
    with manifest.open('a', encoding='utf8', newline='') as f:
        writer = csv.DictWriter(f, FIELDS)
        if new_manifest: writer.writeheader()
        rank = {label:index for index,label in enumerate(args.labels)}
        for archive, classes in sorted(selected.items(), key=lambda item:min(rank[label] for label in item[1])):
            if all(downloaded[label]>=limits[label] or label in exhausted for label in classes):
                continue
            try:
                with (ZipFile(args.zips/archive) if args.zips else RemoteZip(BASE+quote(archive), timeout=25)) as z:
                    for label, rows in sorted(classes.items(), key=lambda item:rank[item[0]]):
                        if label in exhausted:
                            continue
                        # Lectura en orden del archivo para aprovechar el búfer HTTP de RemoteZip.
                        rows = sorted(rows, key=lambda r: z.getinfo(r['file_name']).header_offset)
                        for r in rows:
                            if downloaded[label] >= limits[label]:
                                break
                            source = r['commons_url'].rstrip('/')
                            if source in sources or z.getinfo(r['file_name']).file_size > 20_000_000:
                                continue
                            content = z.read(r['file_name'])
                            sha = hashlib.sha256(content).hexdigest()
                            if sha in hashes:
                                continue
                            with Image.open(io.BytesIO(content)) as photo:
                                if photo.format != 'JPEG' or min(photo.size) < 224:
                                    continue
                                photo.verify()
                            path = Path('fotos')/label/f'{sha}.jpg'
                            (args.output/path).parent.mkdir(parents=True, exist_ok=True)
                            temporary = (args.output/path).with_suffix('.tmp')
                            temporary.write_bytes(content)
                            temporary.replace(args.output/path)
                            writer.writerow(dict(modelo=label,generacion=r['generation'],fuente=r['commons_url'],autor=r['author'],
                                                 licencia=r['license'].upper(),revisada='no',archivo=path.as_posix(),
                                                 licencia_url=r['license_url'],titulo=r['commons_title'],sha256=sha))
                            hashes.add(sha); sources.add(source); downloaded[label] += 1
                            f.flush()
                        else:
                            if args.incremento:
                                exhausted.add(label)
                                staged = exhausted_file.with_suffix('.tmp')
                                staged.write_text(json.dumps(sorted(exhausted)), encoding='utf8')
                                staged.replace(exhausted_file)
            except Exception as error:
                print(f'{archive}: {type(error).__name__}: {error}', flush=True)
                if not args.zips:
                    # RemoteZip puede envolver el estado HTTP. Aplazar cualquier fallo remoto.
                    until = retry_time(error)
                    staged = cooldown.with_suffix('.tmp')
                    staged.write_text(json.dumps({'retry_at': until}), encoding='utf8')
                    staged.replace(cooldown)
                    print('Hugging Face: reintento aplazado hasta', time.ctime(until), flush=True)
                    break
    print('Descargadas, pendientes de curación:', dict(downloaded), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('metadata', type=Path); p.add_argument('output', type=Path)
    p.add_argument('--labels', nargs='+', choices=LABELS, default=LABELS)
    p.add_argument('--maximo', type=int, default=250)
    p.add_argument('--incremento', type=int, default=0, help='Límite adicional por clase y vuelta del ciclo.')
    p.add_argument('--zips', type=Path, help='Usar archivos descargados localmente en lugar de HTTP Range.')
    p.add_argument('--reanudar', action='store_true', help='Continuar un lote existente hasta su límite por clase.')
    p.add_argument('--conocidos', nargs='+', type=Path, default=[], help='Manifiestos para excluir fotos ya registradas.')
    main(p.parse_args())
