"""SHA/documentation audit for the dated Kilo handoff; does not edit decisions."""
import argparse
import csv
import copy
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from dataset import LICENSES
from importar_opencode import canonical_license
from io_entrenamiento import atomic_json


ROOT = Path(__import__('os').environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
REPO = Path(__file__).resolve().parents[2]
DELIVERY = ROOT / 'entrega-kilo-codex-20261207.json'
V7 = REPO / 'docs/cotizador-dataset/prioritario-10-20261207-v7'
STATE = ROOT / 'dataset-mision-10-20261207'


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def phash_bits(value):
    try:
        return int(str(value).strip(), 16)
    except (TypeError, ValueError):
        return None


def hamming(a, b):
    aa, bb = phash_bits(a), phash_bits(b)
    return (aa ^ bb).bit_count() if aa is not None and bb is not None else 999


def generation_evidence(model, title, generation):
    title = (title or '').casefold()
    gen = (generation or '').casefold()
    years = [int(y) for y in re.findall(r'(?<!\d)(19[0-9]{2}|20[0-2][0-9]|2026)(?!\d)', title)]
    years = [y for y in years if 1980 <= y <= 2026]
    code_patterns = {
        'Toyota Hiace': r'\b(?:h50|h100|h200|h300|h30|h40)\b',
        'Toyota Vitz': r'\b(?:xp10|xp90|xp130|xp150)\b',
        'Suzuki Alto': r'\b(?:ha11|ha12|ha23|ha24|ha25|ha35|ha36|ha37)\b',
        'Mazda Familia': r'\b(?:bd|bf|bg|bj|bk|bl|bt|bh)\d?\b',
    }
    pattern = code_patterns.get(model)
    match = re.search(pattern, title) if pattern else None
    if years:
        return {'status': 'year_in_source_title', 'year_evidence': years[0], 'generation_evidence': match.group(0) if match else None}
    if match:
        return {'status': 'generation_in_source_title', 'year_evidence': None, 'generation_evidence': match.group(0)}
    if gen and gen not in ('no_confirmada', 'sin_confirmar', 'unknown'):
        return {'status': 'generation_field', 'year_evidence': None, 'generation_evidence': gen}
    return {'status': 'period_evidence_missing', 'year_evidence': None, 'generation_evidence': None}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--output', type=Path, default=STATE / 'kilo-entrega-v2-audit.json')
    p.add_argument('--build-v8', action='store_true')
    a = p.parse_args()
    delivery_bytes = DELIVERY.read_bytes()
    delivery = json.loads(delivery_bytes)
    base_manifest = json.loads((V7 / 'splits.json').read_bytes())
    base = [r for part in ('train', 'val', 'test') for r in base_manifest[part]]
    base_sha = {r['sha256'].lower(): r for r in base}
    val_test = [r for part in ('val', 'test') for r in base_manifest[part]]
    csv_rows = defaultdict(list)
    with (ROOT / 'consolidado.csv').open('r', encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            if row.get('sha256'):
                csv_rows[row['sha256'].strip().lower()].append(row)
    entries = []
    for model, group in delivery.get('por_modelo', {}).items():
        for item in group.get('shas', []):
            digest = str(item.get('sha256', '')).lower()
            matches = csv_rows.get(digest, [])
            row = matches[0] if matches else {}
            reasons = []
            if len(digest) != 64 or not re.fullmatch(r'[0-9a-f]{64}', digest):
                reasons.append('sha_formato_invalido')
            if digest in base_sha:
                reasons.append('sha_ya_en_v7')
            if not matches:
                reasons.append('sin_fila_consolidado')
            if matches and row.get('modelo') != model:
                reasons.append('modelo_consolidado_no_coincide')
            path = Path(row.get('archivo', '')) if row.get('archivo') else None
            if not path or not path.is_file():
                reasons.append('archivo_ausente')
            elif sha256(path) != digest:
                reasons.append('integridad_sha_falla')
            source = row.get('fuente', '')
            parsed = urlparse(source)
            host = parsed.netloc.casefold().removeprefix('www.')
            source_ok = parsed.scheme == 'https' and host in ('commons.wikimedia.org', 'flickr.com', 'data.mendeley.com')
            if not source_ok:
                reasons.append('procedencia_no_admitida')
            license_name = row.get('licencia', '')
            if license_name not in LICENSES:
                reasons.append('licencia_no_permitida')
            license_url = row.get('licencia_url', '')
            if license_name != 'PERMISO-ESCRITO' and not canonical_license(license_name, license_url):
                reasons.append('url_licencia_no_coincide')
            if not row.get('autor', '').strip():
                reasons.append('autor_vacio')
            title = row.get('titulo', '').strip()
            if not title and host == 'commons.wikimedia.org':
                title = unquote(parsed.path.rsplit('/', 1)[-1]).removeprefix('File:').replace('_', ' ')
            if not title:
                reasons.append('titulo_vacio')
            if not item.get('estado') in ('identidad_validada_procedencia_autorizada', 'identidad_ia_documentada'):
                reasons.append('estado_identidad_no_admitido')
            generation = generation_evidence(model, title, row.get('generacion', ''))
            if generation['status'] == 'period_evidence_missing':
                reasons.append('periodo_1980_2026_sin_evidencia')
            # Similar photos to val/test cannot be moved into train.
            near_eval = []
            near_base_train = []
            if row.get('phash'):
                near_eval = [r['sha256'] for r in val_test if r.get('phash') and hamming(row['phash'], r['phash']) <= 4]
                near_base_train = [r['sha256'] for r in base_manifest['train']
                    if r.get('phash') and hamming(row['phash'], r['phash']) <= 4]
            if near_eval:
                reasons.append('pHash_vecino_de_val_test')
            if near_base_train:
                reasons.append('pHash_duplicado_con_train_v7')
            entries.append({
                'modelo': model, 'sha256': digest, 'certificada': bool(item.get('certificada')),
                'estado_kilo': item.get('estado'), 'motivo_kilo': item.get('motivo'),
                'source_row_count': len(matches), 'archivo': str(path) if path else None,
                'fuente': source, 'autor': row.get('autor'), 'licencia': license_name,
                'licencia_url': license_url, 'titulo': title, 'generacion': row.get('generacion'),
                'phash': row.get('phash'), 'evidencia_periodo': generation,
                'sha_verificado': bool(path and path.is_file() and sha256(path) == digest),
                'near_val_test_sha': near_eval, 'near_train_sha': near_base_train,
                'train_eligible': not reasons, 'motivos_exclusion': reasons,
                'origen_revision': 'kilo_certificada' if item.get('certificada') else 'kilo_ia_documentada',
            })
    # Re-deduplicate Kilo candidates by perceptual hash; retain certified/documented evidence first.
    ordered = sorted(entries, key=lambda e: (not e['certificada'], not e['sha_verificado'], e['sha256']))
    kept = []
    for entry in ordered:
        if not entry['train_eligible'] or not entry.get('phash'):
            kept.append(entry)
            continue
        duplicate = next((prior for prior in kept if prior['train_eligible'] and prior.get('phash')
                          and hamming(entry['phash'], prior['phash']) <= 4), None)
        if duplicate:
            entry['train_eligible'] = False
            entry['motivos_exclusion'].append('pHash_duplicado_dentro_entrega_kilo')
            entry['near_kilo_sha'] = duplicate['sha256']
        kept.append(entry)
    entries = kept
    counts = Counter(e['motivos_exclusion'][0] if e['motivos_exclusion'] else 'eligible_train' for e in entries)
    report = {
        'updated': datetime.now().astimezone().isoformat(),
        'delivery_path': str(DELIVERY), 'delivery_sha256': hashlib.sha256(delivery_bytes).hexdigest(),
        'delivery_generated': delivery.get('generado'), 'delivery_version': delivery.get('version'),
        'delivery_claimed_new': delivery.get('total_nuevas'), 'delivery_claimed_certified': delivery.get('total_certificadas'),
        'delivery_claimed_duplicate_exclusions': delivery.get('total_excluidas_duplicado'),
        'audited_sha_rows': len(entries), 'certified_sha_rows': sum(e['certificada'] for e in entries),
        'eligible_train': sum(e['train_eligible'] for e in entries), 'exclusion_counts_first_reason': dict(counts),
        'base_v7_split_sha256': hashlib.sha256((V7 / 'splits.json').read_bytes()).hexdigest(),
        'human_decisions_changed': 0, 'val_test_modified': False, 'entries': entries,
    }
    atomic_json(a.output, report)
    if a.build_v8:
        out = REPO / 'docs/cotizador-dataset/prioritario-10-20261207-v8b'
        out.mkdir(parents=True, exist_ok=True)
        v8 = copy.deepcopy(base_manifest)
        moved = {'val': [], 'test': []}
        trusted = {'humana', 'certificada_o_referencia'}
        # Improve small human/reference holdouts without moving AI-only rows.
        for part in ('val', 'test'):
            counts_part = Counter(r['modelo'] for r in v8[part])
            for model in [m for m in v8['labels'] if m != '__desconocido__']:
                need = max(0, 20 - counts_part[model])
                if not need:
                    continue
                pool = [r for r in v8['train'] if r['modelo'] == model and r.get('origen_revision') in trusted]
                groups = defaultdict(list)
                for r in pool:
                    groups[r.get('grupo') or 'conservador:' + r['sha256']].append(r)
                existing_other = [r for q in ('train', 'val', 'test') if q != part for r in v8[q]]
                for group, rows_group in sorted(groups.items()):
                    if len(rows_group) > need or any(r.get('origen_revision') not in trusted for r in rows_group):
                        continue
                    group_hashes = {r['sha256'] for r in rows_group}
                    hashes = {r['sha256'] for r in rows_group}
                    others = [s for s in existing_other if s['sha256'] not in group_hashes]
                    if any(r.get('phash') and s.get('phash') and hamming(r['phash'], s['phash']) <= 4
                           for r in rows_group for s in others):
                        continue
                    v8['train'] = [r for r in v8['train'] if r.get('grupo') != group and r['sha256'] not in hashes]
                    v8[part].extend(rows_group); moved[part].extend(r['sha256'] for r in rows_group)
                    need -= len(rows_group)
                    if need <= 0:
                        break
        eligible = [e for e in entries if e['train_eligible']]
        additions = []
        for e in eligible:
            row = next((r for r in csv_rows[e['sha256']] if r.get('modelo') == e['modelo']), None)
            if not row:
                continue
            title = row.get('titulo', '')
            year = e['evidencia_periodo'].get('year_evidence')
            generation = e['evidencia_periodo'].get('generation_evidence') or ''
            merged = dict(row)
            merged.update({'path': row['archivo'], 'anio': year,
                'anio_estado': 'referencia_en_titulo' if year else 'generacion_desde_1980',
                'generacion': generation, 'origen_revision': e['origen_revision'],
                'estado_etiqueta': 'kilo_documentada' if e['certificada'] else 'provisional_ia',
                'identidad_evidencia': e['estado_kilo'], 'kilo_motivo': e['motivo_kilo']})
            merged['grupo'] = row.get('grupo') or 'kilo:' + e['sha256']
            additions.append(merged)
        existing_sha = {r['sha256'].lower() for part in ('train', 'val', 'test') for r in v8[part]}
        additions = [r for r in additions if r['sha256'].lower() not in existing_sha]
        v8['train'].extend(additions)
        split_sha = hashlib.sha256(json.dumps(v8, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        # Assert SHA/group/path and exact-pHash separation before writing this version.
        partitions = ['train', 'val', 'test']
        for field in ('sha256', 'grupo', 'path'):
            sets = [{str(r.get(field) or '').lower() for r in v8[q] if r.get(field)} for q in partitions]
            if any(sets[i] & sets[j] for i in range(3) for j in range(i)):
                raise RuntimeError(f'Fuga {field} al construir v8; no se publica.')
        for p1, p2 in (('train', 'val'), ('train', 'test'), ('val', 'test')):
            if any(a.get('phash') and b.get('phash') and hamming(a['phash'], b['phash']) <= 4
                   for a in v8[p1] for b in v8[p2]):
                raise RuntimeError(f'Fuga pHash <=4 entre {p1}/{p2}; no se publica.')
        if any(r.get('estado_etiqueta') == 'provisional_ia' or r.get('origen_revision') == 'ia_solo_train'
               for q in ('val', 'test') for r in v8[q]):
            raise RuntimeError('v8 val/test contienen filas IA-only; no se publica.')
        split_path = out / 'splits.json'
        atomic_json(split_path, v8)
        rows_path = out / 'manifest-unificado.jsonl'
        tmp = rows_path.with_suffix('.jsonl.tmp')
        with tmp.open('w', encoding='utf-8') as f:
            for part in partitions:
                for row in v8[part]:
                    f.write(json.dumps({'split': part, **row}, ensure_ascii=False) + '\n')
        tmp.replace(rows_path)
        report['v8b'] = {'path': str(out), 'split_sha256': hashlib.sha256(split_path.read_bytes()).hexdigest(),
            'base_v7_sha256': hashlib.sha256((V7 / 'splits.json').read_bytes()).hexdigest(),
            'kilo_added_train': len(additions), 'moved_human_reference_to_val': len(moved['val']),
            'moved_human_reference_to_test': len(moved['test']),
            'counts': {part: dict(Counter(r['modelo'] for r in v8[part])) for part in partitions},
            'human_decisions_changed': 0, 'previous_v5_v7_preserved': True,
            'test_manifest_untouched_until_model_selection': True}
        atomic_json(a.output, report)
    print(json.dumps({k: v for k, v in report.items() if k != 'entries'}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
