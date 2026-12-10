"""Clasifica lotes con señales persistidas, sin promocionar pseudoetiquetas."""
import argparse
import json
import msvcrt
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from calibrar_aceptacion import scores_for, signals
from dataset import LICENSES
from decisiones_ia import evaluation_holds, exclusions, individual_acceptances, records
from openverse_flickr import license_matches

PRIORITY = {'Hyundai Accent', 'Nissan Bluebird', 'Toyota Starlet', 'Suzuki Swift'}


def run(root, limit):
    with (root/'clasificacion-lotes.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        return classify(root, limit)


def classify(root, limit):
    started = time.monotonic()
    inventory = records(root/'consolidado.csv')
    audit = {r['sha256']: r for r in records(root/'decisiones-individuales-kilo.csv')}
    provisional = {r['sha256'] for r in records(root/'experimentos-semisupervisados/provisionales.csv')}
    verified = individual_acceptances(inventory, root)
    exclusions_ai = exclusions()
    reserved = evaluation_holds()
    if (root/'reservadas.txt').is_file():
        reserved.update((root/'reservadas.txt').read_text(encoding='utf-8-sig').split())
    engines, detector = signals(root)
    with closing(sqlite3.connect(root/'clasificacion-lotes.sqlite', timeout=1)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS clasificacion (
            sha TEXT PRIMARY KEY, modelo TEXT, fuente TEXT, estado TEXT, motivos TEXT, momento REAL)''')
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        known = {sha for sha, in db.execute('SELECT sha FROM clasificacion')}
        backlog = []
        for row in inventory:
            sha = row.get('sha256')
            if not sha or sha in known:
                continue
            known.add(sha)
            score = scores_for(row, engines, detector)
            source = urlsplit(row['fuente']).hostname or ''
            quality = audit.get(sha, {})
            rank = (sha in verified or row.get('revisada') == 'si', score is not None,
                    source in ('commons.wikimedia.org', 'data.mendeley.com'),
                    quality.get('source_reliable') == 'True', row['modelo'] in PRIORITY)
            backlog.append((rank, row, source, score, quality))
        backlog.sort(key=lambda item: item[0], reverse=True)
        counts = Counter()
        for offset in range(0, min(limit, len(backlog)), 500):
            for index, (_, row, source, score, quality) in enumerate(backlog[offset:min(limit, offset+500)], 1):
                sha, model = row['sha256'], row['modelo']
                reasons = []
                if row.get('revisada') == 'descartada' or (model, sha) in exclusions_ai:
                    state = 'descartada'
                    reasons.append(exclusions_ai.get((model, sha), 'descarte existente'))
                elif sha in reserved:
                    state = 'dudosa'
                    reasons.append('reservada para calibración o evaluación')
                elif sha in verified or row.get('revisada') == 'si':
                    state = 'verificada'
                else:
                    if score is None:
                        reasons.append('sin consenso y detección única')
                    if quality.get('sha_match') != 'True':
                        reasons.append('integridad sin comprobación técnica')
                    if (quality.get('license_valid') != 'True' or row['licencia'] not in LICENSES
                            or not license_matches(row['licencia'], row.get('licencia_url', ''))):
                        reasons.append('licencia sin corroborar')
                    if quality.get('source_reliable') != 'True' or not row.get('autor'):
                        reasons.append('procedencia o atribución sin corroborar')
                    if not re.fullmatch(r'[a-fA-F0-9]{16}', row.get('phash', '')) or any(
                            quality.get(key) == 'True' for key in
                            ('is_duplicate', 'is_sha_duplicate', 'is_phash_duplicate')):
                        reasons.append('pHash ausente o similitud pendiente')
                    quality_ok = not reasons
                    if not row.get('generacion'):
                        reasons.append('generación sin confirmar')
                    reasons.append('grupo físico y etiqueta original requieren evidencia para aceptación')
                    state = 'provisional_ia' if quality_ok and sha in provisional else 'dudosa'
                db.execute('INSERT OR IGNORE INTO clasificacion VALUES (?,?,?,?,?,?)',
                           (sha, model, source, state, json.dumps(reasons, ensure_ascii=False), time.time()))
                counts[state] += 1
                if index % 100 == 0:
                    db.commit()
                    print(f'Checkpoint: {sum(counts.values())}', flush=True)
                    db.execute('BEGIN IMMEDIATE')
        elapsed = time.monotonic() - started
        return dict(procesadas=sum(counts.values()), estados=dict(counts), segundos=elapsed,
                    procesadas_por_hora=3600*sum(counts.values())/elapsed,
                    aprobaciones_nuevas=0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos', type=Path)
    parser.add_argument('--limite', type=int, default=4000, choices=range(1, 4001), metavar='1–4000')
    args = parser.parse_args()
    print(json.dumps(run(args.datos.resolve(), args.limite), ensure_ascii=False))
