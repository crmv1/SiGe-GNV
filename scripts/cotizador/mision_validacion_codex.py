"""Continuidad local de la misión del 02/12; no requiere turnos de modelo."""
import argparse
import csv
import hashlib
import json
import msvcrt
import os
import re
import sqlite3
import subprocess
import sys
import time
import traceback
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from io_entrenamiento import atomic_json
from recursos import local_resources

REPO=Path(__file__).resolve().parents[2]
DOC=REPO/'docs/cotizador-dataset'
MODELS=['Suzuki Carry','Toyota RAV4','Hyundai Accent']
END=datetime.fromisoformat('2026-12-02T22:30:00-04:00').timestamp()
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
STATE=ROOT/'mision-codex-20261202'
LOG=ROOT/'validacion-codex.log'

def stamp():
    return datetime.now(timezone(timedelta(hours=-4))).isoformat()

def log(event,**values):
    with LOG.open('a',encoding='utf8') as stream:
        stream.write(json.dumps(dict(fecha=stamp(),evento=event,**values),ensure_ascii=False)+'\n')

def query(name,sql,args=()):
    with sqlite3.connect((ROOT/name).as_uri()+'?mode=ro',uri=True,timeout=30) as db:
        return db.execute(sql,args).fetchall()

def snapshot():
    from decisiones_ia import identity_votes
    inventory=list(csv.DictReader((ROOT/'consolidado.csv').open(encoding='utf-8-sig',newline='')))
    progress={r['modelo']:r for r in json.loads((DOC/'progreso.json').read_bytes())}
    docs={s:json.loads(e) for s,e in query('documentacion.sqlite','SELECT sha,evidence FROM expedientes')}
    human=identity_votes(ROOT)
    auto={s:(m,d,t) for s,m,d,t in query('reservas-revision.sqlite','SELECT sha,modelo,decision,fecha FROM validacion_automatica ORDER BY fecha')}
    visual={s:(m,d,t,o) for s,m,d,t,o in query('reservas-revision.sqlite','SELECT sha,modelo,decision,fecha,propietario FROM identidad_ia')}
    by_model={}
    for model in MODELS:
        rows={r['sha256']:r for r in inventory if r['modelo']==model}
        h={s:d for (m,s),d in human.items() if m==model}
        a={s:d for s,(m,d,t) in auto.items() if m==model}
        v={s:d for s,(m,d,t,o) in visual.items() if m==model and o.startswith('codex:')}
        by_model[model]=dict(publicadas=progress[model]['verificadas'],pendientes=progress[model]['pendientes'],
            inventario=len(rows),documentadas_sha=sorted(s for s in rows if docs.get(s,{}).get('documentos_confirmados')),
            humanas_correctas_sha=sorted(s for s,d in h.items() if d=='correcto'),
            humanas_documentadas_sha=sorted(s for s,d in h.items() if d=='correcto' and docs.get(s,{}).get('documentos_confirmados')),
            automaticas={k:sorted(s for s,d in a.items() if d==k) for k in set(a.values())},
            visuales_codex={k:sorted(s for s,d in v.items() if d==k) for k in set(v.values())},
            faltantes_publicadas=max(0,500-progress[model]['verificadas']))
    return dict(fecha=stamp(),epoch=time.time(),por_modelo=by_model,ram=local_resources(ROOT),
        sha_visuales_procesados=sorted(s for s,(m,d,t,o) in visual.items() if m in MODELS and o.startswith('codex:')))

def checkpoint(batch=None,counts=None,models=None):
    previous=json.loads((STATE/'checkpoint.json').read_bytes()) if (STATE/'checkpoint.json').is_file() else {}
    current=snapshot()
    if batch:
        current.update(vehiculo_actual=batch[-1]['modelo'],ultima_fotografia=batch[-1]['sha256'],
                       decisiones_vuelta=dict(counts),por_modelo_vuelta=dict(models))
        base=json.loads((STATE/'baseline.json').read_bytes())
        for model in dict.fromkeys(r['modelo'] for r in batch):
            now=current['por_modelo'][model];old=base['por_modelo'][model]
            prior=previous.get('por_modelo_vuelta',{}).get(model,{})
            actual=models.get(model,{})
            log('lote',vehiculo=model,candidatas_recorridas=sum(r['modelo']==model for r in batch),procesadas=sum(actual.values())-sum(prior.values()),
                aprobadas_nuevas=len(set(now['automaticas'].get('correcto',[]))-set(old['automaticas'].get('correcto',[]))),
                rechazadas=len(now['automaticas'].get('excluida_tecnica',[])),dudosas=len(now['automaticas'].get('dudoso',[])),
                documentacion_recuperada=len(set(now['documentadas_sha'])-set(old['documentadas_sha'])),
                verificadas_publicadas=now['publicadas'],faltantes=now['faltantes_publicadas'])
    else:
        previous=STATE/'checkpoint.json'
        if previous.is_file():
            old=json.loads(previous.read_bytes())
            for key in ('vehiculo_actual','ultima_fotografia'):
                if key in old:current[key]=old[key]
    current['tareas_pendientes']=['resolver dudas visuales y fechas individuales','recuperar evidencia documental faltante','auditar elegibilidad y reservas','informe 22:30']
    current['procesos']=[dict(pid=p.pid,comando=p.info['cmdline']) for p in __import__('psutil').process_iter(['cmdline'])
                         if p.info['cmdline'] and any('mision_validacion_codex.py' in a or 'supervisor_nocturno_codex.py' in a or 'panel_local.py' in a for a in p.info['cmdline'])]
    atomic_json(STATE/'checkpoint.json',current)
    return current

def report(final=False):
    current=checkpoint();base=json.loads((STATE/'baseline.json').read_bytes())
    lines=['# Informe Codex · 2 de diciembre de 2026 · 22:30 Bolivia','',
        f'Corte real: {current["fecha"]}. Estado: '+('final programado' if final else 'provisional; la tarea de 22:30 lo actualizará')+'.',
        f'Inicio: {base["fecha"]}. Tiempo transcurrido: {(current["epoch"]-base["epoch"])/60:.1f} minutos.','',
        'Las verificadas publicadas son identidades documentadas del publicador oficial. No equivalen a certificación física ni a elegibilidad final tras reservas. Las decisiones automáticas se identifican como IA; no se crean votos humanos.','',
        '| Vehículo | Publicadas iniciales | Publicadas finales | Δ publicado global | SHA revisadas nuevas por regla | Aprobaciones nuevas regla | Visuales Codex nuevas | Exclusiones técnicas nuevas | Dudosas nuevas | Documentación nueva | Humanas documentadas recuperadas | Faltan publicadas |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for model in MODELS:
        old=base['por_modelo'][model];now=current['por_modelo'][model]
        def delta(group,key):return len(set(now[group].get(key,[]))-set(old[group].get(key,[])))
        reviewed=set().union(*(set(v) for v in now['automaticas'].values()))-set().union(*(set(v) for v in old['automaticas'].values()))
        visual=set().union(*(set(v) for v in now['visuales_codex'].values()))-set().union(*(set(v) for v in old['visuales_codex'].values()))
        lines.append(f'| {model} | {old["publicadas"]} | {now["publicadas"]} | {now["publicadas"]-old["publicadas"]} | {len(reviewed)} | {delta("automaticas","correcto")} | {len(visual)} | {delta("automaticas","excluida_tecnica")} | {delta("automaticas","dudoso")} | {len(set(now["documentadas_sha"])-set(old["documentadas_sha"]))} | {len(set(now["humanas_documentadas_sha"])-set(old["humanas_documentadas_sha"]))} | {now["faltantes_publicadas"]} |')
    audit_path=STATE/'auditoria-elegibilidad.json'
    if audit_path.is_file():
        audit=json.loads(audit_path.read_bytes())
        lines+=['','| Vehículo | Elegibles auditadas iniciales | Elegibles auditadas finales | Nuevas elegibles auditadas | Faltantes auditadas |','|---|---:|---:|---:|---:|']
        for model,value in audit['por_modelo'].items():
            lines.append(f'| {model} | {value["iniciales"]} | {value["finales"]} | {value["nuevas"]} | {max(0,500-value["finales"])} |')
        lines+=['','Vehículos que alcanzaron 500 elegibles auditadas: '+(', '.join(m for m,v in audit['por_modelo'].items() if v['finales']>=500) or 'ninguno')+'.']
    lines+=['','Los incrementos publicados pueden incluir trabajo humano u otros publicadores. La atribución propia se prueba por SHA y fecha en SQLite y contratos; no se atribuye todo el delta a Codex.',
        'Elegibilidad final de esta misión: consultar auditoria-elegibilidad.json; si no existe, permanece sin certificar. Ningún vehículo se declara completado solo por el contador publicado.','',
        'Errores corregidos: trabajador anterior tenía asignación obsoleta; selección corregida a Carry/RAV4/Accent y orden explícito. Se conservan firmas, reservas, controles de memoria y bloqueo compartido. Errores y reintentos posteriores: validacion-codex.log y trabajador.log.',
        'Archivos modificados: scripts/cotizador/validacion_masiva_10.py, recuperar_documentos.py, supervisor_nocturno_codex.py, mision_validacion_codex.py; scripts/cotizador/configurar_mision_codex.ps1; GEMINI.md; docs/COTIZADOR_CONTINUIDAD.md; docs/COTIZADOR_ESTADO_ACTUAL.md. Datos reales afectados se registran en los lotes y SQLite.','',
        'Pendientes: identidades ambiguas, procedencia/licencia sin evidencia, años no comprobados y posibles duplicados. No se rebajan requisitos para alcanzar 500. No se entrena ni descarga en esta misión.','',
        f'Evidencias: {STATE}; {LOG}; reservas-revision.sqlite (validacion_automatica e identidad_ia); documentacion.sqlite; docs/cotizador-dataset/progreso.json; supervisor-codex/supervisor.log. Baseline y checkpoint contienen listas SHA para evitar doble cómputo.',
        'Programación y comprobación: tareas-verificadas.json. Recuperación CLI limitada por cuota real y hasta 22:30; informe independiente de la API.']
    (DOC/'INFORME-CODEX-2026-12-02-2230.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    atomic_json(STATE/('corte-final.json' if final else 'corte-provisional.json'),current)
    log('informe',final=final)

def audit():
    """Revalidación conservadora por SHA; nunca cambia decisiones ni inventa grupos."""
    from decisiones_ia import records,identity_votes,visual_identity_reviews,exclusions,evaluation_holds,resource_resolutions
    from openverse_flickr import license_matches
    from dataset import perceptual_bands
    from PIL import Image
    from integridad_fotos import PhotoIntegrity
    import validacion_masiva_10 as validation
    inventory={r['sha256']:r for r in records(ROOT/'consolidado.csv')}
    docs={s:json.loads(e) for s,e in query('documentacion.sqlite','SELECT sha,evidence FROM expedientes')}
    humans=identity_votes(ROOT);reviews=visual_identity_reviews(ROOT)
    base=json.loads((STATE/'baseline.json').read_bytes())
    old=set()
    for value in base['por_modelo'].values():
        old.update(value['humanas_correctas_sha']);old.update(value['automaticas'].get('correcto',[]));old.update(value['visuales_codex'].get('correcto',[]))
    legacy={r['sha256'] for p in ('train','val','test') for r in json.loads((ROOT/'particiones.json').read_bytes())[p] if r.get('revisada')=='si'}
    old.update(legacy)
    bands={};hashes={}
    for sha,row in inventory.items():
        try:ph=int(row['phash'],16)
        except (ValueError,KeyError):continue
        hashes[sha]=ph
        for key in perceptual_bands(ph):bands.setdefault(key,[]).append(sha)
    excluded={s for _,s in exclusions()};reserved=set(evaluation_holds())
    for path in DOC.glob('prioritario-10-*/splits.json'):
        split=json.loads(path.read_bytes());reserved.update(r['sha256'] for p in ('val','test') for r in split[p])
    representatives,resource_copies=resource_resolutions(ROOT,inventory.values())
    for members in representatives.values():
        if members&reserved:reserved.update(members)
    outcome={}; details={};eligible=[]
    integrity_cache=PhotoIntegrity(ROOT)
    for model in MODELS:
        reasons=Counter();initial=[];final=[]
        baseline_doc=set(base['por_modelo'][model]['documentadas_sha'])
        for sha,row in inventory.items():
            if row['modelo']!=model:continue
            approved=humans.get((model,sha))=='correcto' or reviews.get(sha,{}).get('decision')=='correcto' or sha in legacy
            if not approved:reasons['identidad_pendiente']+=1;continue
            issues=[];evidence=docs.get(sha,{})
            if reviews.get(sha,{}).get('conflicto_ia') and humans.get((model,sha))!='correcto':issues.append('conflicto_ia_requiere_resolver')
            if humans.get((model,sha),'correcto')!='correcto' or sha in excluded:issues.append('veto_humano_o_descarte')
            if not evidence.get('documentos_confirmados'):issues.append('documentacion')
            if not row.get('autor') or not license_matches(row.get('licencia',''),row.get('licencia_url','')):issues.append('atribucion_licencia')
            if sha not in hashes:issues.append('phash_ausente')
            else:
                near={s for key in perceptual_bands(hashes[sha]) for s in bands[key] if s!=sha and (hashes[s]^hashes[sha]).bit_count()<=4}
                if sha in resource_copies:issues.append('copia_del_recurso_publicado')
                elif near and not (sha in representatives and near<=representatives[sha]):issues.append('duplicado_pendiente')
            title=row.get('titulo','').replace('_',' ')
            if validation.EXCLUDE.search(title):issues.append('interior_pieza_no_original')
            years=[int(v) for v in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)',title+' '+evidence.get('indice_original',{}).get('folder',''))]
            if years and (any(y<1980 for y in years) or not any(max(1980,validation.START.get(model,1980))<=y<=2026 for y in years)):issues.append('fecha_incompatible')
            if model=='Suzuki Carry' and not years:
                visual=reviews.get(sha,{})
                if not re.search(r'198\d|199\d|20\d\d|octava|novena|décima|undécima|DA(?:5[12]|6[235]|16)|DC(?:5[12]|6[235]|16)',str(visual.get('evidencia','')),re.I):issues.append('generacion_1980_mas_sin_confirmar')
            try:
                actual,width,height,error=integrity_cache.check(row['archivo'])
                if actual!=sha:issues.append('sha_incorrecto')
                if error:issues.append('archivo_ilegible')
                elif min(width,height)<224:issues.append('resolucion')
            except (OSError,ValueError):issues.append('archivo_ilegible')
            if issues:
                reasons.update(issues);details[sha]=issues;continue
            final.append(sha);eligible.append(dict(sha256=sha,modelo=model,reservada_evaluacion=sha in reserved))
            if sha in old and sha in baseline_doc:initial.append(sha)
        outcome[model]=dict(iniciales=len(initial),finales=len(final),nuevas=len(set(final)-set(initial)),
            sha_iniciales=initial,sha_finales=final,bloqueos=dict(reasons),
            disponibles_entrenamiento=sum(s not in reserved for s in final))
    integrity_cache.close()
    result=dict(fecha=stamp(),por_modelo=outcome,bloqueos_por_sha=details,elegibles=eligible,
        criterio='Identidad aprobada documentada, SHA real, licencia/autor, pHash sin vecino <=4, exterior y fecha compatible. Reservas se conservan y se distinguen de disponibilidad de entrenamiento. No certifica vehículos físicos distintos.')
    atomic_json(STATE/'auditoria-elegibilidad.json',result)
    log('auditoria',por_modelo={m:{k:v for k,v in r.items() if not k.startswith('sha_')} for m,r in outcome.items()})
    return result

def prepare_visual():
    from decisiones_ia import records,identity_votes,visual_identity_reviews
    from reservas_revision import claim
    from PIL import Image,ImageOps,ImageDraw
    from calibrar_aceptacion import signals,scores_for,passes
    inventory=records(ROOT/'consolidado.csv')
    human={s for _,s in identity_votes(ROOT)};prior=visual_identity_reviews(ROOT)
    docs={s:json.loads(e) for s,e in query('documentacion.sqlite','SELECT sha,evidence FROM expedientes')}
    engines,detector=signals(ROOT)
    completed={s for s,r in prior.items() if r.get('decision') in ('correcto','incorrecto') or r.get('propietario','').startswith('codex:')}
    candidates=[r for r in inventory if r['modelo'] in MODELS and r['sha256'] not in human
        and r['sha256'] not in completed and docs.get(r['sha256'],{}).get('documentos_confirmados')]
    candidates.sort(key=lambda r:(MODELS.index(r['modelo']),not passes(scores_for(r,engines,detector),(1.,1.)),r['sha256']))
    owner='codex:directa:20261202'
    owned=set(claim(ROOT,owner,candidates,limit=20,ttl=1800))
    selected=[r for r in candidates if r['sha256'] in owned]
    output=DOC/'mision-codex-visual';output.mkdir(exist_ok=True)
    sheet=Image.new('RGB',(1600,5*270),'white');draw=ImageDraw.Draw(sheet)
    for i,row in enumerate(selected):
        with Image.open(row['archivo']) as original:
            photo=ImageOps.exif_transpose(original).convert('RGB')
            sheet.paste(ImageOps.contain(photo,(395,225)),((i%4)*400,(i//4)*270))
            ImageOps.contain(photo,(1500,1500)).save(output/f'vista-{i+1:02d}.jpg',quality=93)
        draw.text(((i%4)*400,(i//4)*270+228),f'{i+1} {row["modelo"]}\n{row.get("titulo","")[:53]}',fill='black')
    sheet.save(output/'hoja.jpg',quality=92)
    atomic_json(output/'lote.json',dict(fecha=stamp(),propietario=owner,fotos=selected))
    print(json.dumps(dict(hoja=str(output/'hoja.jpg'),fotos=len(selected))))

def commit_visual():
    from reservas_revision import claim,save_identity,finish
    directory=DOC/'mision-codex-visual'
    batch=json.loads((directory/'lote.json').read_bytes())
    decisions=json.loads((directory/'decisiones.json').read_bytes())
    owner=batch['propietario'];rows=batch['fotos']
    owned=set(claim(ROOT,owner,rows,20,ttl=1200));valid=[]
    for choice in decisions:
        row=rows[choice['n']-1];sha=row['sha256']
        if sha not in owned:continue
        with Path(row['archivo']).open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if actual!=sha:raise ValueError('SHA original modificado: '+sha)
        valid.append(dict(sha256=sha,modelo=row['modelo'],decision=choice['decision'],evidencia=choice['evidencia'],sha_integridad=actual))
    saved=save_identity(ROOT,owner,valid);finish(ROOT,owner,list(owned),'inspeccion_visual_individual')
    atomic_json(STATE/f'visual-{time.time_ns()}.json',dict(fecha=stamp(),decisiones=valid,guardadas=saved))
    log('lote_visual',procesadas=len(valid),guardadas=saved,decisiones=dict(Counter(r['decision'] for r in valid)))
    from supervisor_nocturno_codex import publish
    result=publish();log('publicacion_visual',codigo=result.returncode,error=result.stderr[-1500:])
    checkpoint();audit();report()
    print(json.dumps(dict(guardadas=saved,publicacion_codigo=result.returncode)))

def worker():
    import validacion_masiva_10 as validation
    validation.BATCH_CALLBACK=checkpoint
    with (ROOT/'validacion-codex-cinco.lock').open('a+b') as guard:
        guard.seek(0);msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        while time.time()<END:
            try:
                if local_resources(ROOT)['ram_libre']<512*1024**2:
                    log('aplazado_ram');time.sleep(30);continue
                with (ROOT/'ciclo.lock').open('a+b') as lock:
                    lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                    from recuperar_documentos import run as recover
                    with (ROOT/'documentacion.lock').open('a+b') as doclock:
                        doclock.seek(0)
                        try:msvcrt.locking(doclock.fileno(),msvcrt.LK_NBLCK,1)
                        except OSError:log('documentacion_ocupada')
                        else:recover(ROOT,1000,60,models=MODELS)
                    validation.run(ROOT,DOC/'validacion-tres-codex-20261202')
                checkpoint();audit();report()
            except Exception:
                log('error_recuperable',error=traceback.format_exc());traceback.print_exc()
            time.sleep(60)
        report(final=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('modo',choices=['init','worker','report','check','audit','prepare','commit'])
    args=parser.parse_args();STATE.mkdir(parents=True,exist_ok=True)
    if args.modo=='init':
        atomic_json(STATE/'config.json',dict(vehiculos=MODELS,fin=END,informe='22:30',reanudar='21:41',sin_entrenamiento=True))
        if not (STATE/'baseline.json').exists():atomic_json(STATE/'baseline.json',snapshot())
        checkpoint();log('inicio');report()
    elif args.modo=='worker':
        sys.stdout=(STATE/'trabajador.log').open('a',encoding='utf8',buffering=1);sys.stderr=sys.stdout
        worker()
    elif args.modo=='report':
        try:audit()
        except Exception:log('error_auditoria_informe',error=traceback.format_exc())
        report(final=True)
    elif args.modo=='audit':audit();report()
    elif args.modo=='prepare':prepare_visual()
    elif args.modo=='commit':commit_visual()
    else:print(json.dumps(checkpoint(),ensure_ascii=True))
