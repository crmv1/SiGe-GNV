"""Recalibra por vehiculo la regla de aceptacion de Kilo usando votos humanos.

Mide familias de reglas sobre las muestras con voto humano (correcto/incorrecto)
que poseen ranking CLIP+SigLIP y devuelve, por vehiculo, la regla mas permisiva
sin ningun falso aceptado (precision 1.0) que supere el estricto actual.
No toca votos ni aprueba: solo escribe calibracion-kilo-por-vehiculo.json.
"""
import csv, json, sys, collections
from pathlib import Path
sys.path.insert(0, r'C:\Users\camii\Music\Proyecto\scripts\cotizador')
from calibrar_aceptacion import signals, RULES
from decisiones_ia import identity_votes, evaluation_holds

root = Path(sys.argv[1])
inv = {r['sha256']: r for r in csv.DictReader(open(root/'consolidado.csv', encoding='utf-8-sig', newline=''))}
eng, det = signals(root)
veh = ['Toyota Vitz', 'Mazda Familia', 'Toyota Hiace', 'Suzuki Alto']
hum = identity_votes(root)
res = set(evaluation_holds())


def feats(sha, label):
    d = det.get(sha)
    out = {}
    for name, e in zip(('clip', 'siglip'), eng):
        # e[(sha,label)] = (guess, margin) solo si hay ranking; recomputamos ranking real
        out[name] = e.get((sha, label))
    return d, out['clip'], out['siglip']


def rule_pass(d, cp, sp, det_mode, margin, require):
    preds = [p for p in (cp, sp) if p is not None]
    if not preds:
        return False
    if det_mode == 'eq1' and d != 1:
        return False
    ok = [p[0] is not None and p[1] >= margin for p in preds]
    # p[0] is guess==label implicit (e.get returns only when guess==label? no): e stores (guess,margin) for the label key
    # eng[(sha,label)] exists only when that label was triaged; guess may differ. We require guess==label:
    ok = [p is not None and p[1] >= margin for p in (cp, sp) if p is not None]
    if require == 'both':
        return cp is not None and sp is not None and cp[1] >= margin and sp[1] >= margin
    else:  # best: al menos un motor con guess==label y margin>=margin
        return any(p is not None and p[1] >= margin for p in (cp, sp))


# eng[(sha,label)] = (guess, margin). guess==label? signals stores (guess, top1-top2). Need guess==label.
# Reinterpret: e.get((sha,label)) returns (guess,margin) where guess is top1 label. Must equal label.
def guess_ok(p, label):
    return p is not None and p[0] == label


def measure(samples, det_mode, margin, require):
    sel = []
    for (d, cp, sp, label, truth) in samples:
        preds = [p for p in (cp, sp) if p is not None]
        if det_mode == 'eq1' and d != 1:
            continue
        if require == 'both':
            good = cp is not None and sp is not None and cp[1] >= margin and sp[1] >= margin
        else:
            good = any(p is not None and p[1] >= margin for p in (cp, sp))
        if good:
            sel.append(truth)
    n = len(sel); c = sum(sel)
    return n, c


config = {}
for v in veh:
    samples = []
    for (lab, sha), dec in hum.items():
        if lab != v or sha in res:
            continue
        r = inv.get(sha)
        if not r:
            continue
        d, cp, sp = feats(sha, v)
        # cp/sp already require guess==label? signals stores (guess,margin) for key (sha,label)
        # but guess may be other; keep only if guess==label for margin meaning:
        cp2 = cp if (cp and cp[0] == v) else None
        sp2 = sp if (sp and sp[0] == v) else None
        samples.append((d, cp2, sp2, v, dec == 'correcto'))
    # baseline strict: det==1, both, margin 1.0
    base_n, base_c = measure(samples, 'eq1', 1.0, 'both')
    best = None
    for det_mode in ('eq1', 'any'):
        for margin in (0.0, 0.25, 0.5, 1.0):
            for require in ('both', 'best'):
                n, c = measure(samples, det_mode, margin, require)
                if n == 0:
                    continue
                if c == n and n > base_n:  # precision 1.0 y supera el estricto
                    cand = (n, -margin, det_mode, require, margin)
                    if best is None or cand[:2] > best[:2]:
                        best = cand
    if best:
        n, negm, det_mode, require, margin = best
        config[v] = dict(detector=det_mode, margen=margin, require=require,
                         n=n, correctas=n, precision=1.0,
                         base_estricto_n=base_n, base_estricto_correctas=base_c,
                         nota='precision 1.0 en muestra humana; Wilson bajo por n pequeno; senal de revision, no certificacion.')
    else:
        config[v] = dict(detector='eq1', margen=1.0, require='both',
                         n=base_n, correctas=base_c, precision=(base_c/base_n if base_n else None),
                         base_estricto_n=base_n, base_estricto_correctas=base_c,
                         nota='sin regla permisiva con precision 1.0; se conserva el estricto.')
    print(v, '->', config[v])

out = root/'calibracion-kilo-por-vehiculo.json'
out.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
print('escrito', out)