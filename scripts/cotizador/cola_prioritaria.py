"""Prepara lotes de revisión humana a partir de la auditoría y ambos clasificadores."""
import argparse
import csv
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from dataset import LABELS
from calibracion import evaluate
from decisiones_ia import exclusions
from grupos_pares import read as pair_votes, resolve as resolve_pairs
from panel_local import historical_decisions


def prepare(root, output, index=None):
    historical = historical_decisions(root)
    rejected_ai=exclusions()
    decisions = {}
    duplicates=set()
    database = root / 'decisiones.sqlite'
    if database.is_file():
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
            decisions = {(model,sha):(decision,group) for model,sha,decision,group in
                         db.execute('SELECT modelo,sha,decision,grupo FROM decisiones')}
            _,duplicates,_=resolve_pairs(pair_votes(db))
    detections = {}
    detector = root/'deteccion.sqlite'
    if detector.is_file():
        with closing(sqlite3.connect(detector.as_uri() + '?mode=ro', uri=True)) as db:
            detections = dict(db.execute('SELECT sha,vehiculos FROM deteccion'))
    if output:
        output.mkdir(parents=True, exist_ok=False)
    report = []
    batches = {}
    signals = {}
    recovery = {label: [] for label in LABELS}
    sample = {}
    previous=json.loads(index.read_text(encoding='utf8')) if index and index.is_file() else {}
    frozen=previous.get('muestra_fijada',{})
    sample_sources={}
    for label in LABELS:
        stem = label.replace(' ', '_')
        audit = root / 'revision' / f'{stem}.csv'
        if not audit.is_file():
            continue
        with audit.open(encoding='utf-8-sig', newline='') as source:
            rows = [
                row for row in csv.DictReader(source)
                if row['revisada'] not in ('si', 'descartada')
                and (label,row['sha256']) not in rejected_ai
                and row['sha256'] not in duplicates
                and (label, row['sha256']) not in decisions
                and (label, row['fuente'].rstrip('/')) not in historical
            ]
        candidates = []
        corroborated = []
        processed = 0
        recoverable = 0
        signals[label] = {}
        for row in rows:
            tops = [json.loads(row[field] or '[]') for field in ('clip_top', 'siglip_top')]
            count = detections.get(row['sha256'])
            margins=[round(top[0][1]-top[1][1],2) if len(top)>1 else None for top in tops]
            processed += int(count is not None and all(tops))
            if row['preauditoria'] == 'pendiente' and count in (None,1) and all(top and top[0][0] == label for top in tops):
                candidates.append(row)
                signals[label][row['sha256']] = ['alta', '']
                if count == 1:
                    corroborated.append(row['sha256'])
            else:
                notes = row['observaciones']
                if count in (0,-1) or (count is not None and count > 1):
                    notes = '; '.join(filter(None,(notes, 'Detector: archivo ilegible' if count == -1 else f'Detector: {count} vehículos')))
                category = 'licencia' if 'licencia' in notes or 'procedencia' in notes else (
                    'etiqueta' if 'otra etiqueta' in notes or 'otro modelo' in notes else 'manual')
                if (category == 'etiqueta' and count in (None,1) and all(tops)
                        and tops[0][0][0] == tops[1][0][0] and tops[0][0][0] in LABELS
                        and tops[0][0][0] != label):
                    category = 'alternativa'
                    target = tops[0][0][0]
                    notes = '; '.join(filter(None,(f'Ambos motores sugieren {target}',notes)))
                    recovery[target].append({'origen': label, 'sha': row['sha256']})
                    recoverable += 1
                signals[label][row['sha256']] = [category, notes]
            signals[label][row['sha256']].append(margins)
        categories=Counter(signal[0] for signal in signals[label].values())
        source_counts=Counter(urlsplit(row['fuente']).hostname or 'local' for row in candidates)
        report.append({'modelo': label, 'pendientes': len(rows), 'prioritarias': len(candidates),
                       'categorias':dict(categories),
                       'fuentes_prioritarias':dict(source_counts),
                       'etiqueta_alternativa': recoverable, 'procesadas_pendientes': processed,
                       'senal_completa': len(corroborated)})
        if label not in frozen and len(corroborated)>=60:
            frozen[label]=sorted(corroborated,key=lambda sha:hashlib.sha256(f'calibracion-v1:{sha}'.encode()).digest())[:60]
        sample[label]=frozen.get(label,sorted(corroborated,key=lambda sha:hashlib.sha256(f'calibracion-v1:{sha}'.encode()).digest())[:60])
        fixed=frozen.get(label,[])
        votes={sha:decisions[label,sha] for sha in fixed if (label,sha) in decisions}
        result=evaluate(fixed,votes)
        frozen_sources={row['sha256']:urlsplit(row['fuente']).hostname or 'local'
                        for row in rows if row['sha256'] in fixed}
        # Reuse the original audit for voted rows, which have left the pending queue.
        original=previous.get('fuentes_muestra',{}).get(label,{})
        frozen_sources={**original,**frozen_sources}
        report[-1].update(muestra_fijada=result['total'],muestra_revisada=result['revisadas'],
                          muestra_fuentes=dict(Counter(frozen_sources.values())),
                          muestra_confirmada=result['correctas'],
                          muestra_grupos_confirmados=len({group for _,group in votes.values() if group}),
                          muestra_limite_inferior_95=result['inferior'],muestra_estado=result['estado'])
        sample_sources[label]=frozen_sources
        if candidates:
            batches[stem] = candidates
    report.sort(key=lambda row: (-row['prioritarias'], row['modelo']))
    if output:
        for stem, candidates in batches.items():
            with (output / f'{stem}.csv').open('w', encoding='utf-8-sig', newline='') as target:
                writer = csv.DictWriter(target, fieldnames=list(candidates[0]))
                writer.writeheader()
                writer.writerows(candidates)
        (output / 'resumen.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    if index:
        staged = index.with_suffix('.tmp')
        staged.write_text(json.dumps({'resumen': report, 'senales': signals, 'recuperacion': recovery,
                                     'muestra_calibracion': sample,'muestra_fijada':frozen,
                                     'fuentes_muestra':sample_sources}, ensure_ascii=False), encoding='utf8')
        staged.replace(index)
    print(json.dumps(report[:8], ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos', type=Path)
    parser.add_argument('salida', type=Path, nargs='?')
    parser.add_argument('--indice', type=Path)
    args = parser.parse_args()
    if not (args.salida or args.indice):
        parser.error('Indica una salida o --indice')
    prepare(args.datos.resolve(), args.salida, args.indice)
