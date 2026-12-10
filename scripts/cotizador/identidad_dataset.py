"""Inventario incremental de identidad validada, evidencia y evaluación reservada."""
import argparse
import csv
import json
import sqlite3
import time
import msvcrt
from collections import Counter
from pathlib import Path
from contextlib import closing
from urllib.parse import urlsplit

from calibrar_aceptacion import RULES, signals, scores_for, passes, measure
from decisiones_ia import identity_votes, individual_acceptances, records, AGENT_DECISIONS, visual_identity_reviews
from recuperar_documentos import save


def run(root):
    start=time.time()
    inventory={r['sha256']:r for r in records(root/'consolidado.csv')}
    docs={}
    path=root/'documentacion.sqlite'
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            docs={sha:json.loads(value) for sha,value in db.execute('SELECT sha,evidence FROM expedientes')}
    votes=identity_votes(root)
    calibration_votes=identity_votes(root,calibration_only=True)
    accepted=individual_acceptances(inventory.values(),root)
    engines,detector=signals(root)
    human_by_source={}
    for (label,sha),decision in calibration_votes.items():
        row=inventory.get(sha)
        if row:
            key=(label,urlsplit(row['fuente']).hostname)
            human_by_source.setdefault(key,[]).append((scores_for(row,engines,detector),decision))
    calibration=[]
    for key,sample in sorted(human_by_source.items()):
        calibration.append(dict(modelo=key[0],fuente=key[1],
            reglas=[dict(margenes=rule,**measure([(s,v=='correcto') for s,v in sample],rule))
                    for rule in RULES],
            automatica_habilitada=False,
            motivo='Votos usados para selección, independencia física y validación posterior por confirmar'))
    level={}
    provisional=root/'experimentos-semisupervisados/provisionales.csv'
    if provisional.is_file():
        level={r['sha256']:r['estado_etiqueta'] for r in records(provisional)}
    certified_path=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/progreso.json'
    certified=json.loads(certified_path.read_bytes())
    partitions=json.loads((root/'particiones.json').read_bytes())
    historical={r['sha256'] for p in ('train','val','test') for r in partitions[p]
                if r.get('revisada')=='si'}
    historical_labels={(r['modelo'],r['sha256']) for p in ('train','val','test') for r in partitions[p]
                       if r.get('revisada')=='si'}
    output=[]
    assignments={'kilo':[],'codex':[]}
    visual_reviews=visual_identity_reviews(root)
    individual_identity={sha:r for sha,r in visual_reviews.items() if r.get('decision')=='correcto'}
    for sha,row in inventory.items():
        documentary=docs.get(sha,{})
        vote=votes.get((row['modelo'],sha))
        human=vote=='correcto'
        individual=sha in accepted
        original=(row['modelo'],sha) in historical_labels
        visual=individual_identity.get(sha,{})
        visual_valid=bool(visual.get('modelo')==row['modelo'] and visual.get('sha_integridad')==sha
                          and vote not in ('incorrecto','dudoso'))
        identity=human or individual or original or visual_valid
        authorized=bool(documentary.get('documentos_confirmados') or individual or original)
        score=scores_for(row,engines,detector)
        state=('certificada' if individual or original else
               'identidad_incorrecta_o_dudosa' if vote in ('incorrecto','dudoso')
                    or visual_reviews.get(sha,{}).get('decision') in ('incorrecto','dudoso') else
               'identidad_validada_procedencia_autorizada' if identity and authorized else
               'identidad_humana_documentacion_pendiente' if human else
               level.get(sha,'pendiente'))
        result=dict(sha256=sha,modelo=row['modelo'],estado=state,
                    identidad_validada=identity,procedencia_autorizada=authorized,
                    metodo_identidad='humano_panel' if human else 'IA visual individual' if visual_valid else
                                      'corpus_existente' if identity else '',
                    particion_permitida='reservada' if (row['modelo'],sha) in calibration_votes else
                                        'train_experimental' if sha in level else 'pendiente',
                    consenso_estricto=passes(score,RULES[-1]))
        output.append(result)
        if (authorized and not identity and vote not in ('incorrecto','dudoso') and sha not in visual_reviews
                and not documentary.get('posibles_duplicados')):
            owner='kilo' if int(sha,16)%2==0 else 'codex'
            assignments[owner].append(dict(sha256=sha,modelo=row['modelo'],archivo=row['archivo'],
                fuente=row['fuente'],prioridad='documentacion_confirmada',
                consenso_estricto=passes(score,RULES[-1]),detector_unico=detector.get(sha)==1,
                salida=AGENT_DECISIONS[0 if owner=='kilo' else 1]))
    counters=Counter(r['estado'] for r in output)
    validated=sum(r['identidad_validada'] and r['procedencia_autorizada'] for r in output)
    history_path=root/'identidad-historial.json'
    history=json.loads(history_path.read_bytes()) if history_path.is_file() else []
    # Snapshots append only when the data changes; rates include zero progress.
    if not history or history[-1]['validas']!=validated or start-history[-1]['hora']>=900:
        history.append(dict(hora=start,validas=validated))
        save(history_path,history)
    elapsed=start-history[0]['hora']
    rate=(validated-history[0]['validas'])*3600/elapsed if elapsed>=60 else None
    report=dict(inventario_sha=len(inventory),certificadas_publicadas=sum(r.get('certificadas_completas',r['verificadas']) for r in certified),
        identidad_y_procedencia_sha=validated,estados=dict(counters),
        identidad_humana=dict(Counter(votes.values())),
        reglas_calibracion=calibration,reglas_nuevas_habilitadas=0,
        velocidad_validaciones_hora=rate,
        ventana_observada_segundos=elapsed,
        proyeccion_preliminar=elapsed<3600,
        horas_hasta_4000=(max(0,4000-validated)/rate if rate and rate>0 else None),
        cola_por_agente={k:len(v) for k,v in assignments.items()},
        segundos_procesamiento=time.time()-start)
    for owner,rows in assignments.items():
        save(root/f'inspeccion-documentada-{owner}.json',rows)
    save(root/'inspeccion-documentada-opencode.json',[])
    save(root/'identidad-inventario.json',output)
    save(root/'identidad-resumen.json',report)
    print(json.dumps({k:v for k,v in report.items() if k!='reglas_calibracion'},ensure_ascii=True))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    root=parser.parse_args().datos.resolve()
    with (root/'identidad.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            raise SystemExit(75)
        run(root)
