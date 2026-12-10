"""Checkpoints del supervisor. Una etapa vuelve a correr al cambiar sus entradas."""
import hashlib
import csv
import json
import os
import time
import sqlite3
from contextlib import closing
from pathlib import Path
from recursos import local_resources


def inputs(paths):
    result=[]
    for path in sorted(set(paths)):
        if path.is_file():
            stat=path.stat()
            result.append([str(path),stat.st_size,stat.st_mtime_ns])
    return result


def content(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


class Queue:
    def __init__(self, root):
        self.path=root/'cola-operativa.json'
        self.jobs=json.loads(self.path.read_bytes()) if self.path.is_file() else {}

    def ready(self, name, signature):
        job=self.jobs.get(name,{})
        return job.get('entrada')!=signature or (
            job.get('estado')!='completada' and time.time()>=job.get('reintento',0))

    def record(self, name, signature, state, reason=''):
        previous=self.jobs.get(name,{})
        attempts=previous.get('intentos',0)+1 if previous.get('entrada')==signature else 1
        delay=0 if state=='completada' else min(1800,60*2**min(attempts,4))
        now=time.time()
        self.jobs[name]=dict(entrada=signature,estado=state,motivo=reason,
                             actualizado=now,reintento=now+delay,intentos=attempts)
        staged=self.path.with_suffix('.tmp')
        with staged.open('w',encoding='utf8') as stream:
            json.dump(self.jobs,stream,ensure_ascii=False,indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        staged.replace(self.path)


def delivery_inputs(root):
    staging=root/'opencode-staging/lotes'
    parents=[*staging.glob('*/LISTOS_PARA_IMPORTAR'),*staging.glob('*/LISTOS_PARA_IMPORTAR.marker')]
    children=list((root/'entrada').glob('opencode-*/LISTOS_PARA_IMPORTAR.marker'))
    markers=[*parents,*children]
    return inputs([*markers,*(p.with_name('ENTREGA.json') for p in markers),
                   *(p.with_name('para_revision.csv') for p in markers),
                   *(p.with_name('metadatos_completos.jsonl') for p in parents),
                   staging.parent/'mendeley-cc5h2j9w68-indice.json'])


def decision_inputs(root):
    from decisiones_ia import AGENT_DECISIONS
    evidence=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/inspeccion-ia-400.csv'
    return inputs([*(root/name for name in AGENT_DECISIONS),
                   root/'documentacion.sqlite',
                   root/'identidad-visual-codex.csv',
                   root/'identidad-ia-actualizada.json',
                   root/'decisiones.sqlite',root/'decisiones.sqlite-wal',root/'base-revisada.csv',
                   root/'reservadas.txt',root/'muestras-calibracion.json',evidence,
                   evidence.with_name('decisiones-individuales-codex.csv'),
                   evidence.with_name('referencias-experimentales.csv'),
                   evidence.with_name('muestra-calibracion-codex.json'),
                   Path(__file__).with_name('decisiones_ia.py')])


def experimental_inputs(root):
    script=Path(__file__).with_name('semisupervisado.py')
    references=script.parents[2]/'docs/cotizador-dataset/referencias-experimentales.csv'
    return [decision_inputs(root),content(script),content(references),
            content(root/'consolidado.csv'),content(root/'particiones.json'),
            content(root/'cola-revision.json'),
            content(root/'candidatas-alta-confianza.json'),
            content(root/'opencode-staging/mendeley-cc5h2j9w68-indice.json'),
            inputs([root/f'{name}.sqlite{suffix}' for name in ('clip','siglip','deteccion')
                    for suffix in ('','-wal')])]


def checkpoint_covers(root, engine, manifest):
    path=root/f'{engine}.sqlite'
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        detector=engine=='deteccion'
        table='deteccion' if detector else 'triage'
        if not db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():
            return False
        if detector:
            done={row[0] for row in db.execute('SELECT sha FROM deteccion')}
        else:
            done={key.split(':',1)[1] for key, in db.execute('SELECT key FROM triage')}
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='ilegibles'").fetchone():
                done.update(key.split(':',1)[1] for key, in db.execute('SELECT key FROM ilegibles'))
    with manifest.open(encoding='utf-8-sig',newline='') as stream:
        return all((row['sha256'] if detector else f'{row["sha256"]}:{row["modelo"]}') in done
                   for row in csv.DictReader(stream) if row.get('sha256') and row.get('archivo'))


def local_validation_jobs(root):
    scripts = Path(__file__).resolve().parent
    audit = root/'decisiones-individuales-kilo.csv'
    manifest = root/'consolidado.csv'
    if not audit.is_file() or not manifest.is_file():
        return {}
    index = root/'clasificacion-lotes.sqlite'
    done = 0
    if index.is_file():
        with closing(sqlite3.connect(index.resolve().as_uri()+'?mode=ro', uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='clasificacion'").fetchone():
                done = db.execute('SELECT count(*) FROM clasificacion').fetchone()[0]
    result = {'clasificar_lotes': [content(manifest), content(audit), done,
                                   content(scripts/'clasificar_lotes.py')]}
    labels = root/'etiquetas-calibracion-independientes.csv'
    if labels.is_file():
        result['calibrar_aceptacion'] = [content(labels), decision_inputs(root),
            inputs([root/f'{name}.sqlite' for name in ('clip', 'siglip', 'deteccion')]),
            content(scripts/'calibrar_aceptacion.py')]
    return result


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    root=parser.parse_args().datos
    queue=Queue(root)
    changed=any(queue.ready(name,signature) for name,signature in (
        ('importar_opencode',delivery_inputs(root)),
        ('decisiones',[content(root/'consolidado.csv'),decision_inputs(root),content(Path(__file__).with_name('hitos.py'))])))
    if (root/'particiones.json').is_file() and (root/'cola-revision.json').is_file():
        changed=changed or queue.ready('semisupervisado',experimental_inputs(root))
    deep=root/'opencode-staging/checkpoint-commons-deep.json'
    changed=changed or any(queue.ready(name, signature)
                           for name, signature in local_validation_jobs(root).items())
    changed=changed or (deep.is_file() and queue.ready('sellar_commons_deep',inputs([deep])))
    available=local_resources(root)['ram_libre']
    ram_min={'clip':1536,'siglip':1536,'detectar_vehiculos':1536,'experimento_local':1536,
             'evaluar_multimodal_onnx':3072,'inspeccion_multimodal':5120,'piloto_semisupervisado':2048}
    changed=changed or any(job['estado']!='completada' and time.time()>=job['reintento']
                           and (available is None or available>=ram_min.get(name,0)*1024**2)
                           for name,job in queue.jobs.items())
    print('trabajo' if changed else 'esperar')
