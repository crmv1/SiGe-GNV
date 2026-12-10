"""Guarda observaciones visuales del modelo local, sin escribir decisiones."""
import argparse
import csv
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from recursos import inference_device, local_resources

MODEL='HuggingFaceTB/SmolVLM2-500M-Video-Instruct'
REVISION='96c434406edf1a124c925a4667182d419c166f8a'
PROMPT=('Describe only visible evidence about the main vehicle: body shape, viewing angle, '
        'and readable manufacturer or model badges. If lettering is unreadable say unknown. '
        'Do not guess the model, year, or whether it is the same physical vehicle.')


def run(root, limit, device_request='auto'):
    memory=local_resources(root)['ram_libre']
    if memory is not None and memory<5*1024**3:
        print('Multimodal aplazado: se requieren 5 GiB de RAM libre para este checkpoint.',flush=True)
        return 75
    shortlist=json.loads((root/'cola-revision.json').read_text(encoding='utf8'))
    sample={sha for rows in shortlist.get('muestra_calibracion',{}).values() for sha in rows}
    with closing(sqlite3.connect(root/'multimodal.sqlite')) as db, (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as manifest:
        db.execute('CREATE TABLE IF NOT EXISTS observaciones (sha TEXT, version TEXT, nota TEXT, PRIMARY KEY(sha,version))')
        sample.difference_update(sha for sha, in db.execute('SELECT sha FROM observaciones WHERE version=?',(REVISION,)))
        work=[]
        for row in csv.DictReader(manifest):
            sha=row['sha256']
            if sha not in sample:
                continue
            path=Path(row['archivo']).resolve()
            if path.is_relative_to(root) and path.is_file():
                work.append((sha,path))
                if len(work)>=limit:
                    break
        if not work:
            print('Multimodal: la muestra disponible ya tiene observaciones.',flush=True)
            return
        os.environ.setdefault('USE_TF','0')
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor
        torch.set_num_threads(2)
        device=inference_device(torch,requested=device_request)
        opts=dict(revision=REVISION,local_files_only=True)
        processor=AutoProcessor.from_pretrained(MODEL,**opts)
        model=AutoModelForImageTextToText.from_pretrained(MODEL,use_safetensors=True,**opts).eval().to(device)
        for sha,path in work:
            messages=[dict(role='user',content=[dict(type='image',path=str(path)),dict(type='text',text=PROMPT)])]
            inputs=processor.apply_chat_template(messages,add_generation_prompt=True,tokenize=True,
                                                  return_dict=True,return_tensors='pt').to(device)
            with torch.inference_mode():
                output=model.generate(**inputs,do_sample=False,max_new_tokens=56)
            note=processor.decode(output[0][inputs['input_ids'].shape[-1]:],skip_special_tokens=True)
            with db:
                db.execute('INSERT OR IGNORE INTO observaciones VALUES (?,?,?)',(sha,REVISION,note))
            del inputs,output
    print(f'Multimodal: {len(work)} observaciones en {device}.',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('--limite',type=int,default=8,choices=range(1,33))
    parser.add_argument('--dispositivo',choices=('auto','cpu','cuda'),default='auto')
    args=parser.parse_args()
    raise SystemExit(run(args.datos.resolve(),args.limite,args.dispositivo))
