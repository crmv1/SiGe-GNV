"""Propone originales para revisión independiente; no aprueba ni altera SQLite."""
import argparse
import csv
import hashlib
import io
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote


def source(row):
    return unquote(row.get('fuente','')).rstrip('/').casefold()


def author(row):
    if 'data.mendeley.com/' in source(row):
        return 'coleccion-mendeley:'+row['modelo']
    return row.get('autor','').strip().casefold().split(' from ',1)[0]


def run(root,cut):
    selected=json.loads((cut/'seleccion.json').read_bytes())['modelos']
    prior=[]
    paths=[root/'particiones.json',*root.glob('dataset_entreno*/splits.json'),
        *(root/'experimentos').glob('**/splits.json'),
        *(root/'experimentos-semisupervisados').glob('*/*/splits.json'),cut/'splits.json']
    signatures={}
    for path in paths:
        raw=path.read_bytes()
        signatures[str(path)]=hashlib.sha256(raw).hexdigest()
        data=json.loads(raw)
        # Exclude even prior val/test: these are new prospective review candidates.
        prior.extend(r for part in ('train','val','test') for r in data.get(part,[]))
    for path in root.glob('manifiesto_entrenamiento*.csv'):
        raw=path.read_bytes()
        signatures[str(path)]=hashlib.sha256(raw).hexdigest()
        prior.extend(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
    shas={r.get('sha256') for r in prior}
    authors={author(r) for r in prior if author(r)}
    sources={source(r) for r in prior}
    counts=Counter()
    group_counts=Counter()
    proposed=[]
    with closing(sqlite3.connect((root/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as stream:
            for row in csv.DictReader(stream):
                label,sha=row['modelo'],row['sha256']
                if label not in selected or counts[label]>=30 or sha in shas:
                    continue
                creator=author(row)
                if not creator or creator in authors or source(row) in sources or group_counts[(label,creator)]>=2:
                    continue
                result=db.execute('SELECT evidence FROM expedientes WHERE sha=?',(sha,)).fetchone()
                if not result or not json.loads(result[0]).get('documentos_confirmados'):
                    continue
                try:
                    with Path(row['archivo']).open('rb') as image:
                        if hashlib.file_digest(image,'sha256').hexdigest()!=sha:
                            continue
                except OSError:
                    continue
                counts[label]+=1
                group_counts[(label,creator)]+=1
                shas.add(sha)
                proposed.append(dict(row,estado='reservada_pendiente_revision_visual',
                    grupo_conservador='procedencia:'+creator,
                    evidencia='SHA local coincide; expediente documental; autor/fuente/SHA ausentes de manifiestos previos examinados. Identidad física y etiqueta pendientes.'))
    target=cut/'reserva-nueva-pendiente.json'
    target.write_text(json.dumps(dict(publicable=False,aprobaciones=0,por_modelo=dict(counts),fotos=proposed,
        manifiestos_excluidos=signatures,
        instruccion='Kilo/OpenCode: reservar estos SHA y procedencias fuera de entrenamiento; revisar visualmente y confirmar grupos físicos antes de fijar val/test. No confundir ausencia de autor conocido con prueba de identidad física distinta.'),ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(dict(reservadas=len(proposed),por_modelo=dict(counts)),ensure_ascii=True))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('corte',type=Path)
    args=parser.parse_args()
    run(args.datos,args.corte)
