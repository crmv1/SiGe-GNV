"""Conserva un original aprobado por humano entre copias del mismo recurso."""
import csv,hashlib,json,os,sqlite3,time
from pathlib import Path
import numpy as np
from PIL import Image,ImageOps
from decisiones_ia import records,identity_votes,exclusions
from cotejar_recursos_duplicados import key
from openverse_flickr import license_matches
from io_entrenamiento import atomic_json
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset';STATE=ROOT/'nocturna-codex-20261204'
def run():
    rows={r['sha256']:r for r in records(ROOT/'consolidado.csv')};votes=identity_votes(ROOT)
    blocked={s for _,s in exclusions()}
    with sqlite3.connect((ROOT/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True) as db:
        docs={s for s,e in db.execute('SELECT sha,evidence FROM expedientes') if json.loads(e).get('documentos_confirmados')}
    groups=json.loads((STATE/'duplicados-mismo-recurso.json').read_bytes());results=[];pending=[]
    for group in groups:
        shas=group['sha'];resource=group['recurso'];approved=[];images={};stats={}
        if len({rows[s]['modelo'] for s in shas})!=1:pending.append(dict(recurso=resource,motivo='etiquetas_en_conflicto'));continue
        try:
            for s in shas:
                r=rows[s];p=Path(r['archivo']);stat=p.stat()
                with p.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
                if actual!=s or key(r)!=resource:raise ValueError('integridad_o_recurso_no_coincide')
                with Image.open(p) as im:
                    im=ImageOps.exif_transpose(im).convert('RGB');w,h=im.size
                    images[s]=np.array(im.resize((64,64),Image.Resampling.LANCZOS),dtype=np.float32)
                stats[s]=dict(path=str(p),size=stat.st_size,mtime=stat.st_mtime_ns,width=w,height=h)
                if votes.get((r['modelo'],s))=='correcto' and s not in blocked and s in docs and r.get('autor') and license_matches(r.get('licencia',''),r.get('licencia_url','')) and min(w,h)>=224:
                    approved.append(s)
            if not approved:continue
            chosen=max(approved,key=lambda s:(stats[s]['width']*stats[s]['height'],stats[s]['size'],s))
            distances={s:float(np.abs(images[chosen]-images[s]).mean()) for s in shas if s!=chosen}
            if max(distances.values(),default=0)>1.5:pending.append(dict(recurso=resource,motivo='pixeles_no_equivalentes',mae=distances));continue
            results.append(dict(sha=chosen,modelo=rows[chosen]['modelo'],recurso=resource,miembros=shas,copias=[s for s in shas if s!=chosen],archivos=stats,mae_64=distances,criterio='Mismo identificador publicado + SHA real + pixeles equivalentes; representante de mayor resolucion ya aprobado por humano y documentado. No es agrupacion de vehiculos fisicos.'))
        except (OSError,ValueError) as e:pending.append(dict(recurso=resource,motivo=str(e)))
    atomic_json(ROOT/'duplicados-recurso-resueltos.json',dict(fecha=time.time(),grupos=results))
    atomic_json(STATE/'resolucion-copias-recursos.json',dict(fecha=time.time(),grupos=results,pendientes=pending))
    print(json.dumps(dict(representantes=len(results),copias=sum(len(x['copias']) for x in results),por_modelo={m:sum(x['modelo']==m for x in results) for m in sorted({x['modelo'] for x in results})},pendientes=len(pending))))
if __name__=='__main__':run()
