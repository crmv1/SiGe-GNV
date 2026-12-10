"""Mide cambios del corpus consolidado entre cortes reales."""
import argparse
import csv
import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from recursos import local_resources


def checkpoint(root, name, query):
    path=root/f'{name}.sqlite'
    if not path.is_file():
        return set()
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        table=query.split()[-1]
        if not db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():
            return set()
        return {row[0] for row in db.execute(query)}


def publish(root, progress):
    now=time.time()
    classes=json.loads(progress.read_text(encoding='utf8'))
    queue=root/'cola-revision.json'
    signals=json.loads(queue.read_text(encoding='utf8')) if queue.is_file() else {}
    by_label={row['modelo']:row for row in signals.get('resumen',[])}
    clip={key.split(':',1)[-1] for key in checkpoint(root,'clip','SELECT key FROM triage')}
    siglip={key.split(':',1)[-1] for key in checkpoint(root,'siglip','SELECT key FROM triage')}
    detected=checkpoint(root,'deteccion','SELECT sha FROM deteccion')
    coverage={row['modelo']:dict(clip=0,siglip=0,detector=0,completa=0) for row in classes}
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as source:
        for row in csv.DictReader(source):
            digest,label=row['sha256'],row['modelo']
            if label not in coverage:
                continue
            key=f'{digest}:{label}'
            has_clip,has_siglip,has_detector=key in clip,key in siglip,digest in detected
            counts=coverage[label]
            counts['clip']+=has_clip
            counts['siglip']+=has_siglip
            counts['detector']+=has_detector
            counts['completa']+=has_clip and has_siglip and has_detector
    for row in classes:
        label=row['modelo']
        row.update(procesadas=coverage[label]['completa'],cobertura_motores=coverage[label],
                   restantes=max(0,1000-row['verificadas']),
                   verificadas_automaticas=0,senal_completa=by_label.get(label,{}).get('senal_completa',0))
    totals={key:sum(row[key] for row in classes) for key in ('descargadas','procesadas','verificadas','descartadas','restantes')}
    history_path=root/'rendimiento.json'
    history=json.loads(history_path.read_text(encoding='utf8')).get('historial',[]) if history_path.is_file() else []
    history=[row for row in history if now-14*86400<row['t']<now][-671:]
    baseline=next((row for row in history if row['t']>=now-86400),history[-1] if history else None)
    hours=(now-baseline['t'])/3600 if baseline else 0
    rates={key:round((totals[key]-baseline[key])/hours,2) if hours else None
           for key in ('descargadas','procesadas','verificadas','descartadas')}
    observed=rates['verificadas']
    midnight=datetime.fromtimestamp(now).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    previous_day=next((row for row in reversed(history) if row['t']<midnight),None)
    day_rows=[row for row in history if row['t']>=midnight]
    daily_base=previous_day or (day_rows[0] if day_rows else None)
    today=totals['verificadas']-daily_base['verificadas'] if daily_base else None
    days=10
    daily_goal=math.ceil(totals['restantes']/days)
    daily_download=math.ceil(sum(max(0,1000-row['descargadas']+row['descartadas']) for row in classes)/days)
    snapshots=[*history,dict(t=now,**totals)]
    by_day={}
    for row in snapshots:
        by_day[datetime.fromtimestamp(row['t']).date().isoformat()]=row
    daily=[]
    previous=None
    for date,row in by_day.items():
        daily.append(dict(fecha=date,descargadas=row['descargadas'],verificadas=row['verificadas'],
                          pendientes=row['descargadas']-row['verificadas']-row['descartadas'],
                          descartadas=row['descartadas'],
                          cambio_verificadas=row['verificadas']-previous['verificadas'] if previous else None))
        previous=row
    sources=[]
    for name,index,state in (('Hugging Face','hf-car-metadata.csv','hugging-face/reintento.json'),
                             ('CarImages','carimages-candidatas.csv','carimages/estado.json')):
        checkpoint_path=root/state
        retry=json.loads(checkpoint_path.read_text(encoding='utf8')).get('retry_at',0) if checkpoint_path.is_file() else 0
        sources.append(dict(nombre=name,indice_instalado=(root/'fuentes'/index).is_file(),
                            reintento=retry if retry>now else None))
    blockers=['Faltan lotes autorizados para cubrir 30.000 originales.',
              'La aprobación automática requiere calibración humana y evidencia de identidad física.']
    staging=root/'opencode-staging/lotes'
    if staging.is_dir():
        waiting=sum(lot.is_dir() and not any((lot/name).is_file() for name in
                    ('LISTOS_PARA_IMPORTAR','LISTOS_PARA_IMPORTAR.marker')) for lot in staging.iterdir())
        if waiting:
            blockers.append(f'OpenCode: {waiting} directorios aún esperan una marca LISTOS_PARA_IMPORTAR.')
    attribution_pending=set()
    for report in (root/'entregas-validadas').glob('opencode-mendeley-*/prevalidacion-rechazadas.csv'):
        with report.open(encoding='utf8', newline='') as stream:
            attribution_pending.update(row['archivo'] for row in csv.DictReader(stream)
                                       if row['motivo']=='Atribución pendiente')
    if attribution_pending:
        blockers.append(f'OpenCode Mendeley: {len(attribution_pending)} fotografías con atribución pendiente.')
    reviewed=sum(row.get('muestra_revisada',0) for row in by_label.values())
    frozen=sum(row.get('muestra_fijada',0) for row in by_label.values())
    if reviewed<frozen:
        blockers.append(f'Calibración humana: {reviewed} de {frozen} decisiones registradas.')
    result=dict(t=now,totales=totals,por_hora=rates,horas_observadas=round(hours,2),
                verificadas_por_dia=round(observed*24,1) if observed is not None else None,
                verificadas_hoy_desde_primer_corte=today,
                plazo_dias=days,meta_verificadas_diarias=daily_goal,meta_descargas_diarias=daily_download,
                cumplimiento_dia=round(100*today/daily_goal,2) if today is not None and daily_goal else None,
                dias_estimados=round(totals['restantes']/(24*observed),1) if observed and observed>0 else None,
                modelos=classes,fuentes=sources,bloqueos=blockers,diario=daily,
                minimo_por_clase=[row['modelo'] for row in classes if row['verificadas']>=100 and row['grupos_registrados']>=12],
                cobertura_motores={key:sum(counts[key] for counts in coverage.values())
                                   for key in ('clip','siglip','detector','completa')},
                recursos=local_resources(root),historial=snapshots)
    staged=history_path.with_suffix('.tmp')
    staged.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    staged.replace(history_path)
    print(totals,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('avance',type=Path)
    args=parser.parse_args()
    publish(args.datos,args.avance)
