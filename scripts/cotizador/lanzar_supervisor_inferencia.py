"""Short Task Scheduler action that detaches the persistent inference supervisor."""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path


def log(path, **data):
    row = {'at': datetime.now().astimezone().isoformat(), **data}
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')


def recover_stale_startup(state, artifact, log_path, timeout_seconds=180):
    """Recover only a verified supervisor tree stuck before the health endpoint."""
    status_path = state / 'siglip-inference-supervisor.json'
    try:
        status = json.loads(status_path.read_bytes())
        if status.get('event') != 'worker_starting':
            return False
        started = datetime.fromisoformat(status['started'])
        age = (datetime.now().astimezone() - started).total_seconds()
        supervisor_pid = int(status['supervisor_pid'])
        worker_pid = int(status['worker_pid'])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if age < timeout_seconds:
        log(log_path, event='supervisor_startup_in_progress', supervisor_pid=supervisor_pid,
            worker_pid=worker_pid, age_seconds=round(age), timeout_seconds=timeout_seconds)
        return True

    try:
        import psutil
        try:
            supervisor = psutil.Process(supervisor_pid)
            supervisor_cmd = ' '.join(supervisor.cmdline())
        except psutil.NoSuchProcess:
            # The recorded startup tree is already gone. Only relaunch if its
            # recorded worker is gone too; otherwise avoid starting a duplicate.
            try:
                worker = psutil.Process(worker_pid)
                worker_cmd = ' '.join(worker.cmdline())
            except psutil.NoSuchProcess:
                log(log_path, event='stale_state_processes_gone', supervisor_pid=supervisor_pid,
                    worker_pid=worker_pid, age_seconds=round(age))
                return False
            artifact_text = str(artifact.resolve())
            if 'servir_siglip_cotizador.py' in worker_cmd and artifact_text in worker_cmd:
                log(log_path, event='stale_state_supervisor_gone_worker_alive', supervisor_pid=supervisor_pid,
                    worker_pid=worker_pid, age_seconds=round(age))
                return True
            log(log_path, event='stale_state_worker_pid_mismatch', supervisor_pid=supervisor_pid,
                worker_pid=worker_pid, age_seconds=round(age))
            return True
        artifact_text = str(artifact.resolve())
        if 'supervisar_inferencia_siglip.py' not in supervisor_cmd or artifact_text not in supervisor_cmd:
            log(log_path, event='stale_state_pid_mismatch', supervisor_pid=supervisor_pid)
            return True
        descendants = supervisor.children(recursive=True)
        worker_matches = []
        for process in descendants:
            try:
                command = ' '.join(process.cmdline())
                if 'servir_siglip_cotizador.py' in command and artifact_text in command:
                    worker_matches.append(process.pid)
            except psutil.Error:
                continue
        if not worker_matches:
            log(log_path, event='stale_state_no_matching_worker', supervisor_pid=supervisor_pid,
                age_seconds=round(age))
            return True
    except Exception as error:
        log(log_path, event='stale_state_process_check_failed', supervisor_pid=supervisor_pid,
            detail=str(error)[:240])
        return True

    result = subprocess.run(['taskkill.exe', '/F', '/T', '/PID', str(supervisor_pid)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    time.sleep(1)
    if psutil.pid_exists(supervisor_pid):
        log(log_path, event='stale_supervisor_termination_failed', supervisor_pid=supervisor_pid,
            worker_pids=worker_matches, returncode=result.returncode, output=(result.stdout or '')[-300:])
        return True
    log(log_path, event='stale_supervisor_recovered', supervisor_pid=supervisor_pid,
        worker_pids=worker_matches, age_seconds=round(age), returncode=result.returncode,
        output=(result.stdout or '')[-300:])
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', type=Path, required=True, help='Python for worker and supervisor')
    parser.add_argument('--supervisor', type=Path, required=True)
    parser.add_argument('--worker', type=Path, required=True)
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--until', required=True)
    parser.add_argument('--port', type=int, default=3188)
    parser.add_argument('--retry-seconds', type=int, default=15)
    args = parser.parse_args()

    state = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset' / 'dataset-mision-10-20261207'
    state.mkdir(parents=True, exist_ok=True)
    log_path = state / 'siglip-inference-launcher.log'
    pid_path = state / 'siglip-inference-launcher.json'
    for path in (args.python, args.supervisor, args.worker, args.artifact):
        if not path.is_file():
            log(log_path, event='missing_file', path=str(path))
            return 2

    expected_sha = __import__('hashlib').sha256(args.artifact.read_bytes()).hexdigest()
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{args.port}/health', timeout=2) as response:
            health = json.load(response)
        if health.get('model_sha256') == expected_sha:
            log(log_path, event='already_healthy', pid=health.get('pid'), artifact_sha256=expected_sha)
            return 0
        log(log_path, event='port_serves_other_artifact', artifact_sha256=health.get('model_sha256'))
        return 3
    except Exception:
        pass

    # Do not spawn into an occupied listener whose health endpoint failed.
    with socket.socket() as probe:
        probe.settimeout(0.4)
        if probe.connect_ex(('127.0.0.1', args.port)) == 0:
            log(log_path, event='port_busy_health_unavailable', port=args.port)
            return 4
    if recover_stale_startup(state, args.artifact, log_path):
        return 0

    command = [str(args.python), '-B', str(args.supervisor.resolve()),
        '--python', str(args.python.resolve()), '--worker', str(args.worker.resolve()),
        '--artifact', str(args.artifact.resolve()), '--port', str(args.port),
        '--retry-seconds', str(args.retry_seconds), '--until', args.until]
    # A detached process is not tied to the short-lived scheduled action.
    flags = (getattr(subprocess, 'DETACHED_PROCESS', 0x00000008) |
             getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x00000200) |
             getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
    child_log = (state / 'siglip-inference-detached.log').open('ab')
    try:
        child = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[2],
            stdin=subprocess.DEVNULL, stdout=child_log, stderr=subprocess.STDOUT,
            creationflags=flags, close_fds=True)
    finally:
        child_log.close()
    time.sleep(1)
    running = child.poll() is None
    result = {'event': 'detached_supervisor_started' if running else 'detached_supervisor_exited',
        'launcher_pid': os.getpid(), 'supervisor_pid': child.pid, 'supervisor_running': running,
        'artifact_sha256': expected_sha, 'deadline': args.until}
    pid_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    log(log_path, **result)
    return 0 if running else (child.returncode or 1)


if __name__ == '__main__':
    raise SystemExit(main())
