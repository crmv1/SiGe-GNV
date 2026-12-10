"""Reentrena una única configuración SigLIP sobre un corte versionado; train/val solamente."""
import argparse
import hashlib
import json
import msvcrt
import os
import time
from pathlib import Path

import numpy as np
from joblib import dump
from sklearn.svm import SVC

from optimizar_clasificadores_siglip import matrix, metrics, validate_split


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.exists():
        raise FileExistsError(f'No se sobrescribe un experimento existente: {output}')
    root = Path.home() / 'AppData/Local/SIGE-GNV-Dataset/dataset-mision-10-20261207'
    lock_path = root / 'entrenamiento-supervisor.lock'
    guard = lock_path.open('a+b')
    if guard.seek(0, os.SEEK_END) == 0:
        guard.write(b'0')
        guard.flush()
    guard.seek(0)
    try:
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as error:
        guard.close()
        raise RuntimeError('Hay otro trabajo de entrenamiento; no se ejecuta en paralelo.') from error
    try:
        split_bytes = (args.dataset / 'splits.json').read_bytes()
        split = json.loads(split_bytes)
        validate_split(split)
        labels, train, val = split['labels'], split['train'], split['val']
        y = np.asarray([labels.index(row['modelo']) for row in train], dtype=np.int64)
        vy = np.asarray([labels.index(row['modelo']) for row in val], dtype=np.int64)
        x, audit = matrix('siglip', train)
        xv, val_audit = matrix('siglip', val)
        start = time.perf_counter()
        model = SVC(C=3.0, kernel='rbf', class_weight=None, probability=True,
                    random_state=42, cache_size=256)
        model.fit(x, y)
        result = metrics(model, xv, vy, labels)
        output.mkdir(parents=True)
        artifact = output / 'best-validation-candidate.joblib'
        bundle = {
            'kind': 'sklearn_pipeline', 'model': model, 'feature_order': ['siglip'],
            'labels': labels, 'threshold': result['threshold'], 'margin': result['margin'],
            'identity': {
                'dataset_split_sha256': hashlib.sha256(split_bytes).hexdigest(),
                'siglip': audit,
            },
        }
        dump(bundle, artifact, compress=3)
        summary = {
            'dataset': str(args.dataset.resolve()),
            'split_sha256': hashlib.sha256(split_bytes).hexdigest(),
            'train_rows': len(train), 'val_rows': len(val), 'test_read': False,
            'published': False, 'candidate': 'siglip_rbf_svc_c3_unweighted_fixed',
        'selected': {'name': 'siglip_rbf_svc_c3_unweighted_fixed', 'metrics': result},
            'hypothesis': 'Incorporate only the 10 newly audited, non-overlapping official train images; keep v10 validation/test frozen and reuse the previously selected hyperparameters without another sweep.',
            'metrics': result, 'train_counts': {
                label: int(np.sum(y == index)) for index, label in enumerate(labels)
            },
            'embedding_audit_train': audit, 'embedding_audit_val': val_audit,
            'artifact': str(artifact),
            'artifact_sha256': hashlib.sha256(artifact.read_bytes()).hexdigest(),
            'runtime_seconds': time.perf_counter() - start,
        }
        (output / 'summary.json').write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({
            'status': 'complete', 'candidate': summary['candidate'],
            'metrics': result, 'train_rows': len(train), 'val_rows': len(val),
            'test_read': False, 'published': False,
            'artifact': str(artifact), 'artifact_sha256': summary['artifact_sha256'],
        }, ensure_ascii=False), flush=True)
    finally:
        try:
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            guard.close()


if __name__ == '__main__':
    main()
