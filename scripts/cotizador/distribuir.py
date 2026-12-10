"""Reserva originales para Colab/Kaggle y reintegra exclusivamente señales."""
import argparse
import csv
import hashlib
import json
import msvcrt
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np

from clip_preliminar import NEGATIVES, REV
from commons import FIELDS
from dataset import LABELS, LICENSES
from openverse_flickr import license_matches

VERSIONS={'clip':REV,'siglip':'7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed'}
DIMENSIONS={'clip':512,'siglip':768}
ENGINE_SCHEMA=('CREATE TABLE IF NOT EXISTS triage (key TEXT PRIMARY KEY, archivo TEXT, modelo TEXT, sugerencia TEXT, score REAL, top TEXT)',
               'CREATE TABLE IF NOT EXISTS vectores (key TEXT PRIMARY KEY, vector BLOB NOT NULL)')


def snapshot(path, value):
    staged=path.with_suffix('.tmp')
    staged.write_text(value,encoding='utf8')
    staged.replace(path)


def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)


def read_rows(root):
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as source:
        return {(row['sha256'],row['modelo']):row for row in csv.DictReader(source)}


def assigned(root):
    return {sha for path in (root/'lotes-remotos').glob('*.json')
            for sha,_ in json.loads(path.read_text(encoding='utf8'))}


def already_processed(root):
    sets=[]
    for motor in VERSIONS:
        path=root/f'{motor}.sqlite'
        if not path.is_file():
            return set()
        with closing(ro(path)) as db:
            sets.append({key.split(':')[1] for key, in db.execute('SELECT key FROM triage INNER JOIN vectores USING (key)')
                         if key.startswith(VERSIONS[motor]+':')})
    path=root/'deteccion.sqlite'
    if not path.is_file():
        return set()
    with closing(ro(path)) as db:
        sets.append({sha for sha, in db.execute('SELECT sha FROM deteccion')})
    return set.intersection(*sets)


def export(root, batch, target, limit):
    workers=root/'lotes-remotos'
    workers.mkdir(exist_ok=True)
    descriptor=workers/f'{batch}.json'
    if descriptor.exists() or descriptor.with_suffix('.cerrado').exists() or target.exists():
        raise ValueError('La reserva y el destino deben ser nuevos.')
    unavailable=assigned(root)|already_processed(root)
    target.mkdir(parents=True)
    dataset=target/'dataset'
    dataset.mkdir()
    items=[]
    with (dataset/'consolidado.csv').open('w',encoding='utf8',newline='') as dest:
        writer=csv.DictWriter(dest,FIELDS,extrasaction='ignore')
        writer.writeheader()
        for (sha,label),row in read_rows(root).items():
            if (sha in unavailable or label not in LABELS or row.get('revisada')!='no'
                or not re.fullmatch('[0-9a-f]{64}',sha) or not row['autor']
                or row['licencia'] not in LICENSES or not license_matches(row['licencia'],row['licencia_url'])):
                continue
            path=Path(row['archivo']).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                continue
            payload=path.read_bytes()
            if hashlib.sha256(payload).hexdigest()!=sha:
                continue
            relative=Path('fotos')/(sha+path.suffix)
            (dataset/relative).parent.mkdir(exist_ok=True)
            (dataset/relative).write_bytes(payload)
            writer.writerow(dict(row,archivo=relative.as_posix()))
            items.append([sha,label])
            unavailable.add(sha)
            if len(items)==limit:
                break
    if not items:
        raise ValueError('No hay candidatas elegibles sin reservar.')
    model_weights=root/'fuentes/ssdlite320_mobilenet_v3_large_coco-a79551df.pth'
    if model_weights.is_file():
        shutil.copyfile(model_weights,dataset/model_weights.name)
    code=target/'scripts/cotizador'
    code.mkdir(parents=True)
    for name in ('clip_preliminar','detectar_vehiculos','dataset','revision_local','train','entrenar_cuda','recursos','commons','openverse_flickr'):
        shutil.copyfile(Path(__file__).with_name(f'{name}.py'),code/f'{name}.py')
    for motor,revision in VERSIONS.items():
        source=root/f'{motor}.sqlite'
        if source.is_file():
            with closing(ro(source)) as old, closing(sqlite3.connect(dataset/source.name)) as seed, seed:
                for statement in ENGINE_SCHEMA:
                    seed.execute(statement)
                for sha,label in items:
                    key=f'{revision}:{sha}:{label}'
                    record=old.execute('SELECT sugerencia,score,top,vector FROM triage JOIN vectores USING (key) WHERE key=?',(key,)).fetchone()
                    if record:
                        seed.execute('INSERT INTO triage VALUES (?,?,?,?,?,?)',(key,'',label,*record[:3]))
                        seed.execute('INSERT INTO vectores VALUES (?,?)',(key,record[3]))
    source=root/'deteccion.sqlite'
    if source.is_file():
        with closing(ro(source)) as old, closing(sqlite3.connect(dataset/source.name)) as seed, seed:
            seed.execute('CREATE TABLE deteccion (sha TEXT PRIMARY KEY, vehiculos INTEGER NOT NULL)')
            for sha,_ in items:
                record=old.execute('SELECT vehiculos FROM deteccion WHERE sha=?',(sha,)).fetchone()
                if record:
                    seed.execute('INSERT INTO deteccion VALUES (?,?)',(sha,record[0]))
    snapshot(descriptor,json.dumps(items))
    print(f'{batch}: {len(items)} candidatas reservadas. Adjunta la carpeta en privado.')


def merge(root, batch, results=None):
    descriptor=root/'lotes-remotos'/f'{batch}.json'
    items=json.loads(descriptor.read_text(encoding='utf8'))
    rows=read_rows(root)
    current=[(sha,label) for sha,label in items if (sha,label) in rows]
    allowed={*LABELS,*NEGATIVES}
    if results:
        for motor,revision in VERSIONS.items():
            path=results/f'{motor}.sqlite'
            if not path.is_file():
                continue
            with closing(ro(path)) as remote, closing(sqlite3.connect(root/path.name)) as local, local:
                for statement in ENGINE_SCHEMA:
                    local.execute(statement)
                for sha,label in current:
                    key=f'{revision}:{sha}:{label}'
                    record=remote.execute('SELECT sugerencia,score,top,vector FROM triage JOIN vectores USING (key) WHERE key=?',(key,)).fetchone()
                    if record is None:
                        continue
                    guess,score,top,vector=record
                    ranking=json.loads(top) if isinstance(top,str) and len(top)<=4096 else None
                    valid_ranking=(isinstance(ranking,list) and len(ranking)==3 and all(
                        isinstance(item,list) and len(item)==2 and isinstance(item[0],str) and item[0] in allowed
                        and isinstance(item[1],(int,float)) and np.isfinite(item[1]) for item in ranking))
                    if (not isinstance(vector,bytes) or len(vector)!=4*DIMENSIONS[motor]
                        or not np.isfinite(np.frombuffer(vector,dtype='<f4')).all()
                        or not isinstance(score,(int,float)) or not np.isfinite(score)
                        or not valid_ranking or guess!=ranking[0][0]):
                        raise ValueError(f'Señal inválida: {motor}, {sha}')
                    local.execute('INSERT OR IGNORE INTO triage VALUES (?,?,?,?,?,?)',
                                  (key,rows[sha,label]['archivo'],label,guess,score,top))
                    local.execute('INSERT OR IGNORE INTO vectores VALUES (?,?)',(key,vector))
        path=results/'deteccion.sqlite'
        if path.is_file():
            with closing(ro(path)) as remote, closing(sqlite3.connect(root/path.name)) as local, local:
                local.execute('CREATE TABLE IF NOT EXISTS deteccion (sha TEXT PRIMARY KEY, vehiculos INTEGER NOT NULL)')
                for sha,_ in current:
                    result=remote.execute('SELECT vehiculos FROM deteccion WHERE sha=?',(sha,)).fetchone()
                    if result is not None and isinstance(result[0],int) and -1<=result[0]<=300:
                        local.execute('INSERT OR IGNORE INTO deteccion VALUES (?,?)',(sha,result[0]))
    descriptor.replace(descriptor.with_suffix('.cerrado'))
    print(f'{batch}: reserva cerrada. Los resultados faltantes vuelven a la cola local.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    actions=parser.add_subparsers(dest='action',required=True)
    exp=actions.add_parser('exportar')
    exp.add_argument('lote')
    exp.add_argument('salida',type=Path)
    exp.add_argument('--limite',type=int,default=128,choices=range(1,513))
    imp=actions.add_parser('importar')
    imp.add_argument('lote')
    imp.add_argument('resultados',type=Path)
    release=actions.add_parser('liberar')
    release.add_argument('lote')
    args=parser.parse_args()
    if not re.fullmatch('[a-z0-9][a-z0-9-]{0,63}',args.lote):
        parser.error('Usa un identificador como colab-01 o kaggle-01.')
    root=args.datos.resolve()
    with (root/'ciclo.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            parser.exit(2,'El ciclo está activo. Repite al finalizar la vuelta.\n')
        if args.action=='exportar':
            export(root,args.lote,args.salida,args.limite)
        else:
            merge(root,args.lote,getattr(args,'resultados',None))
