"""Keep one local SigLIP inference worker alive; an optional deadline is supported."""
import argparse
import hashlib
import json
import msvcrt
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path


def atomic_json(path, payload):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', type=Path, required=True)
    parser.add_argument('--worker', type=Path, required=True)
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--until', help='Optional ISO-8601 shutdown deadline; omit for persistent service')
    parser.add_argument('--port', type=int, default=3188)
    parser.add_argument('--retry-seconds', type=int, default=15)
    args = parser.parse_args()

    deadline = datetime.fromisoformat(args.until).timestamp() if args.until else None
    state_dir = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset' / 'dataset-mision-10-20261207'
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / 'siglip-inference-supervisor.lock'
    log_path = state_dir / 'siglip-inference-supervisor.log'
    state_path = state_dir / 'siglip-inference-supervisor.json'
    if not args.python.is_file() or not args.worker.is_file() or not args.artifact.is_file():
        raise FileNotFoundError('Python, worker o artefacto SigLIP no existe')

    guard = lock_path.open('a+b')
    if guard.seek(0, os.SEEK_END) == 0:
        guard.write(b'0')
        guard.flush()
    guard.seek(0)
    try:
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        guard.close()
        print(json.dumps({'event': 'already_running', 'pid': os.getpid()}), flush=True)
        return 0

    artifact_sha = hashlib.sha256(args.artifact.read_bytes()).hexdigest()
    worker_pid = None
    try:
        with log_path.open('a', encoding='utf-8', buffering=1) as log:
            log.write(json.dumps({'event': 'supervisor_start', 'pid': os.getpid(),
                'artifact': str(args.artifact.resolve()), 'artifact_sha256': artifact_sha,
                'until': args.until, 'retry_seconds': args.retry_seconds}, ensure_ascii=False) + '\n')
            while deadline is None or time.time() < deadline:
                command = [str(args.python), '-B', str(args.worker.resolve()),
                    '--artifact', str(args.artifact.resolve()), '--port', str(args.port)]
                if args.until:
                    command.extend(['--until', args.until])
                started = datetime.now().astimezone().isoformat()
                with log_path.open('a', encoding='utf-8', buffering=1) as worker_log:
                    process = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
                        stdin=subprocess.DEVNULL, stdout=worker_log, stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    worker_pid = process.pid
                    atomic_json(state_path, {'event': 'worker_starting', 'supervisor_pid': os.getpid(),
                        'worker_pid': worker_pid, 'port': args.port, 'artifact': str(args.artifact.resolve()),
                        'artifact_sha256': artifact_sha, 'started': started, 'deadline': args.until})
                    try:
                        wait_timeout = max(1, deadline - time.time()) if deadline is not None else None
                        return_code = process.wait(timeout=wait_timeout)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        try:
                            return_code = process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            return_code = process.wait(timeout=10)
                        worker_log.write(json.dumps({'event': 'worker_deadline', 'pid': worker_pid,
                            'returncode': return_code, 'at': datetime.now().astimezone().isoformat()}) + '\n')
                        break
                    worker_log.write(json.dumps({'event': 'worker_exit', 'pid': worker_pid,
                        'returncode': return_code, 'at': datetime.now().astimezone().isoformat()}) + '\n')
                remaining = deadline - time.time() if deadline is not None else None
                if remaining is not None and remaining <= 0:
                    break
                atomic_json(state_path, {'event': 'worker_retry_wait', 'supervisor_pid': os.getpid(),
                    'last_worker_pid': worker_pid, 'last_returncode': return_code,
                    'retry_seconds': min(args.retry_seconds, remaining) if remaining is not None else args.retry_seconds,
                    'artifact': str(args.artifact.resolve()),
                    'artifact_sha256': artifact_sha, 'deadline': args.until})
                time.sleep(min(args.retry_seconds, remaining) if remaining is not None else args.retry_seconds)
            if deadline is not None:
                atomic_json(state_path, {'event': 'stopped_at_deadline', 'supervisor_pid': os.getpid(),
                    'last_worker_pid': worker_pid, 'artifact': str(args.artifact.resolve()),
                    'artifact_sha256': artifact_sha, 'stopped': datetime.now().astimezone().isoformat(),
                    'deadline': args.until})
                log.write(json.dumps({'event': 'supervisor_deadline', 'pid': os.getpid(),
                    'last_worker_pid': worker_pid, 'at': datetime.now().astimezone().isoformat()}) + '\n')
        return 0
    except BaseException:
        with log_path.open('a', encoding='utf-8') as log:
            log.write(json.dumps({'event': 'supervisor_error', 'pid': os.getpid(),
                'traceback': traceback.format_exc(), 'at': datetime.now().astimezone().isoformat()}, ensure_ascii=False) + '\n')
        raise
    finally:
        try:
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            guard.close()


if __name__ == '__main__':
    raise SystemExit(main())
