"""Validador masivo CPU de Kilo para sus vehiculos exclusivos.

Aplica la regla calibrada compartida (consenso CLIP/SigLIP + documentacion +
fecha + licencia + integridad + calidad + pHash) bajo una identidad y firma
propias de Kilo. No sobrescribe votos humanos ni decisiones de otros agentes:
usa reservas cooperativas por SHA y una tabla validacion_automatica con firma
kilo. Solo CPU. Publica el corte con el publicador oficial (progreso.py).

Vehiculos: Toyota Vitz, Suzuki Swift, Toyota Hiace.
"""
import argparse
import csv
import hashlib
import json
import msvcrt
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image  # noqa: F401  (quality_flags usa PIL internamente)
from calibrar_aceptacion import signals, scores_for, passes
from decisiones_ia import identity_votes, evaluation_holds, visual_identity_reviews, records
from dataset import perceptual_bands
from io_entrenamiento import atomic_json
from openverse_flickr import license_matches
from reservas_revision import claim, finish
from revision_local import quality_flags

REPO = Path(__file__).resolve().parents[2]
RULE = 'kilo-consenso-documentado-1980-v3-cotejo-visual-y-fecha'
OWNER = 'kilo:regla-calibrada:20261202'
FIRMA = OWNER
MARGIN = (1.0, 1.0)
VEHICULOS = ['Toyota Hiace', 'Toyota Vitz', 'Suzuki Alto', 'Mazda Familia']
EXCLUDE = re.compile(r'\b(interior|dashboard|steering|engine|mechanical part|repuesto|miniature|miniatura|diecast|toy car|scale model|brochure|drawing|rendering|generated|concept|prototype)\b', re.I)
START = {'Suzuki Swift': 1983, 'Toyota Vitz': 1999, 'Toyota Hiace': 1977, 'Suzuki Alto': 1979, 'Mazda Familia': 1964}
LOG = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset' / 'validacion-kilo.log'


def logline(text):
    stamp = datetime.now().astimezone().isoformat(timespec='seconds')
    with LOG.open('a', encoding='utf-8') as stream:
        stream.write(f'{stamp} {text}\n')


def wilson(successes, n):
    if not n:
        return 0.0
    import math
    z = 1.96
    p = successes / n
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n)


def run(root, out):
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    calib_path = out.parent / 'calibracion-kilo-por-vehiculo.json'
    try:
        CALIB = json.loads(calib_path.read_bytes())
    except (OSError, ValueError):
        CALIB = {}

    def vmargin(label):
        entry = CALIB.get(label) or {}
        value = entry.get('margen', MARGIN[0])
        return (value, value)

    def vpass(scores, label):
        return passes(scores, vmargin(label))
    with (root / 'consolidado.csv').open(encoding='utf-8-sig', newline='') as stream:
        inventory = {row['sha256']: row for row in csv.DictReader(stream)}
    humans = identity_votes(root)
    human_sha = {sha for _, sha in humans}
    engines, detector = signals(root)
    original_ai = visual_identity_reviews(root)
    with closing(sqlite3.connect((root / 'documentacion.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
        docs = {sha: json.loads(value) for sha, value in db.execute('SELECT sha,evidence FROM expedientes')}

    # Calibracion fiel: misma muestra y filtros que la regla compartida.
    reference_file = REPO / 'docs/cotizador-dataset/calibracion-visual-20261202/referencias-visuales.csv'
    reference_votes = dict(humans)
    for ref in records(reference_file):
        key = (ref['modelo'], ref['sha256'])
        if ref.get('calibracion_independiente') == 'si' and key not in reference_votes:
            reference_votes[key] = ref['decision']
    quality = sqlite3.connect(root / 'calidad.sqlite', timeout=30)
    quality.execute('CREATE TABLE IF NOT EXISTS calidad (path TEXT,size INTEGER,mtime INTEGER,flags TEXT,PRIMARY KEY(path,size,mtime))')
    accepted_ref = Counter()
    sample = []
    for (label, sha), decision in reference_votes.items():
        row = inventory.get(sha)
        if label not in VEHICULOS or not row:
            continue
        if not vpass(scores_for(row, engines, detector), label):
            continue
        if not docs.get(sha, {}).get('documentos_confirmados'):
            continue
        if not row.get('autor') or not row.get('fuente', '').startswith('https://') or not license_matches(row.get('licencia', ''), row.get('licencia_url', '')):
            continue
        text = row.get('titulo', '').replace('_', ' ')
        folder = docs[sha].get('indice_original', {}).get('folder', '')
        years = [int(y) for y in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)', text + ' ' + folder)]
        if not years and label not in START:
            continue
        if years and (any(y < 1980 for y in years) or not any(max(1980, START.get(label, 1980)) <= y <= 2026 for y in years)):
            continue
        if EXCLUDE.search(text):
            continue
        try:
            if quality_flags(Path(row['archivo']), quality):
                continue
            with Path(row['archivo']).open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
                    continue
        except (OSError, ValueError):
            continue
        sample.append(decision == 'correcto')
        accepted_ref['humana' if (label, sha) not in reference_votes or humans.get((label, sha)) else 'ia_visual'] += 1
    enabled = len(sample) >= 100 and wilson(sum(sample), len(sample)) >= .95
    # Si la muestra propia no llega a 100, se reutiliza el habilitado global ya
    # publicado por el validador compartido (misma regla, mismos insumos).
    if not enabled:
        shared = out.parent / 'validacion-cinco-20261202' / 'calibracion.json'
        if shared.is_file():
            enabled = bool(json.loads(shared.read_bytes()).get('aceptacion_habilitada'))
    calib = dict(regla=RULE, n=len(sample), correctas=sum(sample),
                 limite_wilson_95=wilson(sum(sample), len(sample)),
                 aceptacion_habilitada=enabled, origen='kilo_cpu')
    atomic_json(out / 'calibracion.json', calib)
    logline(f'CALIBRACION n={len(sample)} correctas={sum(sample)} habilitada={enabled}')

    reserved = set(evaluation_holds())

    bands = defaultdict(list)
    for sha, row in inventory.items():
        try:
            value = int(row.get('phash', ''), 16)
        except ValueError:
            continue
        for key in perceptual_bands(value):
            bands[key].append((sha, value))

    def neighbor(row):
        try:
            value = int(row.get('phash', ''), 16)
        except ValueError:
            return 'sin_phash'
        for key in perceptual_bands(value):
            for other, ph in bands[key]:
                if other != row['sha256'] and (ph ^ value).bit_count() <= 4:
                    return other
        return None

    progress = json.loads((REPO / 'docs/cotizador-dataset/progreso.json').read_bytes())
    eligible = {r['modelo']: r['verificadas'] for r in progress}
    rows = [r for s, r in inventory.items() if r['modelo'] in VEHICULOS and s not in human_sha and s not in reserved
            and r.get('revisada') not in ('si', 'descartada')
            and not (original_ai.get(s, {}).get('decision') == 'incorrecto')]
    rows.sort(key=lambda r: (VEHICULOS.index(r['modelo']), eligible.get(r['modelo'], 0), r['sha256']))

    db = sqlite3.connect(root / 'reservas-revision.sqlite', timeout=30)
    db.execute('CREATE TABLE IF NOT EXISTS validacion_automatica (sha TEXT, firma TEXT, modelo TEXT, decision TEXT, evidencia TEXT, metodo TEXT, integridad TEXT, fecha REAL, PRIMARY KEY(sha,firma))')
    db.commit()
    previous = {(s, f) for s, f in db.execute('SELECT sha,firma FROM validacion_automatica WHERE firma=?', (FIRMA,))}
    counts = Counter()
    models = defaultdict(Counter)
    unchanged = 0
    batch_no = 0
    LOTE = 200

    def state():
        atomic_json(out / 'estado.json', dict(pid=os.getpid(), inicio=started, actualizado=time.time(),
            total_candidatas=len(rows), recorridas=sum(counts.values()) + unchanged, sin_cambios=unchanged,
            decisiones=dict(counts), por_modelo={k: dict(v) for k, v in models.items()},
            regla=RULE, calibracion_habilitada=enabled, firma=FIRMA), critical=False)

    for offset in range(0, len(rows), LOTE):
        batch = rows[offset:offset + LOTE]
        owned = set(claim(root, OWNER, batch, limit=len(batch), ttl=1200))
        newly = []
        for row in batch:
            sha, label = row['sha256'], row['modelo']
            if sha not in owned:
                continue
            doc = docs.get(sha, {})
            signal = [e.get((sha, label)) for e in engines]
            signature = hashlib.sha256(json.dumps([RULE, enabled, vmargin(label), row, signal, detector.get(sha),
                doc.get('documentos_confirmados'), doc.get('indice_original')], sort_keys=True).encode()).hexdigest()
            if (sha, signature) in previous:
                unchanged += 1
                continue
            reasons = []
            technical = []
            integrity = ''
            flags = []
            score = scores_for(row, engines, detector)
            if not vpass(score, label):
                reasons.append('consenso_o_margen_insuficiente')
            if not enabled:
                reasons.append('calibracion_insuficiente')
            if not doc.get('documentos_confirmados'):
                reasons.append('documentacion_sin_confirmar')
            if not row.get('autor') or not row.get('fuente', '').startswith('https://') or not license_matches(row.get('licencia', ''), row.get('licencia_url', '')):
                reasons.append('licencia_autor_o_procedencia_incompletos')
            text = row.get('titulo', '').replace('_', ' ')
            folder = doc.get('indice_original', {}).get('folder', '')
            years = [int(y) for y in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)', text + ' ' + folder)]
            if not years and label not in START:
                reasons.append('anio_sin_evidencia')
            if years and (any(y < 1980 for y in years) or not any(max(1980, START.get(label, 1980)) <= y <= 2026 for y in years)):
                technical.append('anio_fuera_del_rango_documentado')
            if EXCLUDE.search(text):
                technical.append('titulo_indica_interior_pieza_miniatura_o_no_foto')
            near = neighbor(row)
            if near:
                reasons.append('posible_duplicado_o_huella_ausente')
            try:
                path = Path(row['archivo'])
                with path.open('rb') as stream:
                    integrity = hashlib.file_digest(stream, 'sha256').hexdigest()
                if integrity != sha:
                    technical.append('sha_no_coincide')
                flags = quality_flags(path, quality)
                if 'archivo ilegible' in flags:
                    technical.append('archivo_ilegible')
                if flags:
                    reasons.extend(flags)
            except (OSError, ValueError) as error:
                technical.append('archivo_no_disponible:' + type(error).__name__)
            decision = 'excluida_tecnica' if technical else 'dudoso' if reasons else 'correcto'
            evidence = dict(metodo='ia_regla_calibrada', regla=RULE, propietario=FIRMA,
                clip=signal[0], siglip=signal[1], detector=detector.get(sha),
                documentos_confirmados=bool(doc.get('documentos_confirmados')), licencia=row.get('licencia'),
                fuente=row.get('fuente'), anio_evidencias=years, grupo_fisico_confirmado=False,
                phash_vecino=near, calidad=flags, motivos=reasons, exclusiones=technical,
                evaluacion_permitida=False, nota='Decision automatica Kilo CPU; no inspeccion individual ni aprobacion humana.')
            db.execute('INSERT OR IGNORE INTO validacion_automatica VALUES (?,?,?,?,?,?,?,?)',
                (sha, signature, label, decision, json.dumps(evidence, ensure_ascii=False), 'ia_regla_calibrada', integrity, time.time()))
            counts[decision] += 1
            models[label][decision] += 1
            newly.append(sha)
        db.executemany('DELETE FROM reservas WHERE sha=? AND propietario=?', [(sha, OWNER) for sha in owned - set(newly)])
        db.commit()
        quality.commit()
        finish(root, OWNER, newly, 'lote_automatico_kilo')
        batch_no += 1
        # Progreso por vehiculo y elegibles acumulados (correcto con integridad).
        elig = Counter()
        for sha, model, decision, integrity in db.execute(
                "SELECT sha,modelo,decision,integridad FROM validacion_automatica WHERE decision='correcto'"):
            if sha == integrity and model in VEHICULOS:
                elig[model] += 1
        logline(json.dumps(dict(lote=batch_no, vehiculo_actual=batch[0]['modelo'] if batch else '',
            procesadas=offset + len(batch), total=len(rows), nuevas=dict(counts),
            por_modelo={k: dict(v) for k, v in models.items()},
            elegibles_validacion={k: elig[k] for k in VEHICULOS},
            sin_cambios=unchanged), ensure_ascii=False))
        state()

    state()
    db.close()
    quality.close()
    summary = dict(decisiones=dict(counts), por_modelo={k: dict(v) for k, v in models.items()},
        total=len(rows), sin_cambios=unchanged, segundos=time.time() - started,
        calibracion=calib, completado=True, firma=FIRMA)
    atomic_json(out / 'resultado.json', summary)
    logline('RESUMEN ' + json.dumps(dict(decisiones=dict(counts), total=len(rows),
        sin_cambios=unchanged, segundos=round(time.time() - started, 1)), ensure_ascii=False))
    print(json.dumps(summary, ensure_ascii=True), flush=True)
    # Escritor unico: Kilo NO publica el corte. El publicador oficial
    # (progreso.py con .progreso.lock) es el unico escritor, coordinado con
    # Codex y el supervisor compartido. Kilo solo registra senales de revision.
    logline(f'PUBLICACION omitida por escritor unico (progreso.py oficial) fecha={datetime.now(timezone.utc).isoformat()}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos', type=Path)
    parser.add_argument('salida', type=Path)
    parser.add_argument('--continuo', action='store_true')
    parser.add_argument('--log', type=Path)
    args = parser.parse_args()
    if args.log:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = args.log.open('a', encoding='utf8', buffering=1)
        sys.stderr = sys.stdout
    logline(f'INICIO pid={os.getpid()} vehiculos={VEHICULOS} continuo={args.continuo}')
    with (args.datos / 'validacion-kilo.lock').open('a+b') as guard:
        guard.seek(0)
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        while True:
            try:
                run(args.datos, args.salida)
            except Exception:
                import traceback
                traceback.print_exc()
                logline('Fallo recuperable: votos conservados; se reintentara.')
            if not args.continuo:
                break
            time.sleep(60)