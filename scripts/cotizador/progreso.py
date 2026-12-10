"""Genera un corte auditable del corpus; una descarga nunca equivale a una revisión."""
import argparse
import csv
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from dataset import LABELS
from hitos import MIN_GROUPS, PILOT, next_milestone
from decisiones_ia import exclusions, individual_acceptances, human_acceptances, ai_identity_acceptances,resource_resolutions,identity_votes
from grupos_pares import read as pair_votes, resolve as resolve_pairs


def acquire_progress_lock(lock,timeout=60):
    import msvcrt
    deadline=time.monotonic()+timeout
    while True:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            return True
        except OSError as exc:
            if exc.errno not in (13,36):
                raise
            if time.monotonic()>=deadline:
                return False
            time.sleep(min(.2,max(0,deadline-time.monotonic())))


def base_state(args):
    """Huella de los manifiestos que fijan los contadores del corte.

    Se calcula sin bloqueo y se vuelve a comprobar bajo el bloqueo: si cambió
    mientras se preparaba el corte, se rehace la preparación en vez de
    publicar números que ya no corresponden.
    """
    state={}
    for path in list(args.manifiestos)+([args.particiones] if args.particiones else []):
        try:
            st=path.stat(); state[str(path)]=(st.st_size,st.st_mtime_ns)
        except OSError:
            state[str(path)]=None
    return state


def report(args):
    """Publica un corte sin mantener el bloqueo durante la auditoría larga.

    Orden: preparación de solo lectura fuera del bloqueo, verificación del
    estado base y escritura atómica dentro. Si la preparación no cabe en el
    tiempo de bloqueo disponible se aplaza con 75 sin tocar nada.
    """
    args.destino.mkdir(parents=True,exist_ok=True)
    if os.name != 'nt':
        return write_report(args)
    for intento in range(4):
        previo=base_state(args)
        preparado=prepare(args)
        with (args.destino/'.progreso.lock').open('a+b') as lock:
            if not acquire_progress_lock(lock):
                print('Publicación aplazada: otro publicador conserva el bloqueo. Decisiones persistidas intactas.')
                raise SystemExit(75)
            if base_state(args)!=previo:
                continue   # los manifiestos cambiaron: se prepara otra vez sin bloqueo
            return commit_report(args,*preparado)
    print('Publicación aplazada: el consolidado cambió durante la preparación; no se escribió ningún corte.')
    raise SystemExit(75)


def write_report(args):
    return commit_report(args,*prepare(args))


def prepare(args):
    """Auditoría completa de solo lectura; no escribe ni toma bloqueos."""
    models={label:{} for label in LABELS}
    scanned={label:0 for label in LABELS}
    for path in args.manifiestos:
        with path.open(encoding='utf-8-sig',newline='') as source:
            for r in csv.DictReader(source):
                label=r.get('modelo')
                if label not in models or not r.get('fuente'): continue
                scanned[label]+=1
                key=r.get('fuente','').rstrip('/')
                previous=models[label].get(key)
                if not previous or (r.get('archivo') and not previous.get('archivo')): models[label][key]=r
    validated={label:{} for label in LABELS}
    if args.particiones:
        dataset=json.loads(args.particiones.read_text(encoding='utf8'))
        for split in ('train','val','test'):
            for row in dataset[split]:
                if row['modelo'] in validated and row.get('revisada')=='si':
                    validated[row['modelo']][row['fuente'].rstrip('/')]=row
    fichas=json.loads(args.fichas.read_text(encoding='utf-8-sig')) if args.fichas else []
    decisions = {}
    reassigned=set()
    pair_records=[]
    for path in args.decisiones:
        with path.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                decisions[(row['modelo'],row['fuente'].rstrip('/'))]=row['decision']
    if args.panel and args.panel.is_file():
        with closing(sqlite3.connect(args.panel.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            pair_records=pair_votes(db)
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='decisiones'").fetchone():
                panel={(m,sha):(decision,gen,group) for m,sha,decision,gen,group in db.execute('SELECT modelo,sha,decision,generacion,grupo FROM decisiones')}
                for m,entries in models.items():
                    for key,row in entries.items():
                        if (m,row.get('sha256')) not in panel: continue
                        decision,gen,group=panel[m,row['sha256']]
                        decisions[m,key]=decision
                        if decision=='aprobada':
                            validated[m][key]=dict(row,generacion=gen,grupo=group,confirmada_en_panel=True)
                        elif decision.startswith('aprobada:') and decision[9:] in validated:
                            confirmed=decision[9:]
                            reassigned.add((m,key))
                            validated[confirmed][key]=dict(row,modelo=confirmed,generacion=gen,grupo=group,confirmada_en_panel=True)
    inventory = [row for entries in models.values() for row in entries.values()]
    for row in individual_acceptances(inventory, args.manifiestos[0].parent).values():
        label, key = row['modelo'], row['fuente'].rstrip('/')
        if (label, key) not in decisions:
            validated[label].setdefault(key, row)
    human,issues=human_acceptances(inventory,args.manifiestos[0].parent)
    for row in human.values():
        label,key=row['modelo'],row['fuente'].rstrip('/')
        if (label,key) not in decisions:
            validated[label].setdefault(key,row)
    reviewed_ai,_=ai_identity_acceptances(inventory,args.manifiestos[0].parent)
    for row in reviewed_ai.values():
        label,key=row['modelo'],row['fuente'].rstrip('/')
        if (label,key) not in decisions:
            validated[label].setdefault(key,row)
    physical,duplicates,_=resolve_pairs(pair_records,[(row.get('sha256'),row.get('grupo'))
                                       for files in validated.values() for row in files.values()])
    _,resource_copies=resource_resolutions(args.manifiestos[0].parent,inventory)
    duplicates.update(resource_copies)
    human_votes=identity_votes(args.manifiestos[0].parent)
    evaluated={}
    if args.experimentos:
        for milestones in args.experimentos.glob('*/run/hitos.json'):
            if (milestones.parent/'metrics.json').is_file():
                for label, point in json.loads(milestones.read_text(encoding='utf8')).items():
                    evaluated[label]=max(point,evaluated.get(label,0))
    result=[]
    approved_trace={}
    manifest_path=args.manifiestos[0].parent/'manifiesto-entrenamiento-10.json'
    canonical=None
    if manifest_path.is_file():
        candidate=json.loads(manifest_path.read_bytes())
        actual_sha=hashlib.sha256(args.manifiestos[0].read_bytes()).hexdigest()
        if candidate.get('consolidado_sha256')==actual_sha:
            canonical=candidate
    rejected_ai=exclusions()
    identity_records={}
    identity_path=args.manifiestos[0].parent/'identidad-inventario.json'
    if identity_path.is_file():
        identity_records={r['sha256']:r for r in json.loads(identity_path.read_bytes())}
    experimental={}
    experimental_path=args.manifiestos[0].parent/'experimentos-semisupervisados/provisionales.csv'
    if experimental_path.is_file():
        with experimental_path.open(encoding='utf-8-sig',newline='') as stream:
            experimental={r['sha256']:r['estado_etiqueta'] for r in csv.DictReader(stream)}
    for label, entries in models.items():
        approved={key:dict(row,grupo=physical.get(row.get('sha256'),row.get('grupo')))
                  for key,row in validated[label].items() if row.get('sha256') not in duplicates}
        approved_trace[label]=list(approved.values())
        retained={k for k in entries if (label,k) not in reassigned}
        downloaded={k for k in retained if entries[k].get('archivo')} | set(approved)
        records=[f for f in fichas if f['modelo']==label]
        discarded={k for k,r in entries.items() if k in downloaded and k not in approved and
                   ((label,r.get('sha256')) in rejected_ai or r.get('sha256') in duplicates
                    or r.get('revisada')=='descartada' or decisions.get((label,k))=='descartada')}
        pending=downloaded-set(approved)-discarded
        high=sum(experimental.get(entries[k].get('sha256'))=='alta_confianza_ia' for k in pending)
        provisional=sum(experimental.get(entries[k].get('sha256'))=='provisional_ia' for k in pending)
        identities={entries[k].get('sha256') for k in downloaded if k in entries
                    and identity_records.get(entries[k].get('sha256'),{}).get('identidad_validada')
                    and identity_records.get(entries[k].get('sha256'),{}).get('procedencia_autorizada')}
        identities.update(row['sha256'] for row in approved.values()
                          if row.get('metodo_revision')=='humano_identidad_documentada')
        generations=sorted({r['generacion'] for r in approved.values() if r.get('generacion')})
        independent_groups={r['grupo'] for r in approved.values() if r.get('grupo')}
        confirmed_groups={r['grupo'] for r in approved.values() if r.get('grupo') and r.get('confirmada_en_panel')}
        training='piloto activo' if label in {'Toyota Corolla','Toyota RAV4'} else 'experimental histórico' if label=='Nissan Sentra' else 'pendiente'
        if label in evaluated:
            milestone=f'hito experimental evaluado {evaluated[label]}'
            training=f'{training} · {milestone}' if training=='piloto activo' else milestone
        completed=max(evaluated.get(label,0),PILOT.get(label,0))
        next_point=next_milestone(completed)
        result.append(dict(modelo=label,encontradas=len(retained|set(approved)),descargadas=len(downloaded),
                           candidatas=len(pending),
                           verificadas=len(approved),
                           identidades_humanas_aceptadas=sum(m==label and d=='correcto' for (m,s),d in human_votes.items()),
                           identidades_humanas_retenidas=sum(m==label and d=='correcto' and s not in {r.get('sha256') for r in approved.values()} for (m,s),d in human_votes.items()),
                           certificadas_completas=sum(row.get('certificacion_completa',True) for row in approved.values()),
                           verificadas_identidad_humana_documentada=sum(row.get('metodo_revision')=='humano_identidad_documentada' for row in approved.values()),
                           verificadas_identidad_ia_documentada=sum(row.get('metodo_revision')=='ia_identidad_documentada' for row in approved.values()),
                           identidad_validada_procedencia_sha=len(identities),
                           verificadas_en_panel=sum(bool(row.get('confirmada_en_panel')) for row in approved.values()),
                           verificadas_ia_individual=sum(row.get('metodo_revision')=='ia_individual' for row in approved.values()),
                           verificadas_automaticas=sum(row.get('metodo_revision')=='ia_regla_calibrada_documentada' for row in approved.values()),descartadas=len(discarded),
                           descartadas_ia=sum((label,entries[k].get('sha256')) in rejected_ai for k in discarded),
                           registros_repetidos=scanned[label]-len(entries),pendientes=len(pending),
                           alta_confianza_ia=high,provisionales_ia=provisional,
                           pendientes_sin_etiqueta_experimental=len(pending)-high-provisional,
                           cumplimiento_pct=round(100*len(approved)/1000,2),generaciones='; '.join(generations),
                           grupos_registrados=len(independent_groups),grupos_confirmados_en_panel=len(confirmed_groups),
                           faltan_para_primer_hito=max(0,100-len(approved)),
                           hito_evaluado=completed,siguiente_hito=next_point,
                           faltan_para_hito=max(0,next_point-len(approved)) if next_point else 0,
                           faltan_grupos_para_hito=max(0,MIN_GROUPS-len(independent_groups)) if next_point else 0,
                           entrenamiento=training,
                           fichas=len(records) if args.fichas else None,fichas_verificadas=sum(f['verificada'] for f in records) if args.fichas else None))
    for row in result:
        entry=(canonical or {}).get('por_modelo',{}).get(row['modelo'],{})
        row.update(elegibles_entrenamiento_sha=entry.get('total'),
            elegibles_train_sha=entry.get('train'),elegibles_val_sha=entry.get('val'),
            elegibles_test_sha=entry.get('test'),
            faltan_para_500_entrenamiento=entry.get('faltan'),
            estado_manifiesto_entrenamiento=(canonical or {}).get('estado','ausente_o_stale'))
    return result,approved_trace,issues


def commit_report(args,result,approved_trace,issues):
    """Escritura atómica del corte: es lo único que corre bajo el bloqueo."""
    if getattr(args,'solo_auditoria',False):
        return result,approved_trace,issues
    issue_path=args.manifiestos[0].parent/'aprobaciones-humanas-pendientes.json'
    temp=issue_path.with_suffix('.tmp')
    temp.write_text(json.dumps(issues,ensure_ascii=False,indent=2),encoding='utf8')
    temp.replace(issue_path)
    # Cada corte conserva sus SHA bajo el mismo bloqueo del publicador oficial.
    trace=args.destino/'publicaciones.sqlite'
    with sqlite3.connect(trace,timeout=30) as history:
        history.execute('CREATE TABLE IF NOT EXISTS cortes (id TEXT PRIMARY KEY,fecha REAL,pid INTEGER,manifiestos TEXT)')
        history.execute('CREATE TABLE IF NOT EXISTS verificadas (corte TEXT,modelo TEXT,sha TEXT,fuente TEXT,metodo TEXT,PRIMARY KEY(corte,modelo,sha,fuente))')
        cut_id=f'{time.time_ns()}-{os.getpid()}'
        history.execute('INSERT INTO cortes VALUES (?,?,?,?)',(cut_id,time.time(),os.getpid(),json.dumps([str(p) for p in args.manifiestos])))
        history.executemany('INSERT OR IGNORE INTO verificadas VALUES (?,?,?,?,?)',[(cut_id,model,row.get('sha256',''),row.get('fuente',''),row.get('metodo_revision','historica_o_panel')) for model,rows in approved_trace.items() for row in rows])
    staged_csv=args.destino/'progreso.csv.tmp'
    for row in result:
        if row['descargadas']!=row['verificadas']+row['pendientes']+row['descartadas']:
            raise ValueError('Contadores incompatibles para '+row['modelo'])
        if row['pendientes']!=row['alta_confianza_ia']+row['provisionales_ia']+row['pendientes_sin_etiqueta_experimental']:
            raise ValueError('Niveles experimentales incompatibles para '+row['modelo'])
    with staged_csv.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,list(result[0])); writer.writeheader(); writer.writerows(result)
    staged_csv.replace(args.destino/'progreso.csv')
    staged=args.destino/'progreso.tmp'
    staged.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    staged.replace(args.destino/'progreso.json')
    print(f'{len(result)} clases; {sum(r["verificadas"] for r in result)} fotos verificadas en el corpus; {sum(r["pendientes"] for r in result)} pendientes en el corte.')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('destino',type=Path); p.add_argument('manifiestos',type=Path,nargs='+')
    p.add_argument('--particiones',type=Path); p.add_argument('--fichas',type=Path)
    p.add_argument('--decisiones',type=Path,nargs='+',default=[])
    p.add_argument('--panel',type=Path)
    p.add_argument('--experimentos',type=Path)
    report(p.parse_args())
