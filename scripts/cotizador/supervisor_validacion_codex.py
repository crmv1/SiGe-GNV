"""Mantiene el validador Codex y la inferencia CUDA con reservas compartidas."""
import json
import msvcrt
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil

REPO = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
STATE = Path(os.environ.get('SIGE_GNV_MISSION_STATE', ROOT / 'validacion-cinco-20261205'))
WORKER = REPO / 'scripts/cotizador/validacion_masiva_10.py'
VISION = REPO / 'scripts/cotizador/vision_nocturna_codex.py'
RECOVER = REPO / 'scripts/cotizador/recuperar_aprobaciones_humanas.py'
PYTHON = Path(os.environ['LOCALAPPDATA']) / 'Programs/Python/Python312/python.exe'
CUDA_PYTHON = ROOT / 'entornos/cu126/Scripts/python.exe'
LOG = ROOT / 'validacion-codex.log'
CONFIG = Path(os.environ.get('SIGE_GNV_MISION_CONFIG', STATE / 'mision.json'))
CFG = json.loads(CONFIG.read_bytes())
END = datetime.fromisoformat(CFG['fin']).timestamp()
MODELS = CFG['vehiculos']
CUDA_ENV = dict(os.environ, SIGE_GNV_MISION_CONFIG=str(CONFIG),
               HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
               TOKENIZERS_PARALLELISM='false')
# Use the already validated CUDA environment for the worker and recovery too.
PYTHON = CUDA_PYTHON


def write_state(**extra):
    STATE.mkdir(parents=True, exist_ok=True)
    value = dict(actualizado=datetime.now(timezone.utc).isoformat(),
                 asignacion=MODELS,
                 trabajador=extra.pop('trabajador', None), **extra)
    temp = STATE / 'supervisor.tmp'
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
    temp.replace(STATE / 'supervisor.json')


def alive(pid, expected_script=None):
    try:
        if pid is None or isinstance(pid, bool):
            return False

        pid = int(pid)

        if pid <= 0:
            return False

        process = psutil.Process(pid)

        if expected_script:
            command = ' '.join(process.cmdline()).casefold()
            if str(expected_script).casefold() not in command:
                return False

        return (
            process.is_running()
            and process.status() != psutil.STATUS_ZOMBIE
        )

    except (TypeError, ValueError, OverflowError,
            psutil.Error, OSError):
        return False


def launch_worker():
    with LOG.open('a', encoding='utf8') as log:
        log.write(json.dumps(dict(fecha=datetime.now().astimezone().isoformat(),
            evento='supervisor_inicia_trabajador', asignacion=MODELS, fin=CFG['fin']),
            ensure_ascii=False) + '\n')
    try:
        process = subprocess.Popen([str(PYTHON), '-B', str(WORKER), str(ROOT),
            str(STATE / 'validacion'), '--continuo', '--fin', CFG['fin'], '--log', str(LOG)],
            cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=CUDA_ENV, creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError as error:
        record('error_inicio_trabajador', error=type(error).__name__, detalle=str(error))
        raise
    (STATE / 'validacion').mkdir(parents=True, exist_ok=True)
    (STATE / 'validacion/trabajador.pid').write_text(str(process.pid), encoding='ascii')
    return process.pid


def launch_recovery():
    recovery_dir = STATE / 'recuperacion'
    recovery_dir.mkdir(parents=True, exist_ok=True)
    args = [str(PYTHON), '-B', str(RECOVER), str(ROOT), str(recovery_dir),
            '--continuo', '--log', str(ROOT / 'recuperacion-humanas-codex.log')]
    for model in MODELS:
        args.extend(['--modelo', model])
    args.extend(['--fin', CFG['fin']])
    try:
        process = subprocess.Popen(args, cwd=REPO, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=CUDA_ENV,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError as error:
        record('error_inicio_recuperacion', error=type(error).__name__, detalle=str(error))
        raise
    (STATE / 'recuperacion.pid').write_text(str(process.pid), encoding='ascii')
    return process.pid


def run():
    STATE.mkdir(parents=True, exist_ok=True)
    if time.time() >= END:
        return
    # Prevent two supervisors from starting competing workers or GPU jobs.
    with (STATE / 'supervisor.lock').open('a+b') as guard:
        guard.seek(0)
        try:
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
        run_locked()


def run_locked():
    next_gpu = 0
    next_recovery = 0
    next_heartbeat = 0
    try:
        # Capture the SHA baseline before either recovery or inference starts.
        subprocess.run([str(PYTHON), '-B', str(REPO/'scripts/cotizador/informe_nocturno_codex.py'), '--init'],
            cwd=REPO, env=CUDA_ENV, timeout=600,
            creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        with LOG.open('a', encoding='utf8') as log:
            log.write(json.dumps(dict(fecha=datetime.now().astimezone().isoformat(),
                evento='baseline_inicial_aplazado', error=type(error).__name__, detalle=str(error)),
                ensure_ascii=False) + '\n')
    while time.time() < END:
        worker_pid = None
        try:
            worker_pid = int((STATE / 'validacion/trabajador.pid').read_text(encoding='ascii').strip())
        except (OSError, ValueError):
            pass
        if not alive(worker_pid, WORKER):
            if psutil.virtual_memory().available >= 512 * 1024**2:
                try:
                    worker_pid = launch_worker()
                    status = 'trabajador_iniciado'
                except OSError:
                    status = 'runtime_no_disponible_reintento'
            else:
                status = 'aplazado_por_memoria'
        else:
            status = 'trabajador_activo'

        recovery_pid = None
        try:
            recovery_pid = int((STATE / 'recuperacion.pid').read_text(encoding='ascii').strip())
        except (OSError, ValueError):
            pass
        ram = psutil.virtual_memory().available
        if time.time() < END and not alive(recovery_pid, RECOVER) and ram >= 768 * 1024**2 and time.time() >= next_recovery:
            try:
                recovery_pid = launch_recovery()
                next_recovery = time.time() + 300
            except OSError:
                next_recovery = time.time() + 300

        resources = psutil.virtual_memory().available
        gpu_state = 'aplazado_por_memoria' if resources < 2 * 1024**3 else 'pendiente'
        if resources >= 2 * 1024**3 and time.time() >= next_gpu and time.time() < END:
            next_gpu = time.time() + 300
            try:
                result = subprocess.run([str(CUDA_PYTHON), '-B', str(VISION), str(CONFIG)],
                    cwd=REPO, env=CUDA_ENV, timeout=max(1, min(1200, END-time.time())),
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                gpu_state = 'lote_cuda_completado' if result.returncode == 0 else 'cuda_reintentable'
                with (STATE / 'GPU.log').open('a', encoding='utf8') as log:
                    log.write(result.stdout or '')
            except (OSError, subprocess.TimeoutExpired) as error:
                gpu_state = 'cuda_reintentable'
                with (STATE / 'GPU.log').open('a', encoding='utf8') as log:
                    log.write(f'{datetime.now().isoformat()} {type(error).__name__}: {error}\n')
        write_state(trabajador=worker_pid, trabajador_activo=alive(worker_pid, WORKER),
                    recuperacion=recuperation_state(recovery_pid),
                    trabajador_estado=status, ram_libre_bytes=resources,
                    gpu_estado=gpu_state, siguiente_revision=time.time()+30,
                    proceso_supervisor=os.getpid())
        if time.time() >= next_heartbeat:
            record('checkpoint_supervisor', supervisor=os.getpid(), trabajador=worker_pid,
                   trabajador_activo=alive(worker_pid, WORKER), recuperacion=recuperation_state(recovery_pid),
                   gpu_estado=gpu_state, ram_libre_bytes=resources, fin=CFG['fin'])
            next_heartbeat = time.time() + 300
        time.sleep(max(1, min(30, END-time.time())))

    # Stop only the children recorded by this supervisor and matching its scripts.
    for pid_file, script in ((STATE / 'validacion/trabajador.pid', str(WORKER)),
                             (STATE / 'recuperacion.pid', str(RECOVER))):
        try:
            pid = int(pid_file.read_text(encoding='ascii').strip())
            child = psutil.Process(pid)
            if script.lower() in ' '.join(child.cmdline()).lower():
                child.terminate()
                try:
                    child.wait(timeout=10)
                except psutil.TimeoutExpired:
                    child.kill()
        except (OSError, ValueError, psutil.Error):
            pass
    write_state(trabajador_activo=False, gpu_estado='plazo_cerrado',
                fin=CFG['fin'], proceso_supervisor=os.getpid())
    try:
        subprocess.run([str(PYTHON), '-B', str(REPO/'scripts/cotizador/informe_nocturno_codex.py')],
            cwd=REPO, env=CUDA_ENV, timeout=300,
            creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        with LOG.open('a', encoding='utf8') as log:
            log.write(json.dumps(dict(fecha=datetime.now().astimezone().isoformat(),
                evento='informe_final_aplazado', error=type(error).__name__, detalle=str(error)),
                ensure_ascii=False) + '\n')


def recuperation_state(pid):
    return dict(pid=pid, activo=alive(pid, RECOVER))


def record(event, **values):
    with LOG.open('a', encoding='utf8') as stream:
        stream.write(json.dumps(dict(fecha=datetime.now().astimezone().isoformat(),
            agente='codex:mision:20261205', evento=event, **values),
            ensure_ascii=False) + '\n')


if __name__ == '__main__':
    run()
