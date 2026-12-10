"""Corte compacto de evidencia persistida; no toma decisiones ni publica."""
import csv,json,os,sqlite3
from pathlib import Path
root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
state=root/'nocturna-codex-20261203'
models=['Suzuki Carry','Toyota RAV4','Hyundai Accent']
rows=list(csv.DictReader((root/'consolidado.csv').open(encoding='utf-8-sig',newline='')))
with sqlite3.connect((root/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True,timeout=30) as db:
    docs={s for s,e in db.execute('SELECT sha,evidence FROM expedientes') if json.loads(e).get('documentos_confirmados')}
progress=json.loads((Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/progreso.json').read_bytes())
for model in models:
    own={r['sha256']:r for r in rows if r['modelo']==model}
    print(json.dumps(dict(modelo=model,originales_sha=len(own),documentadas=sum(s in docs for s in own),sin_phash=sum(not(len(r.get('phash',''))==16 and all(c in '0123456789abcdefABCDEF' for c in r['phash'])) for r in own.values()),publicadas=next(r['verificadas'] for r in progress if r['modelo']==model)),ensure_ascii=False))
for name in ('huellas-productivas.json','checkpoint-productivo.json','informe-estado.json'):
    p=state/name
    if p.exists():
        v=json.loads(p.read_bytes());print(name,json.dumps({k:value for k,value in v.items() if k not in ('sha','documentadas_nuevas_sha','errores')},ensure_ascii=False))
