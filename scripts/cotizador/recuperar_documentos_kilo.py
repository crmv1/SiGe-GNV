"""Recuperacion documental scoped de Kilo para sus vehiculos exclusivos.

Solo procesa candidatos que fallan UNICAMENTE por documentacion (pasan
consenso/licencia/fecha/calidad/integridad/pHash). Reutiliza los mismos
helpers de red que recuperar_documentos.py y escribe en documentacion.sqlite
(con el mismo esquema oficial). No decide identidad ni toca votos.
"""
import csv
import hashlib
import json
import re
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image
import imagehash

import recuperar_documentos as rd
from calibrar_aceptacion import signals, scores_for, passes
from decisiones_ia import identity_votes, evaluation_holds, visual_identity_reviews, records
from dataset import perceptual_bands
from openverse_flickr import license_matches
from revision_local import quality_flags
from semisupervisado import original_folder_matches

ROOT = Path(sys.argv[1])
VEHICULOS = ['Toyota Vitz', 'Toyota Hiace', 'Suzuki Alto', 'Mazda Familia']
MARGIN = (1.0, 1.0)
START = {'Suzuki Swift': 1983, 'Toyota Vitz': 1999, 'Toyota Hiace': 1977, 'Suzuki Alto': 1979, 'Mazda Familia': 1964}
EXCLUDE = re.compile(r'\b(interior|dashboard|steering|engine|mechanical part|repuesto|miniature|miniatura|diecast|toy car|scale model|brochure|drawing|rendering|generated|concept|prototype)\b', re.I)
VERSION = 6
import os
from datetime import datetime

LOG = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset' / 'validacion-kilo.log'


def logline(text):
    with LOG.open('a', encoding='utf-8') as stream:
        stream.write(datetime.now().astimezone().isoformat(timespec='seconds') + ' ' + text + '\n')


inv = {}
with (ROOT / 'consolidado.csv').open(encoding='utf-8-sig', newline='') as f:
    for r in csv.DictReader(f):
        inv[r['sha256']] = r
hum = identity_votes(ROOT)
hsha = {s for _, s in hum}
eng, det = signals(ROOT)
oai = visual_identity_reviews(ROOT)
with closing(sqlite3.connect((ROOT / 'documentacion.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
    docs = {s: json.loads(v) for s, v in db.execute('SELECT sha,evidence FROM expedientes')}
res = set(evaluation_holds())
bands = {}
for s, r in inv.items():
    try:
        v = int(r.get('phash', ''), 16)
    except ValueError:
        continue
    for k in perceptual_bands(v):
        bands.setdefault(k, []).append((s, v))


def neigh(r):
    try:
        v = int(r.get('phash', ''), 16)
    except ValueError:
        return 'sin'
    for k in perceptual_bands(v):
        for o, ph in bands.get(k, []):
            if o != r['sha256'] and (ph ^ v).bit_count() <= 4:
                return o
    return None


q = sqlite3.connect(ROOT / 'calidad.sqlite', timeout=30)
targets = []
for s, r in inv.items():
    lab = r['modelo']
    if lab not in VEHICULOS or s in hsha or s in res:
        continue
    if r.get('revisada') in ('si', 'descartada'):
        continue
    if oai.get(s, {}).get('decision') == 'incorrecto':
        continue
    if not passes(scores_for(r, eng, det), MARGIN):
        continue
    if not r.get('autor') or not r.get('fuente', '').startswith('https://') or not license_matches(r.get('licencia', ''), r.get('licencia_url', '')):
        continue
    t = r.get('titulo', '').replace('_', ' ')
    fo = docs.get(s, {}).get('indice_original', {}).get('folder', '')
    ys = [int(y) for y in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)', t + ' ' + fo)]
    if ys and (any(y < 1980 for y in ys) or not any(max(1980, START[lab]) <= y <= 2026 for y in ys)):
        continue
    if not ys and lab not in START:
        continue
    if EXCLUDE.search(t) or neigh(r):
        continue
    try:
        if quality_flags(Path(r['archivo']), q):
            continue
    except (OSError, ValueError):
        continue
    if not docs.get(s, {}).get('documentos_confirmados'):
        targets.append(s)

logline(f'DOCRECUPERACION objetivos={len(targets)} por_vehiculo=' + str(dict(Counter(inv[s]['modelo'] for s in targets))))
q.close()

archived = rd.local_metadata(ROOT, set(targets))
processed = 0
confirmed = 0
with closing(sqlite3.connect(ROOT / 'documentacion.sqlite')) as db:
    db.execute('CREATE TABLE IF NOT EXISTS cache (url TEXT PRIMARY KEY, payload TEXT, retry REAL)')
    db.execute('CREATE TABLE IF NOT EXISTS hosts (host TEXT PRIMARY KEY, retry REAL)')
    db.execute('CREATE TABLE IF NOT EXISTS expedientes (sha TEXT PRIMARY KEY, signature TEXT, evidence TEXT, updated REAL)')
    for sha in targets:
        row = inv[sha]
        signature = hashlib.sha256(json.dumps([VERSION, row, None, archived.get(sha)], sort_keys=True).encode()).hexdigest()
        result = dict(sha256=sha, modelo=row['modelo'], documentos_confirmados=False,
                      grupo_propuesto='procedencia:' + row['autor'].casefold(),
                      grupo_fisico_confirmado=False, reserva=None, bloqueos=[], next_retry=time.time() + 86400)
        try:
            raw = Path(row['archivo']).read_bytes()
            result['sha_local_coincide'] = hashlib.sha256(raw).hexdigest() == sha
            result['metadatos_archivados'] = archived.get(sha, [])
            result['evidencia_archivada_compatible'] = [
                a['registro_original'] for a in archived.get(sha, [])
                if all(a.get(k) == row.get(k) for k in ('sha256', 'autor', 'licencia'))
                and license_matches(a.get('licencia', ''), a.get('licencia_url', ''))]
            archived_proof = [a for a in archived.get(sha, [])
                if a.get('sha256') == sha and a.get('autor') == row['autor']
                and a.get('licencia') == row['licencia']
                and rd.source_key(a.get('fuente', '')) == rd.source_key(row['fuente'])
                and license_matches(a.get('licencia', ''), a.get('licencia_url', ''))
                and a.get('pageid') and a.get('size') == len(raw)]
            source = urlsplit(row['fuente'])
            if archived_proof and result['sha_local_coincide']:
                result.update(documentos_confirmados=True,
                              metodo_documental='manifiesto_original_sha_tamano_y_atribucion',
                              pagina_commons=str(archived_proof[0]['pageid']),
                              registro_probatorio=archived_proof[0]['registro_original'])
            elif source.hostname == 'commons.wikimedia.org':
                title = unquote(source.path.split('/wiki/', 1)[1])
                with Image.open(__import__('io').BytesIO(raw)) as image:
                    width = image.width
                from urllib.parse import urlencode
                url = 'https://commons.wikimedia.org/w/api.php?' + urlencode(dict(
                    action='query', titles=title, prop='imageinfo', iiprop='url|sha1|extmetadata',
                    iiurlwidth=width, format='json', formatversion=2))
                payload = rd.request_json(db, url)
                if 'error' in payload:
                    result['bloqueos'].append('fuente_no_accesible')
                else:
                    page = payload['query']['pages'][0]
                    info = page.get('imageinfo', [{}])[0]
                    meta = info.get('extmetadata', {})
                    value = lambda k: meta.get(k, {}).get('value', '')
                    author = rd.clean(value('Artist'))
                    license_id = value('LicenseShortName').replace(' ', '-')
                    license_url = value('LicenseUrl')
                    digest = hashlib.sha1(raw).hexdigest()
                    expected = info.get('sha1', '')
                    match = bool(expected) and (digest == expected or int(digest, 16) == int(expected, 36))
                    result.update(pagina_commons=str(page.get('pageid', '')), autor_original=author,
                                  licencia_original=license_id, licencia_url_original=license_url,
                                  sha1_original_coincide=match)
                    result['documentos_confirmados'] = bool(match and result['sha_local_coincide']
                        and author == row['autor'] and license_id == row['licencia']
                        and license_matches(license_id, license_url) and not value('Restrictions'))
            else:
                if source.hostname in ('flickr.com', 'www.flickr.com'):
                    public = rd.flickr_document(db, row)
                    result['flickr_jsonld'] = public
                    if ('error' not in public and public.get('autor') == row['autor']
                            and license_matches(row['licencia'], public.get('licencia_url', ''))
                            and (public.get('url_publicada') == row.get('descarga') or public.get('url_descarga_en_pagina'))
                            and result['sha_local_coincide']):
                        result.update(documentos_confirmados=True,
                                      metodo_documental='flickr_jsonld_publico_url_autor_licencia_y_sha_local')
                        db.execute('INSERT OR REPLACE INTO expedientes VALUES (?,?,?,?)',
                                   (sha, signature, json.dumps(result, ensure_ascii=False), time.time()))
                        db.commit()
                        processed += 1
                        confirmed += 1
                        continue
                original = rd.openverse(db, row)
                result['openverse_original'] = original
                if 'error' not in original:
                    lid = ('CC-' + str(original.get('license')) + '-' + str(original.get('license_version'))).upper().replace('CC-CC0', 'CC0')
                    resource = rd.exact_resource(db, original.get('url', ''), raw)
                    result['cotejo_recurso'] = resource
                    result['documentos_confirmados'] = bool(resource.get('bytes_coinciden')
                        and original.get('creator') == row['autor'] and lid == row['licencia']
                        and license_matches(lid, original.get('license_url', '')))
                else:
                    result['bloqueos'].append(original['error'])
            if not result['documentos_confirmados']:
                result['bloqueos'].append('documentacion_incompleta')
        except (OSError, ValueError, KeyError, IndexError) as exc:
            result['bloqueos'].append('error_documental:' + str(exc))
        db.execute('INSERT OR REPLACE INTO expedientes VALUES (?,?,?,?)',
                   (sha, signature, json.dumps(result, ensure_ascii=False), time.time()))
        db.commit()
        processed += 1
        confirmed += bool(result['documentos_confirmados'])

logline(f'DOCRECUPERACION procesadas={processed} confirmadas={confirmed}')
print(json.dumps(dict(procesadas=processed, confirmadas=confirmed), ensure_ascii=False))