"""Diagnostico de Kilo: cuantifica candidatos pendientes por vehiculo y filtro.

Solo lectura. No escribe decisiones ni toca reservas.
"""
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from calibrar_aceptacion import signals, scores_for, passes
from decisiones_ia import identity_votes, evaluation_holds, visual_identity_reviews
from dataset import perceptual_bands
from openverse_flickr import license_matches
from revision_local import quality_flags

ROOT = Path(sys.argv[1])
VEHICULOS = ['Toyota Vitz', 'Suzuki Swift', 'Toyota Hiace', 'Suzuki Alto', 'Mazda Familia']
MARGIN = (1.0, 1.0)
START = {'Suzuki Swift': 1983, 'Toyota Vitz': 1999, 'Toyota Hiace': 1977, 'Suzuki Alto': 1979, 'Mazda Familia': 1964}
EXCLUDE = re.compile(r'\b(interior|dashboard|steering|engine|mechanical part|repuesto|miniature|miniatura|diecast|toy car|scale model|brochure|drawing|rendering|generated|concept|prototype)\b', re.I)

inventory = {}
with (ROOT / 'consolidado.csv').open(encoding='utf-8-sig', newline='') as stream:
    import csv
    for row in csv.DictReader(stream):
        inventory[row['sha256']] = row

humans = identity_votes(ROOT)
human_sha = {sha for _, sha in humans}
engines, detector = signals(ROOT)
original_ai = visual_identity_reviews(ROOT)
with closing(sqlite3.connect((ROOT / 'documentacion.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
    docs = {sha: json.loads(value) for sha, value in db.execute('SELECT sha,evidence FROM expedientes')}

reserved = set(evaluation_holds())

bands = defaultdict(list)
for sha, row in inventory.items():
    try:
        value = int(row.get('phash', ''), 16)
    except ValueError:
        continue
    for key in perceptual_bands(value):
        bands[key].append((sha, value))


def neighbor(row):
    try:
        value = int(row.get('phash', ''), 16)
    except ValueError:
        return 'sin_phash'
    for key in perceptual_bands(value):
        for other, ph in bands[key]:
            if other != row['sha256'] and (ph ^ value).bit_count() <= 4:
                return other
    return None


quality = sqlite3.connect(ROOT / 'calidad.sqlite', timeout=30)

for label in VEHICULOS:
    reasons = Counter()
    total = 0
    pass_all = 0
    for sha, row in inventory.items():
        if row['modelo'] != label:
            continue
        if sha in human_sha or sha in reserved:
            continue
        if row.get('revisada') in ('si', 'descartada'):
            continue
        if original_ai.get(sha, {}).get('decision') == 'incorrecto':
            continue
        total += 1
        doc = docs.get(sha, {})
        score = scores_for(row, engines, detector)
        if not passes(score, MARGIN):
            reasons['consenso_o_margen'] += 1
        if not doc.get('documentos_confirmados'):
            reasons['documentacion'] += 1
        if not row.get('autor') or not row.get('fuente', '').startswith('https://') or not license_matches(row.get('licencia', ''), row.get('licencia_url', '')):
            reasons['licencia_autor_procedencia'] += 1
        text = row.get('titulo', '').replace('_', ' ')
        folder = doc.get('indice_original', {}).get('folder', '')
        years = [int(y) for y in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)', text + ' ' + folder)]
        if not years and label not in START:
            reasons['anio_sin_evidencia'] += 1
        if years and (any(y < 1980 for y in years) or not any(max(1980, START.get(label, 1980)) <= y <= 2026 for y in years)):
            reasons['anio_fuera_rango'] += 1
        if EXCLUDE.search(text):
            reasons['titulo_excluye'] += 1
        if neighbor(row):
            reasons['posible_duplicado'] += 1
        try:
            path = Path(row['archivo'])
            flags = quality_flags(path, quality)
            if flags:
                reasons['calidad:' + ','.join(flags)] += 1
        except (OSError, ValueError):
            reasons['archivo_no_disponible'] += 1
        # Cuenta aprobables por la regla completa
        ok = (passes(score, MARGIN) and doc.get('documentos_confirmados')
              and row.get('autor') and row.get('fuente', '').startswith('https://')
              and license_matches(row.get('licencia', ''), row.get('licencia_url', ''))
              and not EXCLUDE.search(text) and not neighbor(row))
        if ok:
            pass_all += 1
    print(json.dumps(dict(vehiculo=label, total_pendientes=total,
                          aprobables_regla_completa=pass_all,
                          filtros=dict(reasons)), ensure_ascii=False))

quality.close()