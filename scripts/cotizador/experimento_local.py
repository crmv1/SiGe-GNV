"""Entrena una vez por corpus candidato; jamás publica pesos."""
import csv
import argparse
import hashlib
import json
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from commons import FIELDS
from dataset import LABELS, PRIORITY_MODELS, UNKNOWN
from panel_local import rows, decisions
from recursos import local_resources

from hitos import MILESTONES, PILOT
from grupos_pares import read as pair_votes, resolve as resolve_pairs
from decisiones_ia import grouping_constraints, individual_acceptances, evaluation_holds
COMPARISONS = ('mobilenetv3','efficientnetb0')


def run(root, budget=900):
    deadline=time.monotonic()+budget

    def execute(command):
        try:
            return subprocess.run(command,timeout=max(.1,deadline-time.monotonic())).returncode
        except subprocess.TimeoutExpired:
            print('Presupuesto de tiempo agotado. Se conserva el intento y se reevalúa en otro ciclo.',flush=True)
            return None

    experiments=root/'experimentos'
    here=Path(__file__).resolve().parent
    gpu=root/'entornos/cu126/Scripts/python.exe'
    cuda_ready=gpu.is_file() and (root/'cuda-validada.json').is_file()

    def train(dataset, run_dir, architecture):
        resume=['--reanudar'] if (run_dir/'entrenamiento.pt').is_file() else []
        return execute([str(gpu),str(here/'entrenar_cuda.py'),str(dataset),str(run_dir),
                        '--arquitectura',architecture,'--epochs','25',*resume])

    def try_archived_pilot():
        marker=root/'fuentes/piloto-cuda.json'
        gpu=root/'entornos/cu126/Scripts/python.exe'
        target=experiments/'piloto-cuda-validacion'
        if not marker.is_file() or not gpu.is_file() or not (root/'cuda-validada.json').is_file():
            return
        if (target/'run/metrics.json').is_file():
            return
        memory=local_resources(root)['ram_libre']
        if memory is not None and memory<1536*1024**2:
            print('Piloto CUDA pendiente: menos de 1,5 GiB de RAM libre.',flush=True)
            return
        dataset=Path(json.loads(marker.read_text(encoding='utf8'))['dataset'])
        split_file=dataset/'splits.json'
        if not split_file.is_file():
            print('Piloto CUDA pendiente: falta el corpus archivado.',flush=True)
            return
        splits=json.loads(split_file.read_text(encoding='utf8'))
        archive=[row for part in ('train','val','test') for row in splits[part]]
        for label in (*PILOT,UNKNOWN):
            items=[row for row in archive if row['modelo']==label and row.get('revisada')=='si']
            if len(items)<100 or len({row['grupo'] for row in items if row['grupo']})<12:
                print(f'Piloto CUDA pendiente: {label} no alcanza el mínimo histórico.',flush=True)
                return
        attempt=target/f'intento-{time.time_ns()}'/'run'
        if execute([str(gpu),str(here/'entrenar_cuda.py'),str(dataset),str(attempt),
                    '--arquitectura','mobilenetv3','--epochs','25'])==0:
            attempt.rename(target/'run')

    def compare_latest():
        markers=list(experiments.glob('*/run/dataset-comparacion.txt'))
        if not markers or not cuda_ready:
            return
        marker=max(markers,key=lambda path:path.stat().st_mtime_ns)
        corpus=marker.parent.parent
        dataset=corpus/marker.read_text(encoding='utf8')/'dataset'
        if not (dataset/'splits.json').is_file():
            print(f'Faltan particiones de comparación: {dataset}',flush=True)
            return
        alternatives=corpus/'comparaciones'
        pending=[]
        for architecture in COMPARISONS:
            target=alternatives/architecture
            if (target/'run/metrics.json').is_file():
                continue
            attempts=list(target.glob('intento-*'))
            last=max((path.stat().st_mtime_ns for path in attempts),default=0)
            pending.append((last,architecture,target))
        if not pending:
            return
        _,architecture,target=min(pending)
        target.mkdir(parents=True,exist_ok=True)
        checkpoints=sorted(target.glob('intento-*/run/entrenamiento.pt'),key=lambda path:path.stat().st_mtime_ns)
        run_dir=checkpoints[-1].parent if checkpoints else target/f'intento-{time.time_ns()}'/'run'
        print(f'Comparando {architecture} con las particiones de {corpus.name}',flush=True)
        if train(dataset,run_dir,architecture)==0:
            run_dir.rename(target/'run')
            return
        return 75

    base=root/'base-revisada.csv'
    if not base.is_file(): print('Falta base-revisada.csv'); return
    entries=rows(root)
    with base.open(encoding='utf-8-sig',newline='') as f:
        known=[r for r in csv.DictReader(f) if r.get('revisada')=='si']
    with closing(decisions(root)) as db:
        voted = {sha for sha, in db.execute('SELECT sha FROM decisiones')}
        known_sha = {row.get('sha256') for row in known}
        known.extend(row for sha, row in individual_acceptances(entries.values(), root).items()
                     if sha not in voted and sha not in known_sha)
        for model,sha,generation,angle,group,decision in db.execute(
                "SELECT modelo,sha,generacion,angulo,grupo,decision FROM decisiones WHERE decision='aprobada' OR decision LIKE 'aprobada:%'"):
            row=entries.get((model,sha))
            confirmed=model if decision=='aprobada' else decision[9:]
            if row and confirmed in LABELS:
                known.append(dict(row,modelo=confirmed,revisada='si',generacion=generation,angulo=angle,grupo=group))
        physical,duplicates,conflict=resolve_pairs([*pair_votes(db),*grouping_constraints()],
                                                   [(r.get('sha256'),r.get('grupo')) for r in known])
    if conflict:
        print('Conflicto entre decisiones de pares y grupos aprobados. Entrenamiento aplazado.',flush=True)
        return 75
    holds = evaluation_holds()
    held_groups = {physical.get(sha) for sha in holds} - {None}
    known=[dict(row,grupo=physical.get(row.get('sha256'),row['grupo'])) for row in known
           if row.get('sha256') not in duplicates | holds and
           physical.get(row.get('sha256')) not in held_groups]
    references=here.parents[1]/'docs/cotizador-dataset/referencias-experimentales.csv'
    if references.is_file():
        with references.open(encoding='utf-8-sig',newline='') as stream:
            reserved={row['sha256'] for row in csv.DictReader(stream)}
        reserved_groups={physical.get(sha) for sha in reserved}-{None}
        known=[row for row in known if row.get('sha256') not in reserved
               and row.get('grupo') not in reserved_groups]
    grouped=defaultdict(list)
    for row in known: grouped[row['modelo']].append(row)
    for model in PRIORITY_MODELS:
        items=grouped[model]
        originals={r.get('sha256') or r['fuente'].rstrip('/') for r in items}
        groups={r['grupo'] for r in items if r.get('grupo')}
        print(f'{model}: {len(originals)} revisadas de 100; {len(groups)} grupos de 12 antes de deduplicar.',flush=True)
    reached={}
    for model,items in grouped.items():
        if model==UNKNOWN or len({r['grupo'] for r in items if r.get('grupo')})<12: continue
        originals=len({r.get('sha256') or r['fuente'].rstrip('/') for r in items})
        milestone=max((m for m in MILESTONES if originals>=m),default=0)
        if milestone: reached[model]=milestone
    completed=dict(PILOT)
    for record in experiments.glob('*/run/hitos.json'):
        for model,milestone in json.loads(record.read_text(encoding='utf8')).items():
            completed[model]=max(milestone,completed.get(model,0))
    eligible=sorted(reached)
    if len(eligible)<2 or len(grouped[UNKNOWN])<100 or not any(
            point>completed.get(model,0) for model,point in reached.items()):
        print('Sin nuevo hito elegible:',reached,flush=True)
        if any(experiments.glob('*/run/dataset-comparacion.txt')):
            return compare_latest()
        else:
            try_archived_pilot()
        return
    selected=[r for m in [*eligible,UNKNOWN] for r in grouped[m]]
    if not cuda_ready:
        print('Hito pendiente: entorno CUDA validado no disponible.',flush=True)
        return
    material=json.dumps(sorted((r['modelo'],r['fuente'],r['grupo'],r['archivo']) for r in selected))
    dest=experiments/hashlib.sha256(material.encode()).hexdigest()[:20]
    dest.mkdir(parents=True,exist_ok=True)
    if (dest/'run/metrics.json').exists() or (dest/'evaluacion-bloqueada').exists():
        return compare_latest()
    manifest=dest/'manifiesto.csv'
    with manifest.open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,[*FIELDS,'metodo_revision','evidencia_revision'],extrasaction='ignore'); w.writeheader(); w.writerows(selected)
    import uuid
    # Una interrupción puede dejar un directorio parcial: cada intento escribe en un destino nuevo.
    prepared=sorted(dest.glob('*/dataset/splits.json'),key=lambda path:path.stat().st_mtime_ns)
    if prepared:
        attempt=prepared[-1].parent.parent
    else:
        attempt=dest/uuid.uuid4().hex[:8]
        attempt.mkdir()
        prep=execute([sys.executable,str(here/'dataset.py'),str(manifest),str(attempt/'dataset'),
                      '--labels',*eligible,'--incluir-desconocidos','--minimo','100'])
        if prep is None: return 75
        if prep: (dest/'evaluacion-bloqueada').touch(); return
    splits=json.loads((attempt/'dataset/splits.json').read_text(encoding='utf8'))
    counts=defaultdict(int)
    groups=defaultdict(set)
    for part in ('train','val','test'):
        for row in splits[part]:
            counts[row['modelo']]+=1
            groups[row['modelo']].add(row['grupo'])
    verified={model:max((m for m in MILESTONES if counts[model]>=m),default=0) for model in eligible}
    if any(not verified[model] or len(groups[model])<12 for model in eligible) or not any(
            point>completed.get(model,0) for model,point in verified.items()):
        print('La deduplicación dejó el corpus por debajo del siguiente hito o sin 12 grupos por clase:',verified)
        (dest/'evaluacion-bloqueada').touch()
        return
    run_dir=attempt/'run'
    if run_dir.is_dir() and not (run_dir/'entrenamiento.pt').is_file():
        run_dir.rename(attempt/f'run-incompleto-{time.time_ns()}')
    if train(attempt/'dataset',run_dir,'mobilenetv2')!=0:
        return 75
    (attempt/'run/hitos.json').write_text(json.dumps(verified,ensure_ascii=False,indent=2),encoding='utf8')
    (attempt/'run/dataset-comparacion.txt').write_text(attempt.name,encoding='utf8')
    (attempt/'run').rename(dest/'run')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('--segundos',type=int,default=900)
    args=parser.parse_args()
    raise SystemExit(run(args.datos.resolve(),args.segundos))
