"""Mide una regla fija en referencias reservadas. Solo lee el dataset."""
import argparse
import csv
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from scipy.stats import beta


def query(root, name, sql):
    with closing(sqlite3.connect((root/f'{name}.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        return list(db.execute(sql))


def run(root):
    manifest=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/referencias-experimentales.csv'
    with manifest.open(encoding='utf-8-sig',newline='') as stream:
        refs=[row for row in csv.DictReader(stream) if row['particion']=='test'
              and (row.get('distancia_fuente_phash') or row.get('sha1_igual_original')=='True')]
    engines=[]
    for name in ('clip','siglip'):
        predictions={}
        for key,label,guess in query(root,name,'SELECT key,modelo,sugerencia FROM triage ORDER BY rowid'):
            _,sha,_=key.split(':',2)
            predictions[sha,label]=guess
        engines.append(predictions)
    detector=dict(query(root,'deteccion','SELECT sha,vehiculos FROM deteccion'))
    results=Counter()
    for row in refs:
        sha,label=row['sha256'],row['modelo']
        scores=[engine.get((sha,label)) for engine in engines]
        results[label,'total']+=1
        if all(scores) and sha in detector:
            results[label,'completas']+=1
        if scores==[label,label] and detector.get(sha)==1:
            results[label,'recuperadas']+=1
    labels=sorted({row['modelo'] for row in refs})
    historical=json.loads((root/'particiones.json').read_bytes())
    negatives=[row for row in historical['test'] if row['modelo']=='__desconocido__']
    neg_complete=neg_consensus=0
    for row in negatives:
        sha=row.get('sha256')
        # A unknown reference receives a class only if both engines have an unambiguous common prediction.
        opinions=[{guess for (key,_),guess in engine.items() if key==sha} for engine in engines]
        if sha in detector and all(len(value)==1 for value in opinions):
            neg_complete+=1
            if opinions[0]==opinions[1] and next(iter(opinions[0])) in labels and detector[sha]==1:
                neg_consensus+=1
    print(json.dumps(dict(
        regla='Coincidencia exacta de motores y un vehículo. Diagnóstico, sin escrituras.',
        por_clase={label:{key:results[label,key] for key in ('total','completas','recuperadas')} for label in labels},
        fuentes=dict(Counter(urlsplit(row['fuente']).hostname for row in refs)),
        desconocidos=dict(total=len(negatives),completos=neg_complete,falsas_coincidencias=neg_consensus),
        precision_aceptaciones=None,
        limite_unilateral_perfecto_60=float(beta.ppf(.05,60,1))),
        indent=2,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    run(parser.parse_args().datos.resolve())
