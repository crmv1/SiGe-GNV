"""Informe y baseline independientes de la API, con SHA y auditoria trazable."""
import json,os,sys,time,sqlite3
from pathlib import Path
from datetime import datetime
from io_entrenamiento import atomic_json,commit,temporary_for
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
REPO=Path(__file__).resolve().parents[2]
CONFIG=Path(os.environ.get('SIGE_GNV_MISION_CONFIG',ROOT/'mision-nocturna-activa.json'))
CFG=json.loads(CONFIG.read_bytes())
STATE=Path(CFG['estado']);STATE.mkdir(parents=True,exist_ok=True)
REPORT=REPO/CFG['informe'];MODELS=CFG['vehiculos']

def manual_revision_sha():
    result={model:set() for model in MODELS}
    path=ROOT/'decisiones.sqlite'
    if not path.is_file():return result
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=30) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='identidad_revision'").fetchone():
            for model,sha in db.execute("SELECT modelo,sha FROM identidad_revision WHERE decision='correcto'"):
                if model in result:result[model].add(sha)
    return result

def cut():
    import mision_validacion_codex as m
    m.MODELS=MODELS;m.STATE=STATE/'auditor';m.STATE.mkdir(exist_ok=True)
    snap=m.snapshot()
    if not (m.STATE/'baseline.json').exists():atomic_json(m.STATE/'baseline.json',snap)
    audit=m.audit()
    for model,row in snap['por_modelo'].items():
        row['elegibles_tecnicas']=audit['por_modelo'][model]['finales']
        row['elegibles_entrenamiento']=audit['por_modelo'][model]['disponibles_entrenamiento']
        row['elegibles_sha']=[r['sha256'] for r in audit['elegibles'] if r['modelo']==model and not r['reservada_evaluacion']]
    atomic_json(STATE/'corte-actual.json',snap)
    return snap,audit
def run():
    error=''
    try:current,audit=cut()
    except Exception as e:
        error=type(e).__name__+': '+str(e)
        current=json.loads((STATE/'corte-actual.json').read_bytes());audit={}
    basefile=STATE/'baseline.json'
    manual_current=manual_revision_sha()
    current['aprobaciones_revision_sha']={model:sorted(values) for model,values in manual_current.items()}
    if not basefile.exists():atomic_json(basefile,current)
    base=json.loads(basefile.read_bytes())
    provisional='--provisional' in sys.argv or '--init' in sys.argv
    close_at=datetime.fromisoformat(CFG['fin'])
    lines=[f'# Informe Codex ? {close_at:%d/%m/%Y %H:%M} Bolivia','',f'Corte: {current["fecha"]}. Estado: '+('provisional' if provisional else 'cierre programado')+'.',f'Inicio medido: {base["fecha"]}. Plazo: {CFG["fin"]}. Generador sin API.','',
      '| Vehiculo | Verificadas inicial/final | Documentadas inicial/final | Elegibles entrenamiento inicial/final | Nuevas SHA elegibles | SHA retiradas | Faltan 500 |','|---|---:|---:|---:|---:|---:|---:|']
    for model in MODELS:
        old=base['por_modelo'][model];now=current['por_modelo'][model]
        before=set(old['elegibles_sha']);after=set(now['elegibles_sha'])
        lines.append(f'| {model} | {old["publicadas"]}/{now["publicadas"]} | {len(old["documentadas_sha"])}/{len(now["documentadas_sha"])} | {len(before)}/{len(after)} | {len(after-before)} | {len(before-after)} | {max(0,500-len(after))} |')
    published={r['modelo']:r for r in json.loads((REPO/'docs/cotizador-dataset/progreso.json').read_bytes())}
    lines+=['','| Vehiculo | Identidades humanas aceptadas (votos preservados) | Certificadas completas segun publicador |','|---|---:|---:|']
    for model in MODELS:
        p=published[model];lines.append(f'| {model} | {p.get("identidades_humanas_aceptadas",len(current["por_modelo"][model]["humanas_correctas_sha"]))} | {p.get("certificadas_completas",0)} |')
    lines+=['','## Consolidado de diez vehiculos','','Corte oficial compartido, deduplicado por el publicador. Las cantidades globales incluyen trabajo previo y de otros agentes; no se atribuyen a Codex. Elegibilidad de las clases ajenas no recalculada por Codex.','','| Modelo | Responsable nocturno | Verificadas | Certificadas completas | Elegibles entrenamiento auditadas por Codex |','|---|---|---:|---:|---:|']
    for model in ['Toyota Corolla','Toyota Hiace','Toyota Vitz','Suzuki Swift','Suzuki Alto','Mazda Familia','Nissan Sunny','Suzuki Carry','Toyota RAV4','Hyundai Accent']:
        p=published.get(model,{})
        owner='Codex' if model in MODELS else ('Kilo' if model in ['Toyota Hiace','Toyota Vitz','Suzuki Swift'] else 'sin asignacion Codex')
        eligible=current['por_modelo'][model]['elegibles_entrenamiento'] if model in MODELS else 'no auditado'
        lines.append(f'| {model} | {owner} | {p.get("verificadas",0)} | {p.get("certificadas_completas",0)} | {eligible} |')
    publication_db=REPO/'docs/cotizador-dataset/publicaciones.sqlite'
    manual_pending={}
    manual_new={}
    if publication_db.is_file():
        with sqlite3.connect(publication_db.as_uri()+'?mode=ro',uri=True,timeout=30) as trace:
            latest=trace.execute('SELECT id FROM cortes ORDER BY fecha DESC LIMIT 1').fetchone()
            official={m:set() for m in MODELS}
            if latest:
                for model,sha in trace.execute('SELECT modelo,sha FROM verificadas WHERE corte=?',(latest[0],)):
                    if model in official:official[model].add(sha)
            for model in MODELS:
                current_human=set(current['aprobaciones_revision_sha'][model])
                initial_human=set(base.get('aprobaciones_revision_sha',{}).get(model,[]))
                manual_pending[model]=len(current_human-official[model])
                manual_new[model]=len(current_human-initial_human)
    lines+=['','## Aprobaciones humanas cotejadas por SHA','','No se vuelven a clasificar los SHA aprobados. Se cuentan como reflejadas solo si el mismo SHA y modelo aparecen en el ?ltimo corte del publicador.','',
      '| Vehiculo | Aprobaciones manuales iniciales | Aprobaciones nuevas en la misi?n | Aprobaciones sin reflejar en ?ltimo corte |','|---|---:|---:|---:|']
    for model in MODELS:
        initial=len(base.get('aprobaciones_revision_sha',{}).get(model,[]))
        lines.append(f'| {model} | {initial} | {manual_new.get(model,"no auditado")} | {manual_pending.get(model,"no auditado")} |')
    events=[]
    with (ROOT/'validacion-codex.log').open(encoding='utf-8-sig') as f:
        for line in f:
            try:
                e=json.loads(line.lstrip('\ufeff'))
                if datetime.fromisoformat(e['fecha'].replace('Z','+00:00')).timestamp()>=base['epoch']:events.append(e)
            except (ValueError,KeyError,TypeError):pass
    with sqlite3.connect((ROOT/'reservas-revision.sqlite').as_uri()+'?mode=ro',uri=True,timeout=30) as db:
        own=db.execute("SELECT sha,modelo,decision,fecha FROM identidad_ia WHERE propietario LIKE 'codex:%' AND fecha>=? UNION ALL SELECT sha,modelo,decision,fecha FROM identidad_ia_revisiones WHERE propietario LIKE 'codex:%' AND fecha>=? ORDER BY fecha",(base['epoch'],base['epoch'])).fetchall()
    latest={(m,s):d for s,m,d,t in own if m in MODELS}
    decisions={d:sum(value==d for value in latest.values()) for d in ('correcto','incorrecto','dudoso')}
    downloaded=set()
    for manifest in (ROOT/'entrada').glob('codex-nocturna-openverse-*/para_revision.csv'):
        import csv
        for r in csv.DictReader(manifest.open(encoding='utf-8-sig',newline='')):
            try:
                if (manifest.parent/r['archivo']).stat().st_ctime>=base['epoch']:downloaded.add(r['sha256'])
            except (OSError,KeyError):pass
    lines+=['',f'Revisiones individuales nuevas de Codex por SHA (ultima decision de la noche): {json.dumps(decisions)}. Son votos IA, nunca votos humanos inventados.',
      f'Descargas propias: {len(downloaded)} SHA unicos creados durante la mision en carpetas de entrada de Codex. No se equiparan a elegibles.',
      f'Huellas nuevas registradas: {sum(sum(e.get("por_modelo",{}).values()) for e in events if e.get("evento")=="huellas_reales")}. Lotes documentales cerrados: {sum(e.get("evento")=="lote_productivo" for e in events)}. Documentos confirmados nuevos por SHA se comparan en baseline/corte; no se atribuyen los cambios de Kilo a Codex.',
      f'Errores recuperables registrados: {sum("error" in e.get("evento","") for e in events)}. Tiempo de lotes locales medido: {sum(e.get("segundos",0) for e in events if e.get("evento")=="lote_productivo"):.1f} s; no equivale a todo el tiempo transcurrido.']
    lines+=['','Verificadas publicadas, identidades aceptadas, documentadas, certificadas completas y elegibles para entrenamiento son estados distintos. La auditoria tecnica conserva identidades IA heredadas: no certifica vehiculos fisicos distintos ni convierte predicciones en votos humanos. Se retienen reservas de evaluacion y vecinos pHash. Los deltas globales no se atribuyen enteramente a Codex.','',
      'Completados: '+(', '.join(m for m in MODELS if current['por_modelo'][m]['elegibles_entrenamiento']>=500) or 'ninguno')+'.',
      '', 'Procesamiento, rechazos, dudosas, duplicados, documentacion y errores: registros por SHA en SQLite, validacion-codex.log, productivo.log, GPU.json y supervisor-codex-nocturna-20261204/supervisor.log. No se entreno ni publico un modelo.']
    incident=STATE/'auditoria-161-resumen.json'
    if incident.exists():
        v=json.loads(incident.read_bytes());lines+=['','## Auditoria urgente de 161 bajas','','| Modelo | Antes de correccion | Despues | Recuperacion neta |','|---|---:|---:|---:|']
        for model,r in v.get('por_modelo',{}).items():
            if 'antes_correccion' in r:lines.append(f'| {model} | {r["antes_correccion"]} | {r["despues_correccion"]} | {r["neto"]} |')
        lines+=['',v.get('correccion',v.get('causa','')),f'Votos humanos eliminados/cambiados desde el respaldo de auditoria: {v.get("votos_humanos_eliminados",0)}/{v.get("votos_humanos_cambiados",0)}. Copias digitales confirmadas mantenidas fuera: {v.get("copias_confirmadas_excluidas",0)}.',v.get('limite_prueba',''),'Detalle individual, motivos y SHA: auditoria-161.csv. Los casos sin prueba historica se mantienen pendientes.']
    else:lines+=['','Auditoria de 161 bajas en curso; no se restauran contadores sin evidencia por SHA.']
    lines+=['','Baseline, cierre y causas por SHA: '+str(STATE)+'. Reservas de entrenamiento y certificacion se mantienen separadas.']
    lines+=['','## Continuidad y recuperacion local','']
    for name in ['supervisor.json','checkpoint-productivo.json','GPU.json','informe-estado.json']:
        path=STATE/name
        if path.exists():
            item=json.loads(path.read_bytes())
            detail={k:v for k,v in item.items() if k in ('pid','trabajador','vivo','fecha','actualizado','estado','codigo','publicacion_codigo','proximo_lote','fin','api_utilizada','error')}
            lines.append(name+': '+json.dumps(detail,ensure_ascii=False)+'.')
    quota_log=STATE/'codex-supervisor.log'
    schedule=STATE/'tareas-actuales.json'
    if schedule.exists():
        lines+=['','Ultima verificacion de tareas (no equivale a una consulta al planificador al cierre):',*[(str(t['nombre'])+': '+str(t['estado'])+'; proxima '+str(t['proxima'])) for t in json.loads(schedule.read_text(encoding='utf-8-sig'))]]
    if quota_log.exists():
        incidents=[line for line in quota_log.read_text(encoding='utf8').splitlines() if any(term in line for term in ('Cuota agotada','Límite del proveedor','reset UTC','Supervisor listo'))]
        lines+=['','Eventos de cuota y arranque (registro local; sin inferir agotamientos ausentes):',*(incidents or ['No hay agotamientos registrados.'])]
    lines+=['','Proximos pasos: resolver vecinos pHash sin prueba suficiente, completar procedencia y fechas de fabricacion, revisar identidades con evidencia nueva y continuar los cuatro deficits. No forzar recuperaciones para alcanzar metas.']
    lines+=['','Componentes modificados por esta intervencion: progreso.py, decisiones_ia.py, reservas_revision.py, mision_validacion_codex.py, nocturna_productiva_codex.py, nocturna_codex_supervisor.cjs, informe_nocturno_codex.py, supervisor_nocturno_codex.py, integridad_fotos.py, vision_nocturna_codex.py, fuentes_nocturna_codex.py, reprogramar_cuota_nocturna.ps1 y scripts de auditoria/pruebas; GEMINI.md y documentos de continuidad. Datos derivados: publicaciones.sqlite, integridad-fotos.sqlite, pruebas de copias y estado nocturna-codex-20261204. Los demas cambios pendientes del repositorio no se atribuyen a esta mision.']
    if error:lines+=['','Error local al recalcular: '+error+'. Se conserva el ultimo corte real con su fecha; no se inventan contadores.']
    temp=temporary_for(REPORT);temp.write_text('\n'.join(lines)+'\n',encoding='utf8');commit(temp,REPORT)
    atomic_json(STATE/'informe-estado.json',dict(fecha=time.time(),api_utilizada=False,auditoria=not bool(error),error=error,provisional=provisional,informe=str(REPORT)))
    print(json.dumps({m:{k:current['por_modelo'][m][k] for k in ('publicadas','elegibles_tecnicas','elegibles_entrenamiento')} for m in MODELS},ensure_ascii=False))
if __name__=='__main__':run()
