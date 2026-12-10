"""Auditoría reproducible y particiones aisladas: nunca escribe votos ni progreso global.

Las aprobaciones de clasificadores sirven solo para train. La evaluación admite
votos humanos, originales certificados y referencias individuales documentadas.
Los grupos conservadores impiden cruces, pero no certifican vehículos físicos.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from PIL import Image
from dataset import UNKNOWN, perceptual_bands
from decisiones_ia import grouping_constraints, individual_acceptances
from openverse_flickr import license_matches

REPO = Path(__file__).resolve().parents[2]
PROVISIONAL = ['Toyota Corolla', 'Hyundai Accent', 'Suzuki Alto', 'Mazda Familia',
               'Toyota Hiace', 'Suzuki Swift', 'Toyota RAV4', 'Toyota Vitz',
               'Nissan Sunny', 'Suzuki Carry']
PARTS = ('train', 'val', 'test')


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')
    temp.replace(path)


def read_csv(path):
    if not path.is_file():
        return []
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def query(root, filename, sql):
    with closing(sqlite3.connect((root / filename).as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute(sql).fetchall()


class Components:
    def __init__(self):
        self.parent = {}

    def find(self, key):
        p = self.parent.setdefault(key, key)
        if p != key:
            self.parent[key] = self.find(p)
        return self.parent[key]

    def join(self, a, b):
        a, b = sorted((self.find(a), self.find(b)))
        self.parent[b] = a


def inspect(row):
    sha, path = row['sha256'], Path(row['archivo'])
    reasons = []
    dimensions = None
    try:
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
                reasons.append('sha_no_coincide')
        with Image.open(path) as image:
            dimensions = image.size
            if min(image.size) < 224:
                reasons.append('resolucion_menor_224')
            image.verify()
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        reasons.append('archivo_invalido:' + type(error).__name__)
    return sha, dict(errores=reasons, dimensiones=dimensions)


def build_groups(rows, constraints=()):
    """Une fuente, autor/colección, grupo declarado y vecinos pHash <=4 bits."""
    union = Components()
    keys = {}
    bands = defaultdict(list)
    neighbors = set()
    for row in rows:
        sha = row['sha256']
        union.find(sha)
        source = unquote(row.get('fuente', '')).rstrip('/').casefold()
        author = row.get('autor', '').strip().casefold().split(' from ', 1)[0]
        bucket = ('coleccion:' + row['modelo']) if 'data.mendeley.com/' in source else 'autor:' + author
        tags = [source, bucket if author else '', row.get('grupo', ''), row.get('grupo_fisico', '')]
        for kind, value in enumerate(tags):
            if value:
                key = (kind, value)
                union.join(sha, keys.setdefault(key, sha))
        try:
            ph = int(row.get('phash', ''), 16)
        except ValueError:
            continue
        seen = set()
        for key in perceptual_bands(ph):
            for previous, other in bands[key]:
                if previous not in seen and (ph ^ other).bit_count() <= 4:
                    union.join(sha, previous)
                    neighbors.add(tuple(sorted((sha, previous))))
                seen.add(previous)
            bands[key].append((sha, ph))
    for _, a, b, decision in constraints:
        if decision in ('mismo', 'duplicada'):
            union.join(a, b)
    conflicts = [(a, b) for _, a, b, d in constraints
                 if d == 'diferentes' and union.find(a) == union.find(b)]
    return union, neighbors, conflicts


def run(root, output, full=False):
    output.mkdir(parents=True, exist_ok=True)
    raw_bytes = (root / 'consolidado.csv').read_bytes()
    # DictReader must see the complete text stream: splitlines() corrupts quoted
    # fields containing newlines and silently drops rows from the SHA inventory.
    raw = list(csv.DictReader(io.StringIO(raw_bytes.decode('utf-8-sig'))))
    inventory = {}
    cross_labels = set()
    repetitions = Counter()
    for row in raw:
        sha = row.get('sha256', '')
        if not re.fullmatch('[0-9a-f]{64}', sha):
            continue
        if sha in inventory:
            repetitions[sha] += 1
            if inventory[sha]['modelo'] != row['modelo']:
                cross_labels.add(sha)
        if sha not in inventory or (not Path(inventory[sha]['archivo']).is_file() and Path(row['archivo']).is_file()):
            inventory[sha] = row
    human = {}
    vote_counts = {}
    for table in ('identidad_calibracion', 'identidad_revision'):
        votes = query(root, 'decisiones.sqlite', f'SELECT modelo,sha,decision FROM {table}')
        vote_counts[table] = dict(Counter(d for _, _, d in votes))
        for label, sha, d in votes:
            if sha in human and human[sha] != (label, d):
                human[sha] = (label, 'conflicto')
            else:
                human[sha] = (label, d)
    # base-revisada is regenerated by Kilo and includes experimental classifier rows.
    # Its revisada field alone is insufficient evidence of an individual review.
    base_rows = read_csv(root / 'base-revisada.csv')
    certified = {}
    visual = {sha: dict(owner=owner, modelo=model, decision=d, evidencia=evidence)
              for sha, owner, model, d, evidence, integrity, date in
              query(root, 'reservas-revision.sqlite', 'SELECT * FROM identidad_ia') if integrity == sha}
    docs = {sha: json.loads(evidence) for sha, evidence in
            query(root, 'documentacion.sqlite', 'SELECT sha,evidence FROM expedientes')}
    offered = json.loads((root / 'elegibles-ia-opencode.json').read_bytes())
    offered_shas = {r['sha256'] for r in offered['elegibles']}
    panel_path = root / 'elegibles-panel.json'
    panel_data = json.loads(panel_path.read_bytes()) if panel_path.is_file() else {'elegibles': []}
    panel_shas = {r['sha256'] for r in panel_data.get('elegibles', []) if r.get('sha256')}
    individually_verified = individual_acceptances(list(inventory.values()), root)
    references = read_csv(REPO / 'docs/cotizador-dataset/referencias-experimentales.csv')
    historical = json.loads((root / 'particiones.json').read_bytes())
    historic_rows = {r['sha256']: r for part in PARTS for r in historical[part]}
    original_inventory_count = len(inventory)
    for sha, row in historic_rows.items():
        if sha not in inventory:
            candidate = dict(row)
            if not Path(row['archivo']).is_file():
                candidate['archivo'] = str(Path.home() / 'AppData/Local/Temp/opencode/piloto-dataset-v1' / row['path'])
            inventory[sha] = candidate
    for ref in references:
        if ref['sha256'] in inventory:
            certified[ref['sha256']] = {**inventory[ref['sha256']], **ref}
    eligible_pool = offered_shas | panel_shas | set(individually_verified) | set(certified) | {s for s, (_, d) in human.items() if d == 'correcto'}
    eligible_pool |= {s for s, r in visual.items() if r['decision'] == 'correcto'}
    eligible_pool |= set(historic_rows)
    constraints = list(grouping_constraints())
    tables = query(root, 'decisiones.sqlite', "SELECT name FROM sqlite_master WHERE name='pares_decisiones'")
    if tables:
        constraints += query(root, 'decisiones.sqlite', 'SELECT modelo,a,b,decision FROM pares_decisiones')
    union, neighbors, group_conflicts = build_groups(list(inventory.values()), constraints)
    selected_rows = list(inventory.values()) if full else [inventory[s] for s in sorted(eligible_pool) if s in inventory]
    integrity = {}
    with ThreadPoolExecutor(max_workers=2) as workers:
        for index, (sha, result) in enumerate(workers.map(inspect, selected_rows)):
            integrity[sha] = result
            if index % 500 == 0:
                print(f'Integridad {index}/{len(selected_rows)}', flush=True)
    write_json(output / 'integridad.json', integrity)
    rejected = defaultdict(list)
    accepted = []
    human_pending = []
    certification_pending = []
    for sha in sorted(eligible_pool):
        row = inventory.get(sha)
        if row is None:
            rejected[sha].append('sin_inventario')
            continue
        row = dict(row)
        # A historical negative is not a certified positive for its folder label.
        if sha in historic_rows and historic_rows[sha]['modelo'] == UNKNOWN:
            row['etiqueta_original'] = row['modelo']
            row['modelo'] = UNKNOWN
        h = human.get(sha)
        doc = docs.get(sha, {})
        if h and h[1] != 'correcto':
            rejected[sha].append('voto_humano_no_positivo')
        if h and h[0] != row.get('etiqueta_original',row['modelo']):
            rejected[sha].append('etiqueta_humana_discrepa')
        if sha in cross_labels:
            rejected[sha].append('sha_etiquetas_contradictorias')
        rejected[sha].extend(integrity.get(sha, {}).get('errores', ['sin_integridad']))
        phash = row.get('phash', '')
        if not re.fullmatch(r'[0-9a-fA-F]{16}', phash):
            rejected[sha].append('phash_ausente_o_invalido')
        historical_certified = sha in historic_rows and historic_rows[sha].get('revisada') == 'si'
        cert_reasons = []
        if not doc.get('documentos_confirmados') and not historical_certified:
            cert_reasons.append('expediente_documental_incompleto')
        if not row.get('autor') or not row.get('fuente', '').startswith('https://') or not license_matches(row.get('licencia', ''), row.get('licencia_url', '')):
            rejected[sha].append('atribucion_o_licencia_incompleta')
        text = unquote(row.get('titulo', '')).replace('_', ' ')
        years = [int(y) for y in re.findall(r'(?<!\d)(?:19\d{2}|20\d{2})(?!\d)', text)]
        if years and max(years) < 1980:
            cert_reasons.append('referencia_temporal_anterior_1980')
        row['anio_estado'] = 'referencia_en_titulo' if years else 'sin_confirmar'
        if cert_reasons:
            certification_pending.append(dict(sha256=sha, modelo=row['modelo'], motivos=cert_reasons))
        if rejected[sha]:
            if h and h[1] == 'correcto':
                human_pending.append(dict(sha256=sha, modelo=row['modelo'], motivos=rejected[sha]))
            continue
        origin = ('humana' if h else 'certificada_o_referencia' if sha in certified or historical_certified else 'ia_solo_train')
        row.update(origen_revision=origin, estado_etiqueta='alta_confianza_ia' if origin == 'ia_solo_train' else 'verificada',
                   certificacion_completa=not cert_reasons,
                   grupo='conservador:' + union.find(sha), path=str(Path(row['archivo']).resolve()))
        accepted.append(row)
    # Keep one representative of each near-identical component; never alter originals.
    duplicate_union = Components()
    for a, b in neighbors:
        duplicate_union.join(a, b)
    deduped = {}
    for row in sorted(accepted, key=lambda r: (r['origen_revision'] == 'ia_solo_train', r['sha256'])):
        deduped.setdefault(duplicate_union.find(row['sha256']), row)
    accepted = list(deduped.values())
    counts = Counter(r['modelo'] for r in accepted if r['modelo'] != UNKNOWN)
    selected = list(PROVISIONAL)
    # Requested labels are fixed; a thin class remains a deficit.
    write_json(output / 'seleccion.json', dict(modelos=selected, meta_originales=500, fecha_limite='2026-12-06T14:00:00-04:00',
        ranking=dict(counts.most_common()), provisional=PROVISIONAL, criterio='originales documentados íntegros deduplicados; diversidad pendiente de confirmar'))
    # Existing evaluation remains reserved. No previous experiment's train may become a new independent test.
    prior_train = set()
    paths = [root / 'particiones.json']
    paths += list((root / 'experimentos-semisupervisados').glob('*/*/splits.json'))
    paths += list((root / 'experimentos').glob('**/splits.json'))
    paths += list(root.glob('dataset_entreno*/splits.json'))
    for manifest in root.glob('manifiesto_entrenamiento*.csv'):
        for row in read_csv(manifest):
            if row.get('particion', row.get('split', 'train')) == 'train':
                prior_train.add(row.get('sha256', ''))
    for path in paths:
        data = json.loads(path.read_bytes())
        prior_train.update(row['sha256'] for row in data.get('train', []) if row.get('sha256'))
    trained_components = {union.find(sha) for sha in prior_train}
    frozen_file = output / 'prueba-fija.json'
    frozen = json.loads(frozen_file.read_bytes()) if frozen_file.is_file() else None
    evaluation_pins = {}
    pin_conflicts = set()
    for part in ('val', 'test'):
        for row in historical[part]:
            evaluation_pins[union.find(row['sha256'])] = part
    for ref in references:
        group = union.find(ref['sha256'])
        part = ref['particion']
        if group in evaluation_pins and evaluation_pins[group] != part:
            pin_conflicts.add(group)
            # Keep a conflicted conservative group intact. Preserve prior training
            # groups out of test; otherwise prefer the historical test reservation.
            evaluation_pins[group] = 'val' if group in trained_components else 'test'
        else:
            evaluation_pins[group] = part
    if frozen:
        for sha in frozen['sha256']:
            evaluation_pins[union.find(sha)] = 'test'
    grouped = defaultdict(list)
    unknown_alias = re.compile(r'\b(yaris|vitz|sentra|sunny|b13|b14|323|familia)\b', re.I)
    for row in accepted:
        label = row['modelo']
        if label not in selected:
            # Other 20 models are not automatically negatives: aliases can overlap.
            if row.get('etiqueta_original') in selected or unknown_alias.search(unquote(row.get('titulo', '') + ' ' + row.get('fuente', ''))):
                continue
            row = dict(row, modelo=UNKNOWN, etiqueta_original=label)
        grouped[union.find(row['sha256'])].append(row)
    splits = dict(labels=selected + [UNKNOWN], train=[], val=[], test=[])
    held = []
    tally = {part: Counter() for part in PARTS}
    totals = Counter(r['modelo'] for values in grouped.values() for r in values)
    for group, values in sorted(grouped.items(), key=lambda item: (item[0] not in evaluation_pins, -len(item[1]), item[0])):
        pin = evaluation_pins.get(group)
        reliable = [r for r in values if r['origen_revision'] != 'ia_solo_train']
        if pin == 'retener':
            held.extend(values)
            continue
        if pin:
            chosen = pin
        elif reliable:
            label = values[0]['modelo']
            # Approximate 70/15/15 while keeping conservative groups intact.
            options = ('test','val','train') if group not in trained_components else ('val','train')
            chosen = min(options, key=lambda p: tally[p][label] / max(1, totals[label] * (.7 if p == 'train' else .15)))
        else:
            chosen = 'train'
        if chosen in ('val', 'test'):
            if reliable:
                held.extend(r for r in values if r not in reliable)
                values = reliable
            else:
                # IA-only labels are train-only; move an otherwise empty pinned
                # group to train rather than losing usable training rows.
                chosen = 'train'
        splits[chosen].extend(values)
        tally[chosen].update(r['modelo'] for r in values)
    if frozen:
        new_test = {r['sha256'] for r in splits['test']}
        if new_test != set(frozen['sha256']):
            raise ValueError('La prueba fija cambió; crear un nuevo corte explícito sin alterar este.')
    else:
        write_json(frozen_file, dict(sha256=sorted(r['sha256'] for r in splits['test']),
            creada=datetime.now(timezone.utc).isoformat(), nota='Inmutable; no usada para elegir arquitectura ni umbrales. Independencia histórica por auditar.'))
    leakage = {}
    for key in ('sha256', 'grupo', 'path'):
        sets = [{r[key] for r in splits[p]} for p in PARTS]
        leakage[key] = sum(len(a & b) for i, a in enumerate(sets) for b in sets[i + 1:])
    missing = {p: sorted(set(splits['labels']) - {r['modelo'] for r in splits[p]}) for p in PARTS}
    old_test_seen = [r['sha256'] for r in splits['test'] if union.find(r['sha256']) in trained_components]
    independent = [r for r in splits['test'] if r['sha256'] not in set(old_test_seen)]
    write_json(output/'prueba-independiente.json',dict(fotos=independent,
        clases_ausentes=sorted(set(splits['labels'])-{r['modelo'] for r in independent}),
        nota='Reservada, no evaluar durante comparación. Ausencia de entrenamiento histórico comprobable solo para manifiestos encontrados.'))
    report = dict(generado=datetime.now(timezone.utc).isoformat(), consolidado_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        filas=len(raw), sha_unicos=original_inventory_count, sha_con_archivo_historico=len(inventory), filas_repetidas=sum(repetitions.values()),
        sha_etiquetas_contradictorias=sorted(cross_labels), votos_humanos=vote_counts,
        elegibles_opencode_declaradas=offered['n'], elegibles_opencode_unicas=len(offered_shas),
        elegibles_panel_sha_unicas=len(panel_shas), decisiones_individuales_ia_validas_sha=len(individually_verified),
        elegibilidad_entrenamiento='Identidad humana/IA por SHA, integridad, originalidad, autor, fuente y licencia verificable; IA solo va a train.',
        requisitos_adicionales_certificacion='Expediente confirmado y referencia temporal comprobada; quedan registrados por SHA sin bloquear entrenamiento cuando autor, fuente y licencia son verificables.',
        pendientes_certificacion=len(certification_pending),
        grupos_con_pines_val_test_conflictivos_resueltos=len(pin_conflicts),
        etiquetas_revision_opencode=dict(Counter(r.get('metodo_revision', '') for r in offered['elegibles'])),
        integridad_completa=full, archivos_comprobados=len(integrity), archivos_con_error=sum(bool(v['errores']) for v in integrity.values()),
        aprobaciones_humanas_pendientes=human_pending, pares_phash_cercanos=len(neighbors),
        conflictos_agrupacion_conservadora=len(group_conflicts), aptas_tras_dedup=dict(counts.most_common()),
        particiones={p: dict(tally[p]) for p in PARTS}, filtraciones=leakage, clases_ausentes=missing,
        prueba_con_grupo_previamente_entrenado=old_test_seen,
        publicable=False, motivo='Evaluación exploratoria; falta independencia física, años, diversidad y prueba boliviana. No promover automáticamente.',
        grupos='Conservadores por autor, colección/clase, fuente, pHash y relaciones. No equivalen a vehículos físicos certificados.')
    write_json(output / 'rechazos.json', {s: reasons for s, reasons in rejected.items() if reasons})
    write_json(output / 'certificacion-pendiente.json', certification_pending)
    write_json(output / 'reservadas.json', held)
    write_json(output / 'splits.json', splits)
    write_json(output / 'auditoria.json', report)
    print(json.dumps(dict(seleccion=selected, aptas=counts, particiones=report['particiones'], clases_ausentes=missing, filtraciones=leakage), ensure_ascii=True), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos', type=Path)
    parser.add_argument('salida', type=Path)
    parser.add_argument('--integridad-completa', action='store_true')
    args = parser.parse_args()
    run(args.datos, args.salida, args.integridad_completa)
