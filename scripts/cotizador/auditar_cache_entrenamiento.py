"""Audita caché congelada antes de reanudar; no modifica artefactos fuente."""
import argparse
import hashlib
import json
import os
import time
from pathlib import Path

import torch
import torchvision


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('dataset', type=Path)
    p.add_argument('output', type=Path)
    a = p.parse_args()
    split_raw = (a.dataset / 'splits.json').read_bytes()
    split = json.loads(split_raw)
    split_hash = hashlib.sha256(split_raw).hexdigest()
    identity = json.loads((a.output / 'cache-identidad.json').read_bytes())
    if identity.get('particiones') != split_hash:
        raise SystemExit('INCOMPATIBLE: splits SHA no coincide')
    expected = {'train_original': len(split['train']), 'train_aug': len(split['train']),
                'val_original': len(split['val']), 'test_original': len(split['test'])}
    # Width is the input width of the final classifier layer. MobileNetV3
    # Small emits 1024 features after replacing only its last classifier layer.
    from torchvision import models
    constructors = {
        'efficientnetb0': (models.efficientnet_b0, models.EfficientNet_B0_Weights.DEFAULT),
        'mobilenetv2': (models.mobilenet_v2, models.MobileNet_V2_Weights.DEFAULT),
        'mobilenetv3': (models.mobilenet_v3_small, models.MobileNet_V3_Small_Weights.DEFAULT),
    }
    if identity['arquitectura'] not in constructors:
        raise SystemExit(f"INCOMPATIBLE: arquitectura desconocida {identity['arquitectura']!r}")
    constructor, enum = constructors[identity['arquitectura']]
    model = constructor(weights=None)
    width = int(model.classifier[-1].in_features)
    del model
    report = {'created': time.time(), 'dataset_sha256': split_hash,
              'feature_width': width,
              'identity': identity, 'expected_rows': expected,
              'torch': torch.__version__, 'torchvision': torchvision.__version__,
              'weights_url': enum.url, 'preprocessing': repr(enum.transforms()),
              'trainer_sha256': sha(Path(__file__).with_name('entrenar_cuda.py')),
              'sources': {}, 'blocks': {}, 'provenance': 'ordered splits.json + exact source SHA + torchvision DEFAULT transforms'}
    source_results = {}
    for part_name, count in expected.items():
        part, variant = part_name.split('_', 1)
        folder = a.output / 'cache'
        entries = []
        block_size = 1  # existing runs used --memoria-reducida
        for i in range(count):
            f = folder / f'{part}_{variant}_{i}.pt'
            if not f.is_file():
                continue
            loaded = torch.load(f, map_location='cpu', weights_only=True)
            shape = tuple(loaded.shape) if hasattr(loaded, 'shape') else None
            wanted = (min(block_size, count - i * block_size), width)
            valid = shape == wanted
            entries.append({'index': i, 'bytes': f.stat().st_size,
                            'sha256': sha(f), 'shape': shape, 'valid': valid})
            if not valid:
                raise SystemExit(f'INCOMPATIBLE block {f.name}: {shape}, wanted {wanted}')
        rows = split[part]
        if variant == 'aug':
            rows = split['train']
        source_key = 'train' if variant == 'aug' else part
        checked = source_results.get(source_key, {}).get('checked', 0)
        bad = source_results.get(source_key, {}).get('errors')
        if bad is None:
            bad = []
        for row in (() if source_key in source_results else rows):
            source = Path(row['path'])
            if not source.is_absolute():
                source = a.dataset / source
            if not source.is_file():
                bad.append({'sha256': row.get('sha256'), 'reason': 'missing', 'path': str(source)})
                continue
            actual = sha(source)
            if actual != row.get('sha256'):
                bad.append({'sha256': row.get('sha256'), 'reason': 'sha_mismatch', 'path': str(source), 'actual': actual})
            checked += 1
        source_results[source_key] = {'checked': checked, 'expected': len(rows), 'errors': bad}
        report['sources'][part_name] = source_results[source_key]
        report['blocks'][part_name] = {'present': len(entries), 'expected': count,
                                      'complete': len(entries) == count, 'valid': all(e['valid'] for e in entries),
                                      'entries': entries}
    needed = ('train_original', 'val_original')
    present_ok = all(x['valid'] and [e['index'] for e in x['entries']] == list(range(x['present']))
                     for x in report['blocks'].values())
    report['resume_compatible'] = (all(report['blocks'][k]['present'] == expected[k] for k in needed)
        and all(not report['sources'][k]['errors'] and report['sources'][k]['checked'] == report['sources'][k]['expected']
                for k in ('train_original', 'train_aug', 'val_original', 'test_original'))
        and present_ok)
    report['missing_blocks_can_be_recomputed'] = [k for k, v in report['blocks'].items() if not v['complete']]
    report['compatible_for_resume'] = report['resume_compatible']
    root = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
    target = root / 'dataset-mision-10-20261207' / f'cache-compatibilidad-v5-{identity["arquitectura"]}.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, target)
    print(json.dumps({k: report[k] for k in ('dataset_sha256', 'identity', 'sources', 'compatible_for_resume')}, ensure_ascii=False))
    raise SystemExit(0 if report['compatible_for_resume'] else 2)


if __name__ == '__main__':
    main()
