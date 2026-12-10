"""Reúne descargas, compara procedencia y detecta duplicados exactos/perceptuales."""
import argparse
import csv
import hashlib
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlsplit

import imagehash
from PIL import Image, ImageOps

from commons import FIELDS
from dataset import perceptual_bands


def main(inputs, output, cache=None, previous=None):
    with closing(sqlite3.connect(cache or ':memory:')) as db:
        db.execute('CREATE TABLE IF NOT EXISTS fingerprints (path TEXT, size INTEGER, mtime INTEGER, sha TEXT, ph TEXT, mirror TEXT, PRIMARY KEY(path,size,mtime))')
        scan(inputs,output,db,previous)


def input_rows(inputs, previous):
    preferred = {}
    if previous and previous.is_file():
        with previous.open(encoding='utf-8-sig', newline='') as source:
            preferred = {r['archivo']:i for i,r in enumerate(csv.DictReader(source)) if r['archivo']}
    retained, added = [], []
    for manifest in inputs:
        with manifest.open(encoding='utf-8-sig', newline='') as source:
            for row in csv.DictReader(source):
                if not row['archivo']:
                    continue
                path = (manifest.parent / row['archivo']).resolve()
                order = preferred.get(str(path))
                if order is None:
                    added.append((row,path))
                else:
                    retained.append((order,row,path))
    yield from ((row,path) for _,row,path in sorted(retained,key=lambda item:item[0]))
    yield from added


def scan(inputs, output, db, previous=None):
    rows, hashes, sources = [], set(), set()
    stats = Counter()
    index=defaultdict(list)
    computed=0
    for row,path in input_rows(inputs,previous):
        url=urlsplit(row['fuente']); source=(url.hostname,unquote(url.path).rstrip('/').replace(' ', '_'))
        try:
            stat=path.stat(); key=(str(path),stat.st_size,stat.st_mtime_ns)
            cached=db.execute('SELECT sha,ph,mirror FROM fingerprints WHERE path=? AND size=? AND mtime=?',key).fetchone()
            if cached is None:
                digest=hashlib.sha256(path.read_bytes()).hexdigest()
                with Image.open(path) as original:
                    image=ImageOps.exif_transpose(original).convert('RGB')
                    cached=(digest,str(imagehash.phash(image)),str(imagehash.phash(ImageOps.mirror(image))))
                db.execute('INSERT OR REPLACE INTO fingerprints VALUES (?,?,?,?,?,?)',(*key,*cached)); db.commit()
                computed+=1
                if computed%128==0:
                    print(f'Huellas nuevas guardadas: {computed}',flush=True)
            digest,ph,mirror=cached; ph,mirror=int(ph,16),int(mirror,16)
        except (OSError,ValueError,Image.DecompressionBombError) as err:
            stats[(row['modelo'],'ilegible')]+=1; print('Archivo omitido:',path,err); continue
        ids={i for b in (*perceptual_bands(ph),*perceptual_bands(mirror)) for i in index[b]}
        near=[rows[i][1] for i in ids if min((ph^rows[i][0]).bit_count(),(mirror^rows[i][0]).bit_count())<=5]
        if source in sources or digest in hashes or near:
            stats[(row['modelo'],'duplicada')] += 1
            if any(p['modelo'] != row['modelo'] for p in near):
                print('Revisar conflicto de etiqueta:', row['fuente'])
            continue
        hashes.add(digest); sources.add(source)
        row.update(archivo=str(path), revisada='no', sha256=digest, phash=f'{ph:016x}')
        for band in perceptual_bands(ph): index[band].append(len(rows))
        rows.append((ph,row)); stats[(row['modelo'],'única')] += 1
    with output.open('x',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,FIELDS,extrasaction='ignore'); writer.writeheader()
        writer.writerows(r for _,r in rows)
    for (model,status),count in sorted(stats.items()):
        print(f'{model} · {status}: {count}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('inputs', nargs='+', type=Path)
    parser.add_argument('--cache',type=Path)
    parser.add_argument('--anterior',type=Path,help='Prioriza representantes del consolidado anterior.')
    args = parser.parse_args()
    main(args.inputs,args.output,args.cache,args.anterior)
