"""Run the nightly report with an explicit mission config."""
import argparse
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path


parser = argparse.ArgumentParser()
parser.add_argument('--config', type=Path, required=True)
parser.add_argument('--provisional', action='store_true')
parser.add_argument('--informe', type=Path)
args = parser.parse_args()
os.environ['SIGE_GNV_MISION_CONFIG'] = str(args.config.resolve())
finalizer = Path(__file__).with_name('finalizar_mision_10.py')
config_data = json.loads(args.config.read_bytes())
state_dir = Path(config_data.get('estado_informe') or (Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset' / 'dataset-mision-10-20261207'))
log = state_dir / 'finalizador.log'
state_dir.mkdir(parents=True, exist_ok=True)
def call_finalizer(*flags):
    try:
        completed = subprocess.run([sys.executable, '-B', str(finalizer), *flags],
            cwd=Path(__file__).resolve().parents[2], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, timeout=3600,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as error:
        with log.open('a', encoding='utf-8') as stream:
            stream.write('finalizer_timeout=3600; checkpoint/logs preserved\n')
            if error.stdout:
                stream.write(error.stdout.decode('utf-8', 'replace') if isinstance(error.stdout, bytes) else error.stdout)
        raise
    with log.open('a', encoding='utf-8') as stream:
        stream.write(completed.stdout or '')
        stream.write(f'finalizer_exit={completed.returncode}\n')
    return completed

def main():
    repo = Path(__file__).resolve().parents[2]
    configured = config_data.get('informe')
    report = args.informe or (Path(configured) if configured else
                              Path('docs/cotizador-dataset/INFORME-CODEX-2026-12-07-0800.md'))
    if not report.is_absolute():
        report = repo / report
    try:
        if not args.provisional:
            wait_result = call_finalizer('--wait-only')
            if wait_result.returncode:
                return wait_result.returncode
        flags = ['--informe', str(report)]
        flags.append('--provisional' if args.provisional else '--wait-supervisor')
        result = call_finalizer(*flags)
        return result.returncode
    except BaseException:
        with log.open('a', encoding='utf-8') as stream:
            stream.write('wrapper_exception:\n' + traceback.format_exc() + '\n')
        raise


if __name__ == '__main__':
    raise SystemExit(main())
