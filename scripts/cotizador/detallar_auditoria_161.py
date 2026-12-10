"""Completa motivos verificables por SHA sin modificar aprobaciones."""
import csv,json,os,sqlite3,time
from pathlib import Path
from collections import Counter
from decisiones_ia import records,identity_votes,visual_identity_reviews,exclusions,evaluation_holds
from openverse_flickr import license_matches
from io_entrenamiento import atomic_json,temporary_for,commit
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset';REPO=Path(__file__).resolve().parents[2];STATE=ROOT/'nocturna-codex-20261204'
def run():
    inv={r['sha256']:r for r in records(ROOT/'consolidado.csv')};humans=identity_votes(ROOT);reviews=visual_identity_reviews(ROOT)
    excluded=exclusions();reserved=set(evaluation_holds())
    for f in (REPO/'docs/cotizador-dataset').glob('prioritario-10-*/splits.json'):
        data=json.loads(f.read_bytes());reserved.update(r['sha256'] for p in ('val','test') for r in data[p])
    with sqlite3.connect((ROOT/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True) as db:
        docs={s:json.loads(e) for s,e in db.execute('SELECT sha,evidence FROM expedientes')}
    with sqlite3.connect(REPO/'docs/cotizador-dataset/publicaciones.sqlite') as db:
        cut=db.execute('SELECT id FROM cortes ORDER BY fecha DESC LIMIT 1').fetchone()[0]
        accepted={(m,s) for m,s in db.execute('SELECT modelo,sha FROM verificadas WHERE corte=?',(cut,))}
    proof=json.loads((ROOT/'duplicados-recurso-resueltos.json').read_bytes());copies={s for g in proof['grupos'] for s in g['copias']};originals={g['sha'] for g in proof['grupos']}
    file=STATE/'auditoria-161.csv';items=list(csv.DictReader(file.open(encoding='utf-8-sig')));counts=Counter()
    summary=json.loads((STATE/'auditoria-161-resumen.json').read_bytes())
    known={x['sha256'] for x in items}
    for model,delta in summary.get('por_modelo',{}).items():
        for sha in delta.get('sha_copias_retiradas',[]):
            if sha not in known:
                items.append(dict(modelo=model,sha256=sha,motivo='copia_digital_confirmada',estado='copia_digital_confirmada_excluida; original_conservado',prueba_historica='publicaciones.sqlite: cortes '+str(summary.get('cortes_comparados'))))
                known.add(sha)
    for x in items:
        s=x['sha256'];m=x['modelo'];r=inv.get(s,{});reason=[]
        if not r:reason.append('no_consta_en_consolidado_actual')
        if not docs.get(s,{}).get('documentos_confirmados'):reason.append('documentacion_sin_confirmar')
        if not r.get('autor') or not license_matches(r.get('licencia',''),r.get('licencia_url','')):reason.append('atribucion_o_licencia_incompletas')
        if (m,s) in excluded:reason.append('objecion_IA_registrada: '+excluded[m,s])
        human=humans.get((m,s),'')
        if human and human!='correcto':reason.append('decision_humana_actual_'+human)
        if s in copies:reason.append('copia_digital_confirmada; original_unico_preservado')
        elif x.get('vecinos_sha') and s not in originals:reason.append('similitud_pHash_pendiente; no_declara_duplicado_real')
        if (m,s) in accepted:status='verificada_publicada'
        elif s in copies:status='copia_confirmada_excluida'
        else:status='retenida; requiere_resolver_motivos'
        x.update(estado_actual=status,motivos_actuales=' | '.join(reason),identidad_humana=human,documentada=str(bool(docs.get(s,{}).get('documentos_confirmados'))),reservada_evaluacion=str(s in reserved),revision_ia_actual=reviews.get(s,{}).get('decision',''),fecha_revision_ia=str(reviews.get(s,{}).get('fecha','')),propietario_ia=reviews.get(s,{}).get('propietario',''))
        counts[status]+=1
    fields=list(dict.fromkeys(k for x in items for k in x));temp=temporary_for(file)
    with temp.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(items)
    commit(temp,file)
    summary=json.loads((STATE/'auditoria-161-resumen.json').read_bytes())
    summary['estados_por_sha']=dict(counts)
    summary['conflicto_humano_ia_revisado']=dict(sha='5a69b1a18900f042a8418981eb905bf60b3b195be71e59f4303661ec553754e9',modelo='Suzuki Swift',voto_humano='correcto, preservado',observacion='La foto muestra frontal parcial, faro, espejo y puerta. La objecion IA por encuadre se distingue del voto de identidad; la documentacion sigue sin confirmar, por lo que no se fuerza una reincorporacion.')
    atomic_json(STATE/'auditoria-161-resumen.json',summary)
    print(json.dumps(dict(filas=len(items),estados=dict(counts)),ensure_ascii=False))
if __name__=='__main__':run()
