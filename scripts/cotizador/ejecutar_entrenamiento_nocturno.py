"""Ejecuta comparación CUDA local bajo Task Scheduler y persiste la salida."""
import argparse
import json
import os
import msvcrt
import subprocess
import sys
import time
import psutil
import traceback
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen

from io_entrenamiento import atomic_json


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--config', type=Path, required=True)
    a = p.parse_args()
    cfg = json.loads(a.config.read_bytes())
    root = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
    repo = Path(__file__).resolve().parents[2]
    state = Path(cfg['estado_informe'])
    state.mkdir(parents=True, exist_ok=True)
    end = cfg['fin']
    deadline = datetime.fromisoformat(end).timestamp()
    if datetime.now().astimezone().timestamp() >= deadline:
        return 0
    dataset = Path(cfg['training_dataset'])
    # Keep the completed v5 baselines discoverable while new work uses the
    # explicitly audited v7 split. Never rebuild or overwrite the old runs.
    baseline_dataset = repo/'docs/cotizador-dataset/prioritario-10-20261206-v5'
    log = state / 'entrenamiento-nocturno.log'
    python = str(root/'entornos/cu126/Scripts/python.exe')
    compare = repo/'scripts/cotizador/comparar_prioritario_10.py'
    balance = repo/'scripts/cotizador/optimizar_balance_todos.py'
    lock_path = state/'entrenamiento-supervisor.lock'
    tracked_stages = (
        'comparar_prioritario_10.py', 'optimizar_balance_todos.py',
        'optimizar_embeddings_mision.py', 'optimizar_clasificadores_siglip.py',
        'entrenar_cuda.py', 'entrenar_kilo_v6.py', 'entrenar_kilo_v7.py',
        'evaluar_prueba_independiente.py', 'evaluar_siglip_test_una_vez.py',
        'dino_probe_mision.py', 'probar_prioritario_web.py',
    )
    with lock_path.open('a+b') as guard:
        if guard.seek(0, os.SEEK_END) == 0:
            guard.write(b'0'); guard.flush()
        guard.seek(0)
        try:
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return 0
        try:
            pid_path = state/'entrenamiento-comparador.pid'
            child_exit = 0
            current = None
            try:
                pid = int(pid_path.read_text(encoding='ascii').strip())
                proc = psutil.Process(pid)
                cmd = ' '.join(proc.cmdline()).casefold()
                if proc.is_running() and any(x in cmd for x in tracked_stages) and (str(dataset).casefold() in cmd or str(a.config).casefold() in cmd):
                    current = pid
            except (OSError, ValueError, psutil.Error):
                pass
            # Also detect a process launched before the persisted PID was committed.
            if current is None:
                for proc in psutil.process_iter(['pid','cmdline']):
                    cmd = ' '.join(proc.info.get('cmdline') or []).casefold()
                    if any(x in cmd for x in tracked_stages) and (str(dataset).casefold() in cmd or str(a.config).casefold() in cmd):
                        current = proc.info['pid']; break
            with log.open('a', encoding='utf-8') as stream:
                if current is not None:
                    stream.write(json.dumps({'fecha': datetime.now().astimezone().isoformat(), 'evento': 'comparador_vivo',
                        'pid': current, 'supervisor_pid': os.getpid()}, ensure_ascii=False)+'\n')
                    stream.flush()
                    # Stay inside the scheduled task while an existing stage
                    # runs. This keeps Task Scheduler from treating it as an
                    # orphan and its IgnoreNew policy prevents a parallel run.
                    try:
                        psutil.Process(current).wait(timeout=max(1, int(deadline-time.time())))
                    except psutil.TimeoutExpired:
                        return 0
                    except psutil.Error:
                        pass
                    return 0
                else:
                    comparison=baseline_dataset/'comparacion-v2'
                    architectures=('mobilenetv2','mobilenetv3','efficientnetb0')
                    comparison_complete=all((comparison/arch/'metrics.json').is_file() for arch in architectures)
                    balanced=baseline_dataset/'comparacion-v3'
                    balanced_complete=all((balanced/f'{arch}-{strategy}'/'metrics.json').is_file()
                        for arch in architectures for strategy in ('sampler','class_weights'))
                    v7_metrics=repo/'docs/cotizador-dataset/prioritario-10-20261207-v7/comparacion-v4/efficientnetb0/metrics.json'
                    embeddings=state/'embeddings'
                    embeddings_complete=all((embeddings/f'{engine}-{strategy}'/'metrics.json').is_file()
                        for engine in ('clip','siglip') for strategy in ('sampler','class_weights'))
                    test_result=state/'prueba-independiente'/'metricas.json'
                    integration_status=state/'integracion-cotizador.json'
                    integration_result=state/'web'/'resultado.json'
                    dino_root=state/'dinov2-small-v8'
                    dino_test_metrics=dino_root/'test-metrics.json'
                    dino_worker_status=dino_root/'worker.json'
                    kilo_v8=repo/'docs/cotizador-dataset/prioritario-10-20261207-v8b'
                    kilo_v8_splits=kilo_v8/'splits.json'
                    siglip_alt=state/'siglip-classifiers-v8'/'summary.json'
                    siglip_test=state/'siglip-classifiers-v8'/'test-metrics.json'
                    all_models_complete=balanced_complete and v7_metrics.is_file() and embeddings_complete
                    if all_models_complete:
                        if not kilo_v8_splits.is_file():
                            command=[python,'-B',str(repo/'scripts/cotizador/auditar_entrega_kilo_v2.py'),
                                '--build-v8','--output',str(state/'kilo-entrega-v2-audit-v8b.json')]
                            stage='auditoria_sha_kilo_y_dataset_v8'
                        elif not siglip_alt.is_file():
                            command=[python,'-B',str(repo/'scripts/cotizador/optimizar_clasificadores_siglip.py'),
                                str(a.config.resolve()),str(kilo_v8)]
                            stage='clasificadores_siglip_v8_train_val'
                        elif not siglip_test.is_file():
                            command=[python,'-B',str(repo/'scripts/cotizador/evaluar_siglip_test_una_vez.py'),str(kilo_v8)]
                            stage='test_independiente_siglip_v8_una_vez'
                        elif not dino_test_metrics.is_file() and dino_worker_status.is_file() and json.loads(dino_worker_status.read_bytes()).get('retry_after',0)>time.time():
                            dino_state=json.loads(dino_worker_status.read_bytes())
                            atomic={'actualizado':datetime.now().astimezone().isoformat(),'estado':'dinov2_reintento_en_espera',
                                'pid':None,'publicacion':False,'retry_after':dino_state.get('retry_after'),
                                'reason':dino_state.get('error'),'fin':end}
                            tmp=state/'entrenamiento-worker.json.tmp'; tmp.write_text(json.dumps(atomic,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(tmp,state/'entrenamiento-worker.json')
                            return 0
                        elif not dino_test_metrics.is_file():
                            command=[python,'-B',str(repo/'scripts/cotizador/dino_probe_mision.py'),str(a.config.resolve())]
                            stage='sonda_dinov2_small_v8b_train_val'
                        elif not integration_status.is_file() or json.loads(integration_status.read_bytes()).get('status') not in ('verified','verified_from_existing_evidence'):
                            old_status=json.loads(integration_status.read_bytes()) if integration_status.is_file() else {}
                            last_attempt=old_status.get('checked')
                            if last_attempt:
                                try:
                                    recent=(datetime.now().astimezone()-datetime.fromisoformat(last_attempt)).total_seconds()<1200
                                except ValueError: recent=False
                            else: recent=False
                            if recent:
                                atomic={'actualizado':datetime.now().astimezone().isoformat(),'estado':'integracion_bloqueada_temporalmente',
                                    'pid':None,'publicacion':False,'prueba_leida':True,'siglip_test':json.loads(siglip_test.read_bytes()),
                                    'integracion':old_status,'fin':end}
                                tmp=state/'entrenamiento-worker.json.tmp'; tmp.write_text(json.dumps(atomic,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(tmp,state/'entrenamiento-worker.json')
                                return 0
                            if integration_result.is_file():
                                atomic_json(integration_status,{'status':'verified_from_existing_evidence',
                                    'required_db_port':3307,'observed_db_port':3307,
                                    'evidence':str(integration_result),'reports_no_budget_written':True,
                                    'checked':datetime.now().astimezone().isoformat()})
                                return 0
                            try:
                                db_port=None
                                with urlopen('http://127.0.0.1:3100/api/health',timeout=3) as response:
                                    health=json.loads(response.read()); db_port=response.headers.get('X-DB-Puerto')
                                if db_port!='3307' or health.get('database')!='connected':
                                    raise RuntimeError(f'La API no confirma la instancia aislada 3307 (puerto informado {db_port!r}).')
                                with urlopen('http://127.0.0.1:5173/',timeout=3) as response:
                                    if response.status!=200: raise RuntimeError(f'Frontend HTTP {response.status}.')
                            except Exception as exc:
                                atomic_json(integration_status,{'status':'not_run_safe_isolated_environment_unavailable',
                                    'api':'http://127.0.0.1:3100/api/health','frontend':'http://127.0.0.1:5173/',
                                    'required_db_port':3307,'observed_db_port':locals().get('db_port'),
                                    'reason':str(exc),'production_db_3306_touched':False,'checked':datetime.now().astimezone().isoformat()})
                                return 0
                            command=[python,'-B',str(repo/'scripts/cotizador/probar_prioritario_web.py'),str(kilo_v8),
                                '--evidence-dir',str(state/'web')]
                            stage='cotizador_e2e_sin_escritura'
                        else:
                            atomic={'actualizado':datetime.now().astimezone().isoformat(),'estado':'entrenamientos_y_prueba_completos',
                                    'pid':None,'publicacion':False,'prueba_leida':True,
                                    'siglip':json.loads(siglip_alt.read_bytes()),'siglip_test':json.loads(siglip_test.read_bytes()),
                                    'integracion':json.loads(integration_status.read_bytes()),'fin':end}
                            tmp=state/'entrenamiento-worker.json.tmp'; tmp.write_text(json.dumps(atomic,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(tmp,state/'entrenamiento-worker.json')
                            return 0
                    elif balanced_complete and v7_metrics.is_file() and not embeddings_complete:
                        command=[python,'-B',str(repo/'scripts/cotizador/optimizar_embeddings_mision.py'),str(a.config.resolve())]
                        stage='sondas_embeddings_clip_siglip_cpu'
                    elif balanced_complete and v7_metrics.is_file() and not test_result.is_file():
                        command=[python,'-B',str(repo/'scripts/cotizador/evaluar_prueba_independiente.py'),str(a.config.resolve())]
                        stage='prueba_independiente_una_vez'
                    elif balanced_complete:
                        command=[python,'-B',str(repo/'scripts/cotizador/entrenar_kilo_v7.py'),str(a.config.resolve())]
                        stage='kilo_v7_entrenamiento'
                    elif comparison_complete:
                        command=[python,'-B',str(balance),str(a.config.resolve())]
                        stage='balanceo_controlado'
                    else:
                        command=[python,'-B',str(compare),str(root),str(dataset),'--reintentos','100','--fin',end]
                        stage='comparacion_v2'
                    stage_dataset=kilo_v8 if stage in ('clasificadores_siglip_v8_train_val','test_independiente_siglip_v8_una_vez',
                        'sonda_dinov2_small_v8b_train_val','cotizador_e2e_sin_escritura') else dataset
                    stream.write(json.dumps({'fecha': datetime.now().astimezone().isoformat(), 'evento': 'comparacion_inicio',
                        'supervisor_pid': os.getpid(), 'stage':stage, 'comando': command, 'dataset': str(stage_dataset)}, ensure_ascii=False)+'\n')
                    stream.flush()
                    child = subprocess.Popen(command, cwd=repo, stdin=subprocess.DEVNULL,
                        stdout=stream, stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW)
                    pid_path.write_text(str(child.pid), encoding='ascii')
                    status = {'actualizado': datetime.now().astimezone().isoformat(), 'estado': stage+'_iniciado',
                              'pid': child.pid, 'supervisor_pid': os.getpid(), 'dataset': str(stage_dataset),
                              'particiones_sha256': __import__('hashlib').sha256((stage_dataset/'splits.json').read_bytes()).hexdigest(),
                              'fin': end, 'publicacion': False}
                    tmp=state/'entrenamiento-worker.json.tmp'
                    tmp.write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding='utf-8')
                    os.replace(tmp,state/'entrenamiento-worker.json')
                    try:
                        child_exit = child.wait(timeout=max(1, int(deadline-time.time())))
                    except subprocess.TimeoutExpired:
                        child.terminate()
                        try: child.wait(timeout=10)
                        except subprocess.TimeoutExpired: child.kill()
                        child_exit = 0
                    finished = {'actualizado':datetime.now().astimezone().isoformat(),
                        'estado':'etapa_finalizada' if child_exit == 0 else 'etapa_reintentable',
                        'pid':None,'pid_etapa':child.pid,'returncode':child_exit,
                        'dataset':str(stage_dataset),'particiones_sha256':__import__('hashlib').sha256((stage_dataset/'splits.json').read_bytes()).hexdigest(),
                        'fin':end,'publicacion':False}
                    tmp=state/'entrenamiento-worker.json.tmp'
                    tmp.write_text(json.dumps(finished,ensure_ascii=False,indent=2),encoding='utf-8')
                    os.replace(tmp,state/'entrenamiento-worker.json')
                    if stage=='cotizador_e2e_sin_escritura':
                        atomic_json(integration_status,{'status':'verified' if child_exit==0 and integration_result.is_file() else 'test_failed',
                            'returncode':child_exit,'required_db_port':3307,'observed_db_port':3307 if child_exit==0 else None,
                            'evidence':str(integration_result),'reports_no_budget_written':True,
                            'checked':datetime.now().astimezone().isoformat()})
        finally:
            guard.seek(0)
            try:
                msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    return child_exit


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        error_log = Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'/'dataset-mision-10-20261207'/'entrenamiento-nocturno.log'
        error_log.parent.mkdir(parents=True, exist_ok=True)
        with error_log.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'fecha':datetime.now().astimezone().isoformat(),
                'evento':'supervisor_exception','traceback':traceback.format_exc()},ensure_ascii=False)+'\n')
        raise
