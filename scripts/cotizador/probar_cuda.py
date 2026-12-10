"""Compara los tres motores con las mismas fotos y checkpoints temporales."""
import argparse
import csv
import json
import msvcrt
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from recursos import local_resources


def read_results(path, engine):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        query='SELECT sha,vehiculos FROM deteccion' if engine=='detector' else 'SELECT key,sugerencia FROM triage'
        return dict(db.execute(query))


def run(root, gpu_python, output, count):
    code=Path(__file__).resolve().parent
    env=dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', TOKENIZERS_PARALLELISM='false')
    probe="""import json, torch, torchvision
assert torch.cuda.is_available()
torch.ones(8, device='cuda').sum().item()
print(json.dumps(dict(torch=torch.__version__, torchvision=torchvision.__version__, cuda=torch.version.cuda,
    disponible=torch.cuda.is_available(), gpu=torch.cuda.get_device_name(), vram=torch.cuda.mem_get_info())))
"""
    facts=json.loads(subprocess.check_output([str(gpu_python),'-c',probe],text=True,env=env,timeout=60))
    facts['recursos']=local_resources(root)
    queue=json.loads((root/'cola-revision.json').read_text(encoding='utf8'))
    sample={sha for rows in queue.get('muestra_calibracion',{}).values() for sha in rows}
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        fields=reader.fieldnames
        rows=[row for row in reader if row['archivo'] and row['sha256'] in sample][:count]
    if len(rows)<count:
        raise ValueError('La cola no contiene suficientes fotos de calibración para la prueba.')
    weights=root/'fuentes/ssdlite320_mobilenet_v3_large_coco-a79551df.pth'
    report={}
    with tempfile.TemporaryDirectory(prefix='SIGE-GNV-cuda-') as work:
        work=Path(work)
        manifest=work/'fotos.csv'
        with manifest.open('w',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fields)
            writer.writeheader()
            writer.writerows(rows)
        for engine in ('clip','siglip','detector'):
            outputs={}
            durations={}
            for device,python in (('cpu',sys.executable),('cuda',gpu_python)):
                db=work/f'{engine}-{device}.sqlite'
                if engine=='detector':
                    command=('detectar_vehiculos.py',manifest,db,weights)
                else:
                    command=('clip_preliminar.py',manifest,db,'--motor',engine)
                start=time.perf_counter()
                subprocess.run([str(python),str(code/command[0]),*map(str,command[1:]),'--dispositivo',device],
                               env=env,check=True,timeout=210,
                               creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                durations[device]=round(time.perf_counter()-start,3)
                outputs[device]=read_results(db,engine)
                if len(outputs[device])!=count:
                    raise RuntimeError(f'{engine}/{device}: resultados {len(outputs[device])} de {count}')
            report[engine]=dict(segundos=durations,imagenes=count,
                                coincidencias=sum(value==outputs['cuda'].get(key) for key,value in outputs['cpu'].items()),
                                relacion_cpu_cuda=round(durations['cpu']/durations['cuda'],3))
            print(engine,report[engine],flush=True)
    facts['comparacion']=report
    facts['fecha']=time.strftime('%Y-%m-%d %H:%M:%S %z')
    payload=json.dumps(facts,ensure_ascii=False,indent=2)
    staged=output.with_suffix('.tmp')
    staged.write_text(payload,encoding='utf8')
    staged.replace(output)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('python_cuda',type=Path)
    parser.add_argument('resultado',type=Path)
    parser.add_argument('--fotos',type=int,default=24,choices=range(8,65))
    args=parser.parse_args()
    with (args.datos/'ciclo.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            parser.exit(2,'El ciclo está activo; espera el checkpoint.\n')
        run(args.datos.resolve(),args.python_cuda,args.resultado,args.fotos)
