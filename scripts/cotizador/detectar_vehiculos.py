"""Señales visuales de vehículos en fotos pendientes, con checkpoint SQLite."""
import argparse
import csv
import json
import sqlite3
from contextlib import closing
from collections import Counter
from pathlib import Path

from PIL import Image, ImageOps
from recursos import host_batch, inference_batch, inference_device, local_resources


def run(manifest, checkpoint, weights, limit, queue=None, requested='auto', excluded=()):
    import torch
    from torchvision.models.detection import SSDLite320_MobileNet_V3_Large_Weights, ssdlite320_mobilenet_v3_large
    from torchvision.transforms.functional import pil_to_tensor

    resources=local_resources(manifest.parent)
    torch.set_num_threads(min(2,resources['cpu_logicos']))
    config = SSDLite320_MobileNet_V3_Large_Weights.COCO_V1
    categories = config.meta['categories']
    with closing(sqlite3.connect(checkpoint)) as db:
        db.execute('CREATE TABLE IF NOT EXISTS deteccion (sha TEXT PRIMARY KEY, vehiculos INTEGER NOT NULL)')
        done = {sha for (sha,) in db.execute('SELECT sha FROM deteccion')}
        with manifest.open(encoding='utf-8-sig', newline='') as source:
            pending = {r['sha256']:r['archivo'] for r in csv.DictReader(source)
                       if r.get('archivo') and r.get('sha256') and r['sha256'] not in done and r['sha256'] not in excluded
                       and r.get('revisada') not in ('si','descartada')}
        if not pending:
            return
        first=set()
        if queue and queue.is_file():
            signals=json.loads(queue.read_text(encoding='utf8')).get('senales',{})
            first={sha for rows in signals.values() for sha,signal in rows.items() if signal[0]=='alta'}
        classified=Counter()
        for engine in ('clip','siglip'):
            cache=checkpoint.parent/f'{engine}.sqlite'
            if cache.is_file():
                with closing(sqlite3.connect(cache.resolve().as_uri()+'?mode=ro',uri=True)) as signals_db:
                    if signals_db.execute("SELECT 1 FROM sqlite_master WHERE name='triage'").fetchone():
                        classified.update({key.split(':',2)[1] for key, in signals_db.execute('SELECT key FROM triage')
                                           if key.count(':')>=2})
        work=sorted(pending.items(),key=lambda item:(-classified[item[0]],item[0] not in first))[:limit]
        print(f'Detector: {sum(classified[sha]==2 for sha,_ in work)} fotos del lote con CLIP y SigLIP.',flush=True)
        detector = ssdlite320_mobilenet_v3_large(weights=None, weights_backbone=None)
        detector.load_state_dict(torch.load(weights, map_location='cpu', weights_only=True))
        device=inference_device(torch,requested=requested)
        detector.eval().to(device)
        recorded = 0
        del pending,done,classified,first
        offset=0
        last_batch=None
        with torch.inference_mode():
            while offset<len(work):
                cap=host_batch(manifest.parent,4)
                batch_size=inference_batch(torch,device,min(cap,2),cap)
                if last_batch!=batch_size:
                    print(f'Detector: {device}; lote {batch_size}',flush=True)
                    last_batch=batch_size
                digests,photos,records=[],[],[]
                upcoming=work[offset:offset+batch_size]
                offset+=len(upcoming)
                for sha,path in upcoming:
                    try:
                        with Image.open(manifest.parent/path) as image:
                            photo=ImageOps.exif_transpose(image).convert('RGB')
                            photo.thumbnail((640,640))
                            pixels=pil_to_tensor(photo).float().div_(255).to(device)
                    except (OSError,ValueError,Image.DecompressionBombError):
                        records.append((sha,-1))
                        continue
                    digests.append(sha)
                    photos.append(pixels)
                if photos:
                    for sha,result in zip(digests,detector(photos)):
                        count=sum(score>=.5 and categories[label] in {'car','truck','bus'}
                                  for label,score in zip(result['labels'].tolist(),result['scores'].tolist()))
                        records.append((sha,count))
                with db:
                    db.executemany('INSERT INTO deteccion VALUES (?,?)',records)
                recorded+=len(records)
    print(f'Detección de objetos: {recorded} fotos procesadas en esta vuelta.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifiesto', type=Path)
    parser.add_argument('sqlite', type=Path)
    parser.add_argument('pesos', type=Path)
    parser.add_argument('--limite', type=int, default=48)
    parser.add_argument('--cola', type=Path)
    parser.add_argument('--dispositivo',choices=('auto','cpu','cuda'),default='auto')
    parser.add_argument('--excluir',type=Path)
    args = parser.parse_args()
    blocked=set(args.excluir.read_text(encoding='utf8').splitlines()) if args.excluir and args.excluir.is_file() else set()
    run(args.manifiesto,args.sqlite,args.pesos,args.limite,args.cola,args.dispositivo,blocked)
