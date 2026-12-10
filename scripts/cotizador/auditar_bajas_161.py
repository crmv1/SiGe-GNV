"""Reconstruccion comparativa por SHA; no publica ni cambia decisiones."""
import argparse,csv,hashlib,json,os,sqlite3,time,shutil
from pathlib import Path
from collections import Counter
from io_entrenamiento import atomic_json
from decisiones_ia import identity_votes,records,visual_identity_reviews
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
REPO=Path(__file__).resolve().parents[2]
STATE=ROOT/'nocturna-codex-20261204'
TARGET={'Suzuki Swift':(243,194),'Toyota Vitz':(199,157),'Suzuki Carry':(117,87),'Toyota Hiace':(263,234),'Hyundai Accent':(406,395)}

def run():
    STATE.mkdir(exist_ok=True);backup=STATE/'respaldo-auditoria';backup.mkdir(exist_ok=True)
    for name in ('decisiones.sqlite','reservas-revision.sqlite','documentacion.sqlite'):
        dest=backup/name
        if not dest.exists():
            with sqlite3.connect((ROOT/name).as_uri()+'?mode=ro',uri=True,timeout=30) as source,sqlite3.connect(dest) as target:source.backup(target)
    for name,src in [('consolidado.csv',ROOT/'consolidado.csv'),('progreso.json',REPO/'docs/cotizador-dataset/progreso.json'),('particiones.json',ROOT/'particiones.json')]:
        if not (backup/name).exists():shutil.copy2(src,backup/name)
    import progreso
    args=argparse.Namespace(destino=STATE/'reconstruccion',manifiestos=[ROOT/'consolidado.csv'],particiones=ROOT/'particiones.json',fichas=ROOT/'fichas.json',panel=ROOT/'decisiones.sqlite',experimentos=ROOT/'experimentos',decisiones=[REPO/'docs/cotizador-dataset/decisiones-visuales.csv'],solo_auditoria=True)
    now,now_rows,issues=progreso.write_report(args)
    old_path=ROOT/'consolidado.csv.backup-kilo-phash'
    args.manifiestos=[old_path]
    old,old_rows,old_issues=progreso.write_report(args)
    current={r['sha256']:r for r in records(ROOT/'consolidado.csv')}
    previous={r['sha256']:r for r in records(old_path)}
    votes=identity_votes(ROOT);reviews=visual_identity_reviews(ROOT)
    result=[];summary={}
    for model,(claimed_old,claimed_new) in TARGET.items():
        before={r['sha256']:r for r in old_rows[model]};after={r['sha256']:r for r in now_rows[model]}
        lost=set(before)-set(after);added=set(after)-set(before)
        for sha in sorted(lost):
            row=current.get(sha,{});ph=row.get('phash','');neighbors=[]
            if len(ph)==16:
                try:
                    value=int(ph,16)
                    neighbors=[s for s,r in current.items() if s!=sha and len(r.get('phash',''))==16 and (int(r['phash'],16)^value).bit_count()<=4]
                except ValueError:pass
            reasons=list(issues.get(sha,[]))
            if neighbors:reasons.append('Vecino pHash <=4; similitud no equivale por si sola a duplicado confirmado')
            if not row:reasons.append('SHA ausente del consolidado actual')
            if not reasons:reasons.append('Comprobar exclusiones IA, decisiones panel o pares confirmados')
            result.append(dict(modelo=model,sha256=sha,humana=votes.get((model,sha),''),revision_ia=reviews.get(sha,{}).get('decision',''),phash_antes=previous.get(sha,{}).get('phash',''),phash_actual=ph,vecinos_sha=';'.join(neighbors),motivo=' | '.join(reasons),estado='retenida_para_revision; no restaurada automaticamente',fuente=row.get('fuente',''),archivo=row.get('archivo',''),origen_prueba=str(old_path)))
        old_count=next(r['verificadas'] for r in old if r['modelo']==model)
        now_count=next(r['verificadas'] for r in now if r['modelo']==model)
        summary[model]=dict(reportadas=[claimed_old,claimed_new],reconstruidas=[old_count,now_count],sha_retiradas=len(lost),sha_agregadas=len(added),humanas_entre_retiradas=sum(votes.get((model,s))=='correcto' for s in lost),coincide_caida_reportada=old_count==claimed_old and now_count==claimed_new)
    columns=['modelo','sha256','humana','revision_ia','phash_antes','phash_actual','vecinos_sha','motivo','estado','fuente','archivo','origen_prueba']
    with (STATE/'auditoria-161.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns);w.writeheader();w.writerows(result)
    with sqlite3.connect((ROOT/'decisiones.sqlite').as_uri()+'?mode=ro',uri=True) as db:
        conflicts=db.execute('SELECT r.modelo,r.sha,r.decision,c.decision,r.fecha FROM identidad_revision r JOIN identidad_calibracion c USING(modelo,sha) WHERE r.decision<>c.decision').fetchall()
    atomic_json(STATE/'conflictos-humanos.json',conflicts)
    output=dict(fecha=time.time(),por_modelo=summary,sha_individuales=len(result),conflictos_humanos=len(conflicts),metodo='Reproduccion sin publicacion con CSV anterior y actual, usando decisiones y documentos actuales. No es un snapshot historico completo; no se inventa identidad de SHA a partir de contadores.',aprobaciones_humanas_modificadas=0,restauraciones_automaticas=0,publicador='progreso.py canonico bajo docs/cotizador-dataset/.progreso.lock',respaldo=str(backup))
    atomic_json(STATE/'auditoria-161-resumen.json',output)
    print(json.dumps(output,ensure_ascii=False))
if __name__=='__main__':run()
