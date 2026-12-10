"""Run one versioned SigLIP probe under the existing GPU/training lock.

The SVM fit uses frozen cached embeddings on CPU; it never reads test rows.
"""
import argparse
import json
import msvcrt
import os
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_bytes())
    state = Path(config['estado_informe'])
    state.mkdir(parents=True, exist_ok=True)
    lock_path = state / 'entrenamiento-supervisor.lock'
    log_path = state / 'siglip-v9-reconciled-experiment.log'
    if log_path.exists() or args.output_dir.exists():
        raise FileExistsError('Este experimento está creado; no se sobrescribe.')
    guard = lock_path.open('a+b')
    if guard.seek(0, os.SEEK_END) == 0:
        guard.write(b'0')
        guard.flush()
    guard.seek(0)
    try:
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        guard.close()
        raise RuntimeError('El entrenamiento existente mantiene el lock; no se inicia otro.')
    try:
        root = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
        python = root / 'entornos/cu126/Scripts/python.exe'
        optimizer = Path(__file__).resolve().parent / 'optimizar_clasificadores_siglip.py'
        command = [str(python), '-B', str(optimizer), str(args.config.resolve()),
                   str(args.dataset.resolve()), '--output-dir', str(args.output_dir.resolve())]
        with log_path.open('x', encoding='utf-8') as log:
            log.write(json.dumps({'event': 'start', 'pid_parent': os.getpid(), 'command': command,
                                  'device': 'cpu-frozen-embeddings', 'test_rows_read': False}, ensure_ascii=False) + '\n')
            log.flush()
            child = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
                                     stdout=log, stderr=subprocess.STDOUT,
                                     env={**os.environ, 'USE_TF': '0', 'TRANSFORMERS_OFFLINE': '1', 'HF_HUB_OFFLINE': '1'})
            print(json.dumps({'pid_parent': os.getpid(), 'pid_experiment': child.pid,
                              'dataset': str(args.dataset.resolve()), 'output_dir': str(args.output_dir.resolve()),
                              'lock': str(lock_path)}, ensure_ascii=False), flush=True)
            code = child.wait()
            log.write(json.dumps({'event': 'finished', 'exit_code': code}, ensure_ascii=False) + '\n')
            if code:
                raise subprocess.CalledProcessError(code, command)
    finally:
        try:
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            guard.close()


if __name__ == '__main__':
    main()
