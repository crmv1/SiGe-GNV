"""Create an immutable v9 training candidate from the audited official manifest.

The v8b validation/test partitions stay frozen. Only documentary-eligible
official train rows that are independent of the v8b holdout may be appended.
"""
import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from dataset import LICENSES
from importar_opencode import canonical_license

BASE = ROOT / 'docs/cotizador-dataset/prioritario-10-20261207-v8b'
OFFICIAL = ROOT / 'docs/cotizador-dataset/prioritario-10-20261207-provisional-080152'
DEFAULT_OUT = ROOT / 'docs/cotizador-dataset/prioritario-10-20261207-v9-reconciled'
PARTS = ('train', 'val', 'test')


def file_sha(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def hamming(a, b):
    try:
        return (int(str(a), 16) ^ int(str(b), 16)).bit_count()
    except (TypeError, ValueError):
        return 999


def validate_base(splits):
    seen_sha, seen_path, group_part = set(), set(), {}
    for part in PARTS:
        for row in splits[part]:
            digest = str(row['sha256']).lower()
            path = str(row.get('path') or row.get('archivo') or '').casefold()
            if digest in seen_sha:
                raise ValueError(f'SHA duplicado en v8b: {digest}')
            if path in seen_path:
                raise ValueError(f'Ruta duplicada en v8b: {path}')
            seen_sha.add(digest)
            seen_path.add(path)
            for key in ('grupo', 'grupo_fisico'):
                group = row.get(key)
                if group:
                    prior = group_part.setdefault((key, str(group)), part)
                    if prior != part:
                        raise ValueError(f'Grupo v8b cruza particiones: {key}={group}')
    return seen_sha, seen_path


def build(output, base_dir=BASE, official_dir=OFFICIAL):
    if output.exists():
        raise FileExistsError(f'No se sobrescribe un corte existente: {output}')
    base = json.loads((base_dir / 'splits.json').read_bytes())
    official = json.loads((official_dir / 'manifiesto-entrenamiento-10.json').read_bytes())
    audit = json.loads((official_dir / 'auditoria.json').read_bytes())
    inventory = Path.home() / 'AppData/Local/SIGE-GNV-Dataset/consolidado.csv'
    inventory_sha = hashlib.sha256(inventory.read_bytes()).hexdigest()
    if official.get('consolidado_sha256') != inventory_sha or audit.get('consolidado_sha256') != inventory_sha:
        raise ValueError('El consolidado cambió desde el manifiesto oficial auditado.')
    base_sha, base_paths = validate_base(base)
    heldout = [row for part in ('val', 'test') for row in base[part]]
    heldout_groups = {(key, str(row[key])) for row in heldout for key in ('grupo', 'grupo_fisico') if row.get(key)}
    heldout_hashes = [str(row.get('phash') or '') for row in heldout]
    train_rows = list(base['train'])
    train_hashes = [str(row.get('phash') or '') for row in train_rows]
    train_sha = {str(row['sha256']).lower() for row in train_rows}
    train_paths = {str(row.get('path') or row.get('archivo') or '').casefold() for row in train_rows}
    eligible_labels = set(base['labels'])
    candidates = official.get('particiones', {}).get('train', [])
    added, excluded = [], Counter()
    for row in candidates:
        digest = str(row.get('sha256') or '').lower()
        if digest in base_sha:
            excluded['sha_already_in_v8b'] += 1
            continue
        reasons = []
        if row.get('modelo') not in eligible_labels:
            reasons.append('label_outside_v8b')
        path = Path(row.get('path') or row.get('archivo') or '')
        if not path.is_file():
            reasons.append('file_missing')
        elif len(digest) != 64 or file_sha(path) != digest:
            reasons.append('sha_integrity_failure')
        if not row.get('autor', '').strip():
            reasons.append('author_missing')
        source = str(row.get('fuente') or '')
        if not source.startswith('https://'):
            reasons.append('source_not_https')
        license_name = row.get('licencia')
        if license_name not in LICENSES:
            reasons.append('license_not_allowed')
        elif license_name != 'PERMISO-ESCRITO' and not canonical_license(license_name, row.get('licencia_url', '')):
            reasons.append('license_url_mismatch')
        for key in ('grupo', 'grupo_fisico'):
            group = row.get(key)
            if group and (key, str(group)) in heldout_groups:
                reasons.append('group_overlaps_frozen_holdout')
                break
        phash = row.get('phash')
        try:
            int(str(phash), 16)
        except (TypeError, ValueError):
            reasons.append('phash_missing_or_invalid')
        if phash and any(hamming(phash, value) <= 4 for value in heldout_hashes if value):
            reasons.append('phash_near_frozen_holdout')
        if phash and any(hamming(phash, value) <= 4 for value in train_hashes if value):
            reasons.append('phash_duplicate_with_v8b_train')
        row_path = str(path).casefold()
        if row_path in base_paths or row_path in train_paths:
            reasons.append('path_already_in_v8b')
        if reasons:
            for reason in set(reasons):
                excluded[reason] += 1
            continue
        added.append(dict(row))
        train_hashes.append(str(phash))
        train_sha.add(digest)
        train_paths.add(row_path)

    result = {key: value for key, value in base.items()}
    result['train'] = train_rows + added
    result['reconciliation'] = {
        'source': str(official_dir / 'manifiesto-entrenamiento-10.json'),
        'source_manifest_sha256': file_sha(official_dir / 'manifiesto-entrenamiento-10.json'),
        'source_audit_sha256': file_sha(official_dir / 'auditoria.json'),
        'source_consolidated_sha256': inventory_sha,
        'base_dataset': str(base_dir),
        'base_split_sha256': file_sha(base_dir / 'splits.json'),
        'base_validation_and_test_frozen': True,
        'added_train_rows': len(added),
        'excluded_candidates': dict(excluded),
        'human_decisions_changed': 0,
        'test_used_for_selection': False,
        'official_certification_fields_preserved': True,
        'unknown_class_kept_separate': True,
    }
    # No row is allowed across partitions by SHA, path, group, or near pHash.
    for field in ('sha256', 'path', 'grupo', 'grupo_fisico'):
        values = []
        for part in PARTS:
            vals = set()
            for row in result[part]:
                value = row.get(field) or (row.get('archivo') if field == 'path' else None)
                if value:
                    vals.add(str(value).casefold() if field in ('sha256', 'path') else str(value))
            values.append(vals)
        if any(values[i] & values[j] for i in range(3) for j in range(i + 1, 3)):
            raise ValueError(f'Fuga entre particiones en campo {field}')
    for p1, p2 in (('train', 'val'), ('train', 'test'), ('val', 'test')):
        if any(hamming(a.get('phash'), b.get('phash')) <= 4
               for a in result[p1] for b in result[p2] if a.get('phash') and b.get('phash')):
            raise ValueError(f'Fuga pHash entre {p1} y {p2}')
    if result['val'] != base['val'] or result['test'] != base['test']:
        raise ValueError('Las particiones de evaluación cambiaron')
    output.mkdir(parents=True)
    (output / 'splits.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    with (output / 'manifest-unificado.jsonl').open('w', encoding='utf-8') as stream:
        for part in PARTS:
            for row in result[part]:
                stream.write(json.dumps({'split': part, **row}, ensure_ascii=False) + '\n')
    summary = {
        'dataset': str(output),
        'base_dataset': str(base_dir),
        'base_split_sha256': file_sha(base_dir / 'splits.json'),
        'official_manifest_sha256': file_sha(OFFICIAL / 'manifiesto-entrenamiento-10.json'),
        'official_consolidated_sha256': inventory_sha,
        'partition_counts': {p: len(result[p]) for p in PARTS},
        'class_counts': {label: {p: sum(row.get('modelo') == label for row in result[p]) for p in PARTS}
                         for label in result['labels']},
        'added_train_rows': len(added),
        'added_by_class': dict(Counter(row['modelo'] for row in added)),
        'excluded_candidates': dict(excluded),
        'validation_sha256': file_sha(output / 'splits.json'),
        'validation_test_unchanged': True,
        'human_decisions_changed': 0,
        'all_rows_sha_unique': len({row['sha256'].lower() for p in PARTS for row in result[p]})
            == sum(len(result[p]) for p in PARTS),
    }
    (output / 'reconciliacion.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    with (output / 'manifest-unificado.jsonl').open('r', encoding='utf-8') as stream:
        if sum(1 for _ in stream) != sum(len(result[p]) for p in PARTS):
            raise ValueError('El manifiesto JSONL no coincide con las particiones')
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUT)
    parser.add_argument('--base', type=Path, default=BASE)
    parser.add_argument('--official', type=Path, default=OFFICIAL)
    args = parser.parse_args()
    build(args.output.resolve(), args.base.resolve(), args.official.resolve())
