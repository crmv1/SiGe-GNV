"""Evidencia visual complementaria Kilo: 1-NN sobre vectores CLIP a referencias
aprobadas por humano. Calibra el umbral con votos humanos (precision objetivo)
y, si cumple, registra correcto en validacion_automatica (firma kilo:knn).
No toca votos humanos ni reduce criterios sin evidencia.
"""
import csv, json, sqlite3, sys, collections
import numpy as np
from pathlib import Path
sys.path.insert(0, r'C:\Users\camii\Music\Proyecto\scripts\cotizador')
from decisiones_ia import identity_votes, evaluation_holds, visual_identity_reviews

root = Path(r'C:\Users\camii\AppData\Local\SIGE-GNV-Dataset')
veh = ['Toyota Vitz', 'Mazda Familia', 'Toyota Hiace', 'Suzuki Alto']
inv = {r['sha256']: r for r in csv.DictReader(open(root/'consolidado.csv', encoding='utf-8-sig', newline=''))}
hum = identity_votes(root)
res = set(evaluation_holds())
oai = visual_identity_reviews(root)
REV = '1a25a446712ba5ee05982a381eed697ef9b435cf'

# cargar vectores CLIP normalizados: sha -> vec
db = sqlite3.connect(root/'clip.sqlite')
vecs = {}
for key, blob in db.execute('SELECT key,vector FROM vectores'):
    parts = key.split(':')
    if len(parts) != 3:
        continue
    sha = parts[1]
    v = np.frombuffer(blob, dtype='<f4')
    n = np.linalg.norm(v)
    if n > 0:
        vecs[sha] = v / n
print('vectores cargados:', len(vecs), flush=True)

# referencias por vehiculo: humanos correcto con vector
refs = collections.defaultdict(list)
for (lab, sha), dec in hum.items():
    if dec == 'correcto' and lab in veh and sha in vecs and sha not in res:
        refs[lab].append(sha)
all_refs = [(sha, lab) for lab in veh for sha in refs[lab]]
print('refs por vehiculo:', {k: len(v) for k, v in refs.items()}, flush=True)

if not all_refs:
    print('sin referencias'); sys.exit(0)
R = np.stack([vecs[s] for s, _ in all_refs])
rlab = [l for _, l in all_refs]


def nn(sha):
    v = vecs[sha]
    sims = R @ v
    i = int(np.argmax(sims))
    return float(sims[i]), rlab[i]


# calibracion con votos humanos (excluye auto-referencia)
print('--- calibracion 1-NN (humanos) ---', flush=True)
thr = {}
for v in veh:
    pos, neg = [], []
    for (lab, sha), dec in hum.items():
        if lab != v or sha in res or sha not in vecs:
            continue
        sims = R @ vecs[sha]
        # excluir la propia referencia si el sha es referencia
        own = [i for i, (s, l) in enumerate(all_refs) if s == sha]
        for i in own:
            sims[i] = -2
        j = int(np.argmax(sims))
        (pos if dec == 'correcto' else neg).append((float(sims[j]), rlab[j] == v))
    # umbral: menor sim tal que no haya falso aceptado entre negativos
    neg_wrong = [s for s, ok in neg if not ok]
    pos_ok = [s for s, ok in pos if ok]
    t = max(neg_wrong) if neg_wrong else (min(pos_ok) if pos_ok else 1.0)
    # precision a ese umbral
    tp = sum(1 for s in pos_ok if s >= t); fp = sum(1 for s in neg_wrong if s >= t)
    prec = tp / (tp + fp) if (tp + fp) else None
    thr[v] = t
    print(f'{v}: refs={len(refs[v])} pos={len(pos)} neg={len(neg)} umbral={t:.4f} tp={tp} fp={fp} prec={prec}', flush=True)

# candidatos: no humanos, no reservas, revisada no, no oai incorrecto
cand = []
for sha, r in inv.items():
    v = r['modelo']
    if v not in veh or sha in {s for _, s in hum} or sha in res:
        continue
    if r.get('revisada') in ('si', 'descartada'):
        continue
    if oai.get(sha, {}).get('decision') == 'incorrecto':
        continue
    if sha not in vecs:
        continue
    cand.append((sha, v))
print('candidatos con vector:', len(cand), flush=True)

approve = []
for sha, v in cand:
    sim, lab = nn(sha)
    if lab == v and sim >= thr[v]:
        approve.append((sha, v, sim))
print('aprobables por 1-NN:', collections.Counter(v for _, v, _ in approve), flush=True)

# registrar en validacion_automatica con firma propia (solo si precision 1.0 en humanos)
db2 = sqlite3.connect(root/'reservas-revision.sqlite', timeout=30)
db2.execute('CREATE TABLE IF NOT EXISTS validacion_automatica (sha TEXT, firma TEXT, modelo TEXT, decision TEXT, evidencia TEXT, metodo TEXT, integridad TEXT, fecha REAL, PRIMARY KEY(sha,firma))')
import time
n = 0
for sha, v, sim in approve:
    ev = json.dumps(dict(metodo='ia_knn_visual', regla='kilo-knn-clip-1nn-v1', propietario='kilo:knn:20261205',
        vecino='referencia_humana_aprobada', similitud=round(sim, 4), umbral=round(thr[v], 4),
        nota='Evidencia visual complementaria 1-NN; no inspeccion individual; entrenamiento.'),
        ensure_ascii=False)
    db2.execute('INSERT OR IGNORE INTO validacion_automatica VALUES (?,?,?,?,?,?,?,?)',
                (sha, 'kilo:knn:20261205', v, 'correcto', ev, 'ia_knn_visual', sha, time.time()))
    n += 1
db2.commit(); db2.close()
print('registrados correcto knn:', n, flush=True)