"""Auditoria solo-lectura: lista SHAs con voto de identidad 'correcto' que
quedan bloqueados (duplicado perceptual / documentacion / huella) por modelo.
No escribe decisiones ni publica. Sirve para el informe 08:00.
"""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from decisiones_ia import identity_votes, human_acceptances, ai_identity_acceptances

ROOT = Path(sys.argv[1])
MODELS = ['Toyota Vitz', 'Suzuki Swift', 'Suzuki Carry', 'Suzuki Alto',
          'Toyota Hiace', 'Hyundai Accent', 'Mazda Familia']
import csv
inv = {}
with (ROOT / 'consolidado.csv').open(encoding='utf-8-sig', newline='') as f:
    for r in csv.DictReader(f):
        inv[r['sha256']] = r

votes = identity_votes(ROOT)
human_pos = {s for (m, s), v in votes.items() if v == 'correcto'}
_, blocked = human_acceptances(list(inv.values()), ROOT)

per = defaultdict(list)
reasons = Counter()
for sha in human_pos:
    row = inv.get(sha)
    if not row:
        continue
    model = row['modelo']
    if model not in MODELS:
        continue
    why = blocked.get(sha, [])
    if why:
        for reason in why:
            reasons[reason] += 1
        per[model].append(dict(sha256=sha, fuente=row.get('fuente'), motivos=why))

out = dict(total_bloqueados=sum(len(v) for v in per.values()),
           motivos=dict(reasons),
           por_modelo={m: dict(n=len(per[m])) for m in MODELS},
           detalle={m: per[m] for m in MODELS})
print(json.dumps(dict(total_bloqueados=out['total_bloqueados'],
                      motivos=dict(reasons),
                      por_modelo=out['por_modelo']), ensure_ascii=False))
target = ROOT / 'auditoria-kilo-bloqueados-20261203.json'
target.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
print('detalle:', target)