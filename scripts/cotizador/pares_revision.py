"""Prioriza pares de fotos para cotejo humano de duplicados e identidad física."""
import argparse
import csv
import json
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

os.environ.setdefault('OPENBLAS_NUM_THREADS','2')
import numpy as np
from recursos import local_resources


def embeddings(root, engine, keys):
    result={}
    with closing(sqlite3.connect((root/f'{engine}.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        for key,blob in db.execute('SELECT key,vector FROM vectores ORDER BY rowid'):
            _,sha,label=key.split(':',2)
            if (label,sha) in keys:
                result[label,sha]=np.frombuffer(blob,dtype='<f4')
    return result


def publish(root):
    target=root/'pares-revision.json'
    checkpoints=[root/name for name in ('consolidado.csv','clip.sqlite','siglip.sqlite')]
    if not all(path.is_file() for path in checkpoints):
        return
    # El CSV se reescribe en cada ciclo. Su contenido permite omitir cortes idénticos.
    import hashlib
    key=[hashlib.sha256(checkpoints[0].read_bytes()).hexdigest(),
         *(path.stat().st_mtime_ns for path in checkpoints[1:])]
    if target.is_file() and json.loads(target.read_bytes()).get('checkpoint')==key:
        return
    available=local_resources(root)['ram_libre']
    if available is not None and available<1024**3:
        print('Pares aplazados: menos de 1 GiB libre. Se conserva el último corte.',flush=True)
        return
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as stream:
        rows={(r['modelo'],r['sha256']):r for r in csv.DictReader(stream)}
    clip=embeddings(root,'clip',rows)
    siglip=embeddings(root,'siglip',rows)
    classes=defaultdict(list)
    for key in clip:
        if key in siglip:
            classes[key[0]].append(key)
    output={}
    for label,keys in classes.items():
        first=np.stack([clip[key] for key in keys])
        second=np.stack([siglip[key] for key in keys])
        pairs=[]
        for offset in range(0,len(keys),32):
            score_a=first[offset:offset+32]@first.T
            score_b=second[offset:offset+32]@second.T
            for i,(a,b) in enumerate(zip(score_a,score_b),offset):
                common=np.minimum(a,b)
                common[:i+1]=-1
                best=int(common.argmax())
                if common[best]<.88:
                    continue
                left,right=keys[i],keys[best]
                sha_a,sha_b=left[1],right[1]
                try:
                    distance=(int(rows[left]['phash'],16)^int(rows[right]['phash'],16)).bit_count()
                except ValueError:
                    distance=None
                pairs.append(dict(a=sha_a,b=sha_b,clip=round(float(a[best]),4),siglip=round(float(b[best]),4),
                                  distancia_phash=distance,autor_coincide=rows[left]['autor']==rows[right]['autor']))
        pairs.sort(key=lambda pair:min(pair['clip'],pair['siglip']),reverse=True)
        output[label]=pairs[:100]
    temporary=target.with_suffix('.tmp')
    temporary.write_text(json.dumps(dict(checkpoint=key,modelos=output),ensure_ascii=False),encoding='utf8')
    temporary.replace(target)
    print(f'{sum(map(len,output.values()))} pares propuestos en {len(output)} clases.',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    publish(parser.parse_args().datos.resolve())
