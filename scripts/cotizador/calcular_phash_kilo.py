"""Calcula pHash faltantes para los vehiculos de Kilo y actualiza consolidado.csv.

Solo CPU. Actualizacion atomica con copia de seguridad. Checkpoint por lote.
No decide identidad; solo completa la huella perceptual derivada.
"""
import csv
import hashlib
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import imagehash
from PIL import Image

ROOT = Path(sys.argv[1])
VEHICULOS = ['Toyota Vitz', 'Suzuki Swift', 'Toyota Hiace', 'Suzuki Alto', 'Mazda Familia']
LOG = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset' / 'validacion-kilo.log'
CSV = ROOT / 'consolidado.csv'
LOTE = 200


def logline(text):
    with LOG.open('a', encoding='utf-8') as stream:
        stream.write(datetime.now().astimezone().isoformat(timespec='seconds') + ' ' + text + '\n')


def valid(p):
    return len(p) == 16 and all(c in '0123456789abcdefABCDEF' for c in p)


with CSV.open(encoding='utf-8-sig', newline='') as stream:
    reader = csv.DictReader(stream)
    fields = reader.fieldnames
    rows = list(reader)

targets = [r for r in rows if r['modelo'] in VEHICULOS and not valid(r.get('phash', '').strip())]
logline(f'PHASH objetivos={len(targets)} por_vehiculo=' + str(
    {v: sum(1 for r in targets if r['modelo'] == v) for v in VEHICULOS}))

computed = 0
failed = 0
started = time.time()
for i, r in enumerate(targets, 1):
    try:
        with Image.open(r['archivo']) as im:
            r['phash'] = str(imagehash.phash(im))
        computed += 1
    except Exception as exc:
        failed += 1
        r['phash'] = r.get('phash', '')
    if i % LOTE == 0:
        logline(json.dumps(dict(lote=i // LOTE, procesadas=i, total=len(targets),
            calculadas=computed, fallidas=failed), ensure_ascii=False))

# Escritura atomica con respaldo, preservando el resto de columnas.
backup = CSV.with_suffix('.csv.backup-kilo-phash')
shutil.copy2(CSV, backup)
tmp = CSV.with_suffix('.csv.tmp-kilo')
with tmp.open('w', encoding='utf-8-sig', newline='') as stream:
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
tmp.replace(CSV)

logline(f'PHASH calculadas={computed} fallidas={failed} segundos={round(time.time()-started,1)} respaldo={backup.name}')
print(json.dumps(dict(calculadas=computed, fallidas=failed), ensure_ascii=False))