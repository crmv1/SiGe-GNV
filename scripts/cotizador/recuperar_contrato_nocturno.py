"""Persiste contratos completos ya inspeccionados, sin otra llamada de modelo."""
import hashlib,json,os,sqlite3,time
from pathlib import Path
from reservas_revision import claim,save_identity,finish
from decisiones_ia import records,identity_votes,visual_identity_reviews
from io_entrenamiento import atomic_json
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
STATE=ROOT/'nocturna-codex-20261203'
QUEUE=ROOT/'supervisor-codex-nocturna-20261203'
inventory={r['sha256']:r for r in records(ROOT/'consolidado.csv')}
for contract in sorted(QUEUE.glob('revision-*.json')):
    try:choices=json.loads(contract.read_bytes())
    except ValueError:continue
    owner='codex:contrato-recuperado:'+contract.stem[-19:]
    candidates=[inventory[c['sha256']] for c in choices if c.get('sha256') in inventory]
    owned=set(claim(ROOT,owner,candidates,len(candidates),ttl=1200))
    humans=identity_votes(ROOT)
    valid=[]
    for c in choices:
        sha=c['sha256'];row=inventory.get(sha)
        if not row or sha not in owned or (row['modelo'],sha) in humans:continue
        with Path(row['archivo']).open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
        if actual!=sha or c.get('modelo')!=row['modelo']:raise ValueError('Integridad/etiqueta de contrato no coincide')
        valid.append(dict(c,sha_integridad=actual))
    saved=save_identity(ROOT,owner,valid)
    finish(ROOT,owner,owned,'contrato_recuperado_sin_repetir_inferencia')
    after=visual_identity_reviews(ROOT)
    adopted=sum(after.get(c['sha256'],{}).get('propietario')==owner for c in valid)
    atomic_json(STATE/(contract.stem+'-recuperado.json'),dict(fecha=time.time(),contrato=str(contract),inspeccionadas=len(valid),guardadas=saved,adoptadas=adopted,sha=[c['sha256'] for c in valid]))
    print(json.dumps(dict(inspeccionadas=len(valid),guardadas=saved,adoptadas=adopted)))
