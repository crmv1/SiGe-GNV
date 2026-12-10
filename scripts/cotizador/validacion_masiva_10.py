"""Revisión automática completa, con evidencia y versiones, sin alterar votos humanos.

Las aceptaciones de esta regla son etiquetas IA para entrenamiento, no referencias
independientes de evaluación ni certificaciones de vehículo físico.
"""
import os
import argparse
import csv
import hashlib
import json
import math
import msvcrt
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from collections import Counter,defaultdict
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path

from PIL import Image
from calibrar_aceptacion import signals,scores_for,passes
from decisiones_ia import identity_votes,evaluation_holds,visual_identity_reviews,records
from dataset import perceptual_bands
from io_entrenamiento import atomic_json
from openverse_flickr import license_matches
from prioritario_10 import PROVISIONAL
from reservas_revision import claim,finish
from revision_local import quality_flags

REPO=Path(__file__).resolve().parents[2]
RULE='codex-consenso-documentado-1980-v3-cotejo-visual-y-fecha'
OWNER='codex:regla-calibrada:20261202'
MARGIN=(1.,1.)
_mission = Path(os.environ.get('SIGE_GNV_MISION_CONFIG', ''))
_configured_models = json.loads(_mission.read_bytes()).get('vehiculos', []) if _mission.is_file() else []
ASSIGNED = _configured_models or ['Toyota Corolla','Hyundai Accent','Toyota Hiace','Suzuki Alto',
    'Toyota RAV4','Mazda Familia','Suzuki Swift','Toyota Vitz','Nissan Sunny','Suzuki Carry']
BATCH_CALLBACK=None
EXCLUDE=re.compile(r'\b(interior|dashboard|steering|engine|mechanical part|repuesto|miniature|miniatura|diecast|toy car|scale model|brochure|drawing|rendering|generated|concept|prototype)\b',re.I)
START={'Hyundai Accent':1994,'Suzuki Swift':1983,'Toyota Vitz':1999,'Toyota RAV4':1994,
       'Toyota Corolla':1966,'Toyota Hiace':1967,'Suzuki Alto':1979,'Mazda Familia':1963,
       'Nissan Sunny':1966,'Suzuki Carry':1961}


def wilson(successes,n):
    if not n:return 0.
    z=1.96;p=successes/n
    return (p+z*z/(2*n)-z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)))/(1+z*z/n)


def run(root,out):
    out.mkdir(parents=True,exist_ok=True)
    inventory={}
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as stream:
        for row in csv.DictReader(stream):inventory[row['sha256']]=row
    humans=identity_votes(root)
    human_sha={sha for _,sha in humans}
    engines,detector=signals(root)
    original_ai=visual_identity_reviews(root)
    with closing(sqlite3.connect((root/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        docs={sha:json.loads(value) for sha,value in db.execute('SELECT sha,evidence FROM expedientes')}
    # The rule was fixed before opening these outcomes. Doubt counts as a failure.
    calibration=[]
    by_class=defaultdict(Counter)
    for (label,sha),decision in humans.items():
        if label not in PROVISIONAL:continue
        if passes(scores_for(dict(modelo=label,sha256=sha),engines,detector),MARGIN):
            calibration.append(decision=='correcto')
            by_class[label]['n']+=1;by_class[label]['correctas']+=decision=='correcto'
    calibration_report=dict(regla=RULE,margenes=MARGIN,n=len(calibration),correctas=sum(calibration),
        limite_wilson_95=wilson(sum(calibration),len(calibration)),por_modelo=dict(by_class),
        limitacion='Muestra humana existente seleccionada; no garantiza independencia por vehículo ni precisión por clase. IA solo entrenamiento.')
    enabled=len(calibration)>=100 and wilson(sum(calibration),len(calibration))>=.95
    calibration_report['aceptacion_habilitada']=enabled
    atomic_json(out/'calibracion.json',calibration_report)
    reserved=set(evaluation_holds())
    for path in (REPO/'docs/cotizador-dataset').glob('prioritario-10-*/splits.json'):
        data=json.loads(path.read_bytes())
        reserved.update(r['sha256'] for part in ('val','test') for r in data[part])
    for path in (REPO/'docs/cotizador-dataset').glob('prioritario-10-*/reserva-nueva-pendiente.json'):
        reserved.update(r['sha256'] for r in json.loads(path.read_bytes())['fotos'])
    # Resolve near hashes as a hold, never invent a physical group or duplicate vote.
    bands=defaultdict(list)
    for sha,row in inventory.items():
        try:value=int(row.get('phash',''),16)
        except ValueError:continue
        for key in perceptual_bands(value):bands[key].append((sha,value))
    def neighbor(row):
        try:value=int(row.get('phash',''),16)
        except ValueError:return 'sin_phash'
        for key in perceptual_bands(value):
            for other,ph in bands[key]:
                if other!=row['sha256'] and (ph^value).bit_count()<=4:return other
        return None
    # Calibrate the complete acceptance rule, not scores alone. Ground-truth
    # decisions are read only after all documentary/quality filters are applied.
    full_sample=[];full_classes=defaultdict(Counter)
    reference_votes=dict(humans)
    visual_reference=set()
    reference_file=REPO/'docs/cotizador-dataset/calibracion-visual-20261202/referencias-visuales.csv'
    for ref in records(reference_file):
        key=(ref['modelo'],ref['sha256'])
        if ref.get('calibracion_independiente')=='si' and key not in reference_votes:
            reference_votes[key]=ref['decision'];visual_reference.add(key)
    calibration_quality=sqlite3.connect(root/'calidad.sqlite',timeout=30)
    accepted_reference_origins=Counter()
    for (label,sha),decision in reference_votes.items():
        row=inventory.get(sha)
        if label not in PROVISIONAL or not row:continue
        if not passes(scores_for(row,engines,detector),MARGIN):continue
        if not docs.get(sha,{}).get('documentos_confirmados'):continue
        if not row.get('autor') or not row.get('fuente','').startswith('https://') or not license_matches(row.get('licencia',''),row.get('licencia_url','')):continue
        text=row.get('titulo','').replace('_',' ')
        folder=docs[sha].get('indice_original',{}).get('folder','')
        years=[int(y) for y in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)',text+' '+folder)]
        if not years and label not in START:continue
        if years and (any(y<1980 for y in years) or not any(max(1980,START.get(label,1980))<=y<=2026 for y in years)):continue
        if label=='Suzuki Carry' and re.search(r'main street|downtown|messe|festival|show',text,re.I) and not re.search(r'^(?:File:)?(?:19|20)\d{2}\s+Suzuki',text,re.I) and not folder:continue
        if EXCLUDE.search(text) or neighbor(row):continue
        try:
            if quality_flags(Path(row['archivo']),calibration_quality):continue
            with Path(row['archivo']).open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()!=sha:continue
        except (OSError,ValueError):continue
        full_sample.append(decision=='correcto')
        accepted_reference_origins['ia_visual_independiente_de_CLIP' if (label,sha) in visual_reference else 'humana']+=1
        full_classes[label]['n']+=1;full_classes[label]['correctas']+=decision=='correcto'
    calibration_quality.commit();calibration_quality.close()
    # La precisión se mide por vehículo. Una clase con pocas referencias no
    # hereda la calibración de otra clase, aunque el total global sea grande.
    enabled_by_class={label: (full_classes[label]['n']>=100 and
        wilson(full_classes[label]['correctas'],full_classes[label]['n'])>=.95)
        for label in ASSIGNED}
    enabled=any(enabled_by_class.values())
    class_report={label:dict(full_classes[label],limite_wilson_95=wilson(
        full_classes[label]['correctas'],full_classes[label]['n']),
        aceptacion_habilitada=enabled_by_class[label]) for label in ASSIGNED}
    calibration_report.update(regla=RULE,n=len(full_sample),correctas=sum(full_sample),
        limite_wilson_95=wilson(sum(full_sample),len(full_sample)),por_modelo=class_report,
        aceptacion_habilitada=enabled,aceptacion_habilitada_por_modelo=enabled_by_class,
        filtros_calibrados='consenso+documentación+fecha+licencia+integridad+calidad+pHash; umbral independiente por vehículo')
    calibration_report['origenes']=dict(accepted_reference_origins)
    calibration_report['limitacion']='Referencias humanas y cotejos visuales IA distintos de CLIP/SigLIP. Dependencia física no descartada; estimación por foto, nunca prueba final del modelo.'
    atomic_json(out/'calibracion.json',calibration_report)
    # El panel calcula las elegibles directamente desde sus votos, manifiestos
    # y validaciones íntegras. No usar progreso.json, que puede estar atrasado.
    from revision_masiva import eligible_rows
    eligible=Counter(r['modelo'] for r in eligible_rows(root).values())
    rows=[r for s,r in inventory.items() if r['modelo'] in ASSIGNED and s not in human_sha and s not in reserved
          and r.get('revisada') not in ('si','descartada')
          and not(original_ai.get(s,{}).get('decision')=='incorrecto')]
    rows=[r for r in rows if eligible.get(r['modelo'],0)<500]
    rows.sort(key=lambda r:(ASSIGNED.index(r['modelo']),r['sha256']))
    db=sqlite3.connect(root/'reservas-revision.sqlite',timeout=30)
    db.execute('CREATE TABLE IF NOT EXISTS validacion_automatica (sha TEXT, firma TEXT, modelo TEXT, decision TEXT, evidencia TEXT, metodo TEXT, integridad TEXT, fecha REAL, PRIMARY KEY(sha,firma))')
    db.commit()
    previous={(s,f) for s,f in db.execute('SELECT sha,firma FROM validacion_automatica')}
    quality=sqlite3.connect(root/'calidad.sqlite',timeout=30)
    quality.execute('CREATE TABLE IF NOT EXISTS calidad (path TEXT,size INTEGER,mtime INTEGER,flags TEXT,PRIMARY KEY(path,size,mtime))')
    counts=Counter(); models=defaultdict(Counter); unchanged=0
    started=time.time()
    def state():
        atomic_json(out/'estado.json',dict(pid=__import__('os').getpid(),inicio=started,actualizado=time.time(),
            total_candidatas=len(rows),recorridas=sum(counts.values()),sin_cambios=unchanged,
            decisiones=dict(counts),por_modelo=dict(models),regla=RULE,calibracion_habilitada=enabled),critical=False)
    for offset in range(0,len(rows),200):
        batch=rows[offset:offset+200]
        owned=set(claim(root,OWNER,batch,limit=len(batch),ttl=1200))
        newly_processed=[]
        for row in batch:
            deadline=float(os.environ.get('SIGE_GNV_FIN_EPOCH','inf'))
            if time.time() >= deadline:
                break
            sha,label=row['sha256'],row['modelo']
            if sha not in owned:continue
            doc=docs.get(sha,{})
            signal=[e.get((sha,label)) for e in engines]
            signature=hashlib.sha256(json.dumps([RULE,enabled,row,signal,detector.get(sha),doc.get('documentos_confirmados'),doc.get('indice_original')],sort_keys=True).encode()).hexdigest()
            if (sha,signature) in previous:
                unchanged+=1;continue
            reasons=[];technical=[];integrity='';flags=[]
            score=scores_for(row,engines,detector)
            if not passes(score,MARGIN):reasons.append('consenso_o_margen_insuficiente')
            if not enabled_by_class.get(label,False):reasons.append('calibracion_por_vehiculo_insuficiente')
            if not doc.get('documentos_confirmados'):reasons.append('documentacion_sin_confirmar')
            if not row.get('autor') or not row.get('fuente','').startswith('https://') or not license_matches(row.get('licencia',''),row.get('licencia_url','')):
                reasons.append('licencia_autor_o_procedencia_incompletos')
            text=row.get('titulo','').replace('_',' ')
            folder=doc.get('indice_original',{}).get('folder','')
            year_text=text+' '+folder
            years=[int(y) for y in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)',year_text)]
            if not years and label not in START:reasons.append('anio_sin_evidencia')
            if years and (any(y<1980 for y in years) or not any(max(1980,START.get(label,1980))<=y<=2026 for y in years)):technical.append('anio_fuera_del_rango_documentado')
            if label=='Suzuki Carry' and re.search(r'main street|downtown|messe|festival|show',text,re.I) and not re.search(r'^(?:File:)?(?:19|20)\d{2}\s+Suzuki',text,re.I) and not folder:reasons.append('fecha_de_la_toma_no_es_fabricacion')
            if EXCLUDE.search(text):technical.append('titulo_indica_interior_pieza_miniatura_o_no_foto')
            near=neighbor(row)
            if near:reasons.append('posible_duplicado_o_huella_ausente')
            try:
                path=Path(row['archivo'])
                with path.open('rb') as stream:integrity=hashlib.file_digest(stream,'sha256').hexdigest()
                if integrity!=sha:technical.append('sha_no_coincide')
                flags=quality_flags(path,quality)
                if 'archivo ilegible' in flags:technical.append('archivo_ilegible')
                if flags:reasons.extend(flags)
            except (OSError,ValueError) as error:technical.append('archivo_no_disponible:'+type(error).__name__)
            # No classifier disagreement alone is treated as a verified negative.
            decision='excluida_tecnica' if technical else 'dudoso' if reasons else 'correcto'
            evidence=dict(metodo='ia_regla_calibrada',regla=RULE,clip=signal[0],siglip=signal[1],detector=detector.get(sha),
                documentos_confirmados=bool(doc.get('documentos_confirmados')),licencia=row.get('licencia'),
                fuente=row.get('fuente'),anio_evidencias=years,grupo_fisico_confirmado=False,
                phash_vecino=near,calidad=flags,motivos=reasons,exclusiones=technical,
                evaluacion_permitida=False,nota='Decisión automática; no inspección individual ni aprobación humana.')
            db.execute('INSERT OR IGNORE INTO validacion_automatica VALUES (?,?,?,?,?,?,?,?)',
                (sha,signature,label,decision,json.dumps(evidence,ensure_ascii=False),'ia_regla_calibrada',integrity,time.time()))
            counts[decision]+=1;models[label][decision]+=1
            newly_processed.append(sha)
        db.executemany('DELETE FROM reservas WHERE sha=? AND propietario=?',[(sha,OWNER) for sha in owned-set(newly_processed)])
        db.commit();quality.commit()
        finish(root,OWNER,newly_processed,'lote_automatico_registrado')
        state()
        if BATCH_CALLBACK:
            BATCH_CALLBACK(batch,counts,models)
        print(json.dumps(dict(lote=offset//200+1,recorridas=offset+len(batch),total=len(rows),decisiones=counts,sin_cambios=unchanged)),flush=True)
    state();db.close();quality.close()
    summary=dict(decisiones=dict(counts),por_modelo=dict(models),total=len(rows),sin_cambios=unchanged,
        segundos=time.time()-started,calibracion=calibration_report,completado=True)
    atomic_json(out/'resultado.json',summary)
    print(json.dumps(summary,ensure_ascii=True),flush=True)
    # Use the same publisher as the panel; its lock serializes concurrent updates.
    command=[sys.executable,str(Path(__file__).with_name('progreso.py')),str(REPO/'docs/cotizador-dataset'),
        str(root/'consolidado.csv'),'--particiones',str(root/'particiones.json'),'--panel',str(root/'decisiones.sqlite'),
        '--experimentos',str(root/'experimentos'),'--decisiones',str(REPO/'docs/cotizador-dataset/decisiones-visuales.csv')]
    result=subprocess.run(command,stdout=sys.stdout,stderr=sys.stderr)
    print(json.dumps(dict(publicacion_codigo=result.returncode,fecha=datetime.now(timezone.utc).isoformat())),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path);parser.add_argument('salida',type=Path)
    parser.add_argument('--continuo',action='store_true');parser.add_argument('--log',type=Path)
    parser.add_argument('--fin',help='Fin ISO-8601 de la misión; detiene la cola al vencer.')
    args=parser.parse_args()
    if args.log:
        sys.stdout=args.log.open('a',encoding='utf8',buffering=1);sys.stderr=sys.stdout
    if args.fin:
        deadline=datetime.fromisoformat(args.fin).timestamp()
        os.environ['SIGE_GNV_FIN_EPOCH']=str(deadline)
    else:
        deadline=float('inf')
    args.salida.mkdir(parents=True,exist_ok=True)
    (args.salida/'trabajador.pid').write_text(str(__import__('os').getpid()),encoding='ascii')
    with (args.datos/'validacion-codex-cinco.lock').open('a+b') as guard:
        guard.seek(0);msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        while time.time() < deadline:
            try:
                with (args.datos/'ciclo.lock').open('a+b') as lock:
                    lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                    run(args.datos,args.salida)
            except Exception:
                import traceback
                traceback.print_exc();print('Fallo recuperable: votos conservados; se reintentará.',flush=True)
            if not args.continuo:break
            time.sleep(60)
