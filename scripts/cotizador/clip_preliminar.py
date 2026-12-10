"""Ordena la revisión mediante CLIP local; jamás aprueba o cambia etiquetas."""
import argparse
import csv
import json
import os
import re
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from pathlib import Path

from PIL import Image, ImageOps
from dataset import LABELS, PRIORITY_MODELS
from recursos import host_batch, inference_batch, inference_device, local_resources

MODEL='laion/CLIP-ViT-B-32-laion2B-s34B-b79K'
REV='1a25a446712ba5ee05982a381eed697ef9b435cf'
NEGATIVES=['a miniature toy car', 'a vehicle engine or mechanical part', 'a car interior', 'a street without a visible vehicle']


def run(manifest, db, limit, engine, requested='auto', excluded=()):
    os.environ.setdefault('USE_TF','0')
    import torch
    from transformers import AutoModel, AutoProcessor
    model,rev=(MODEL,REV) if engine=='clip' else ('google/siglip-base-patch16-224','7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed')
    resources=local_resources(manifest.parent)
    torch.set_num_threads(min(3,resources['cpu_logicos']))
    workers=2 if resources['cpu_logicos']>=8 and (resources['ram_libre'] or 0)>=4*1024**3 else 1
    def decode(item):
        key,row=item
        try:
            with Image.open(manifest.parent/row['archivo']) as photo:
                pixels=processor(images=ImageOps.exif_transpose(photo).convert('RGB'),return_tensors='pt')['pixel_values']
                return item,pixels,None
        except (FileNotFoundError,PermissionError):
            return item,None,None
        except (OSError,ValueError,Image.DecompressionBombError):
            return item,None,(key,row['archivo'])
    with sqlite3.connect(db) as conn, ThreadPoolExecutor(max_workers=workers) as pool:
        conn.execute('CREATE TABLE IF NOT EXISTS triage (key TEXT PRIMARY KEY, archivo TEXT, modelo TEXT, sugerencia TEXT, score REAL, top TEXT)')
        conn.execute('CREATE TABLE IF NOT EXISTS vectores (key TEXT PRIMARY KEY, vector BLOB NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS ilegibles (key TEXT PRIMARY KEY, archivo TEXT NOT NULL)')
        seen={r[0] for r in conn.execute('SELECT key FROM triage INNER JOIN vectores USING (key)')}
        unreadable=set(conn.execute('SELECT key,archivo FROM ilegibles'))
        with manifest.open(encoding='utf-8-sig', newline='') as source:
            work=[]
            candidates=list(csv.DictReader(source))
            coverage=Counter(r['modelo'] for r in candidates)
            for r in sorted(candidates,key=lambda row:(row['modelo'] not in PRIORITY_MODELS,coverage[row['modelo']])):
                if limit and len(work)>=limit: break
                if not r.get('archivo') or r.get('sha256') in excluded or not re.fullmatch('[0-9a-f]{64}',r.get('sha256','')): continue
                key=f'{rev}:{r["sha256"]}:{r["modelo"]}'
                if key not in seen and (key,r['archivo']) not in unreadable:
                    work.append((key,r)); seen.add(key)
        if not work: return
        del candidates,seen,unreadable
        processor=AutoProcessor.from_pretrained(model, revision=rev)
        device=inference_device(torch,requested=requested)
        net=AutoModel.from_pretrained(model,revision=rev,use_safetensors=True).eval().to(device)
        texts=[f'a photo of a full-size {label} vehicle' for label in LABELS]+NEGATIVES
        names=LABELS+NEGATIVES
        padding='max_length' if engine=='siglip' else True
        with torch.inference_mode():
            text_features=net.get_text_features(**processor(text=texts,return_tensors='pt',padding=padding).to(device))
            text_features=torch.nn.functional.normalize(text_features)
            scale=net.logit_scale.exp()
            bias=net.logit_bias if engine=='siglip' else 0
        offset=0
        last_batch=None
        while offset<len(work):
            cap=host_batch(manifest.parent,8)
            batch_size=inference_batch(torch,device,cap,cap)
            if last_batch!=batch_size:
                print(f'{engine}: {device}; lote {batch_size}; recursos {local_resources(manifest.parent)}',flush=True)
                last_batch=batch_size
            batch,images,failures=[],[],[]
            upcoming=work[offset:offset+batch_size]
            offset+=len(upcoming)
            decoded=map(decode,upcoming) if cap<=2 else pool.map(decode,upcoming)
            for item,image,failure in decoded:
                if image is not None:
                    images.append(image)
                    batch.append(item)
                if failure:
                    failures.append(failure)
            if failures:
                conn.executemany('INSERT OR REPLACE INTO ilegibles VALUES (?,?)',failures)
                conn.commit()
            if not images: continue
            with torch.inference_mode():
                image_features=net.get_image_features(pixel_values=torch.cat(images).to(device))
                image_features=torch.nn.functional.normalize(image_features)
                logits=(text_features@image_features.T).T*scale+bias
                rankings=logits.topk(3)
                vectors=torch.nn.functional.normalize(image_features.float()).cpu().numpy()
            records=[]
            for (key,row),scores,indices in zip(batch,rankings.values.tolist(),rankings.indices.tolist()):
                top=[(names[i],score) for i,score in zip(indices,scores)]
                records.append((key,row['archivo'],row['modelo'],top[0][0],top[0][1],json.dumps(top,ensure_ascii=False)))
            conn.executemany('INSERT OR IGNORE INTO triage VALUES (?,?,?,?,?,?)',records)
            conn.executemany('INSERT OR REPLACE INTO vectores VALUES (?,?)',[(key,np.asarray(vec,dtype='<f4').tobytes()) for (key,_),vec in zip(batch,vectors)])
            conn.commit()
            print('Lote recorrido',offset,'de',len(work),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifiesto',type=Path); p.add_argument('db',type=Path)
    p.add_argument('--limite',type=int,default=128,help='Máximo de candidatos nuevos; 0 recorre todo el manifiesto.')
    p.add_argument('--motor',choices=('clip','siglip'),default='clip')
    p.add_argument('--dispositivo',choices=('auto','cpu','cuda'),default='auto')
    p.add_argument('--excluir',type=Path)
    a=p.parse_args()
    blocked=set(a.excluir.read_text(encoding='utf8').splitlines()) if a.excluir and a.excluir.is_file() else set()
    run(a.manifiesto,a.db,a.limite,a.motor,a.dispositivo,blocked)
