"""Evalúa reglas por clase y fuente con calibración y validación independientes."""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from scipy.stats import beta

from auditar_aceptacion_codex import query
from decisiones_ia import CALIBRATION, REFERENCES, records

# Fijar la cuadrícula antes de abrir las etiquetas de validación.
# Márgenes entre los dos primeros logits, en unidades nativas de cada motor.
RULES = ((0.0, 0.0), (0.25, 0.25), (0.5, 0.5), (1.0, 1.0))
TARGET = 0.95


def signals(root):
    engines = []
    for name in ('clip', 'siglip'):
        scores = {}
        for key, label, guess, top in query(
                root, name, 'SELECT key,modelo,sugerencia,top FROM triage ORDER BY rowid'):
            _, sha, _ = key.split(':', 2)
            ranking = json.loads(top) if top else []
            if len(ranking) >= 2:
                scores[sha, label] = (guess, ranking[0][1] - ranking[1][1])
        engines.append(scores)
    detector = dict(query(root, 'deteccion', 'SELECT sha,vehiculos FROM deteccion'))
    return engines, detector


def scores_for(row, engines, detector):
    sha, label = row['sha256'], row['modelo']
    predictions = [engine.get((sha, label)) for engine in engines]
    if detector.get(sha) != 1 or any(
            not pred or pred[0] != label or pred[1] is None for pred in predictions):
        return None
    return tuple(pred[1] for pred in predictions)


def passes(scores, rule):
    return scores is not None and all(value >= limit for value, limit in zip(scores, rule))


def measure(samples, rule):
    selected = [label for score, label in samples if passes(score, rule)]
    successes = sum(selected)
    n = len(selected)
    return dict(muestra=len(samples), aceptadas=n, correctas=successes, falsas=n-successes,
                cobertura=n/len(samples) if samples else None, precision=successes/n if n else None,
                limite_inferior_95=float(beta.ppf(.05, successes, n-successes+1)) if successes else 0)


def evaluate(root, labels):
    engines, detector = signals(root)
    frozen = json.loads(CALIBRATION.read_text(encoding='utf-8'))['muestras']
    eligible = {sha: (x['modelo'], x['fuente']) for x in frozen for sha in x['sha256']}
    historical = json.loads((root/'particiones.json').read_bytes())
    protected = [*records(REFERENCES), *(r for split in ('train','val','test') for r in historical[split])]
    blocked = {r.get('sha256') for r in protected}
    protected_groups = {r.get('grupo') for r in protected if r.get('grupo')}
    inventory = {r['sha256']: r for r in records(root/'consolidado.csv')}
    groups = Counter(r.get('grupo_fisico') for r in labels)
    digests = Counter(r.get('sha256') for r in labels)
    strata = defaultdict(lambda: defaultdict(list))
    for r in labels:
        sha, group = r.get('sha256'), r.get('grupo_fisico')
        row, key = inventory.get(sha), eligible.get(sha)
        if (not row or not key or sha in blocked or digests[sha] != 1
                or not group or groups[group] != 1 or group in protected_groups
                or r.get('particion') not in ('calibracion', 'validacion')
                or r.get('origen_etiqueta') not in ('humana', 'referencia_independiente')
                or not r.get('evidencia_independiente') or not r.get('modelo_real')
                or key != (row['modelo'], urlsplit(row['fuente']).hostname)):
            continue
        score = scores_for(row, engines, detector) if all(
            r.get(k) == 'si' for k in ('licencia_verificada', 'procedencia_verificada',
                                      'etiqueta_original_confirmada', 'sha_verificado',
                                      'phash_sin_conflicto', 'grupo_sin_cruce')) else None
        strata[key][r['particion']].append((score, r['modelo_real'] == row['modelo']))
    results = []
    for key in sorted(set(eligible.values())):
        fit, holdout = (strata[key][p] for p in ('calibracion', 'validacion'))
        alternatives = [(rule, measure(fit, rule)) for rule in RULES]
        candidates = [(rule, result) for rule, result in alternatives
                      if result['precision'] is not None and result['precision'] >= TARGET]
        chosen = max(candidates, key=lambda x: x[1]['aceptadas'], default=None)
        validated = measure(holdout, chosen[0]) if chosen else None
        results.append(dict(modelo=key[0], fuente=key[1], reglas_calibracion=alternatives,
                            regla=chosen[0] if chosen else None, validacion=validated,
                            cumple=bool(validated and validated['limite_inferior_95'] >= TARGET)))
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos', type=Path)
    parser.add_argument('--etiquetas', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.datos.resolve(), records(args.etiquetas)), ensure_ascii=False, indent=2))
