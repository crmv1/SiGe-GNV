"""Experimento contrafactual en memoria: mide el efecto pHash sin publicar."""
import argparse,csv,inspect,json,os,sqlite3,time
from pathlib import Path
from collections import Counter
import decisiones_ia as decisions
import progreso
from io_entrenamiento import atomic_json
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset';REPO=Path(__file__).resolve().parents[2]
STATE=ROOT/'nocturna-codex-20261204'
MODELS=['Suzuki Swift','Toyota Vitz','Suzuki Carry','Toyota Hiace','Hyundai Accent']
def run():
    # Unicamente este proceso auditor cambia la funcion; ni archivos ni criterios productivos se alteran.
    original=decisions.documented_identity_acceptances
    code=inspect.getsource(original).replace('elif any(other!=sha and','elif False and any(other!=sha and')
    if code==inspect.getsource(original):raise RuntimeError('No se encuentra filtro causal; no se ejecuta simulacion')
    exec(compile(code,'<auditoria_contrafactual_no_publica>','exec'),decisions.__dict__)
    args=argparse.Namespace(destino=STATE/'contrafactual',manifiestos=[ROOT/'consolidado.csv'],particiones=ROOT/'particiones.json',fichas=ROOT/'fichas.json',panel=ROOT/'decisiones.sqlite',experimentos=ROOT/'experimentos',decisiones=[REPO/'docs/cotizador-dataset/decisiones-visuales.csv'],solo_auditoria=True)
    try:counts,rows,_=progreso.write_report(args)
    finally:decisions.documented_identity_acceptances=original
    with sqlite3.connect(REPO/'docs/cotizador-dataset/publicaciones.sqlite') as db:
        latest=db.execute('SELECT id FROM cortes ORDER BY fecha DESC LIMIT 1').fetchone()[0]
        actual={(m,s) for m,s in db.execute('SELECT modelo,sha FROM verificadas WHERE corte=?',(latest,))}
    inventory={r['sha256']:r for r in decisions.records(ROOT/'consolidado.csv')}
    old=decisions.records(ROOT/'base-revisada.csv.backup-20261202-163404')
    old_approved={(r['modelo'],r['sha256']) for r in old if r.get('revisada')=='si'}
    human=decisions.identity_votes(ROOT);data=[];summary={}
    with sqlite3.connect((ROOT/'decisiones.sqlite').as_uri()+'?mode=ro',uri=True) as db:
        hist=db.execute("SELECT modelo,sha,decision,fecha FROM identidad_revision_historial WHERE decision='correcto'").fetchall()
    missing_human=[dict(modelo=m,sha=s,fecha=t) for m,s,d,t in hist if (m,s) not in human]
    atomic_json(STATE/'humanas-historicas-sin-fila.json',missing_human)
    for model in MODELS:
        now={s for m,s in actual if m==model};simulated={r['sha256'] for r in rows[model]}
        causal=simulated-now
        historical={s for m,s in old_approved if m==model}-now
        for sha in sorted(causal|historical):
            r=inventory.get(sha,{});ph=r.get('phash','');near=[]
            if len(ph)==16:
                for s,q in inventory.items():
                    try:
                        if s!=sha and len(q.get('phash',''))==16 and (int(ph,16)^int(q['phash'],16)).bit_count()<=4:near.append(s)
                    except ValueError:pass
            data.append(dict(modelo=model,sha256=sha,motivo='retencion_pHash_comprobada_por_experimento' if sha in causal else 'marca_si_en_respaldo_anterior; requiere_cotejo_criterios_actuales',prueba_historica='base-revisada_01dic_revisada_si' if (model,sha) in old_approved else 'sin_lista_historica_publicada_por_SHA',humana=human.get((model,sha),''),vecinos_sha=';'.join(near),phash=ph,estado='pendiente_cotejo; no_reincorporada',fuente=r.get('fuente',''),archivo=r.get('archivo','')))
        summary[model]=dict(actuales=len(now),contrafactual_sin_filtro_similitud=len(simulated),afectadas_por_similitud=len(causal),sha_antes_marcadas_si_ausentes=len(historical),con_aprobacion_humana_retenida=sum(human.get((model,s))=='correcto' for s in causal))
    with (STATE/'auditoria-161.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(data[0]) if data else ['sha256']);w.writeheader();w.writerows(data)
    out=dict(fecha=time.time(),por_modelo=summary,filas_individuales=len(data),humanas_historicas_sin_fila=len(missing_human),aprobaciones_modificadas=0,restauraciones=0,causa_comprobada='Filtro pHash retiene una foto si existe cualquier vecino a distancia<=4, incluso si el vecino no esta aprobado. La simulacion mide ese efecto sin modificar produccion.',limitacion='Los contadores anteriores no conservaron todos sus SHA. No se declara que este conjunto sea exactamente las 161 retiradas; se distingue evidencia historica de efecto causal actual.',escritor_unico='progreso.py con bloqueo .progreso.lock; nuevas publicaciones conservan SHA en publicaciones.sqlite')
    atomic_json(STATE/'auditoria-161-resumen.json',out);print(json.dumps(out,ensure_ascii=False))
if __name__=='__main__':run()
