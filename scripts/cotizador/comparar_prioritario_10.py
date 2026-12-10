"""Un único entrenamiento CUDA, bajo ciclo.lock; checkpoints y cero publicación."""
import argparse
import hashlib
import json
import msvcrt
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from io_entrenamiento import atomic_json

def write_json(path,data):
    atomic_json(path,data)


def run(root, dataset, deadline=None):
    signature = hashlib.sha256((dataset/'splits.json').read_bytes()).hexdigest()
    experiments = dataset/'comparacion-v2'
    experiments.mkdir(exist_ok=True)
    status_path = experiments/'estado.json'
    with (root/'ciclo.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            write_json(status_path,dict(estado='aplazado_bloqueo',pid=os.getpid(),particiones=signature))
            return 75
        try:
            for architecture in ('mobilenetv3','mobilenetv2','efficientnetb0'):
                if deadline is not None and time.time() >= deadline:
                    write_json(status_path,dict(estado='plazo_cerrado',pid=os.getpid(),particiones=signature,
                        actualizado=time.time(),solo_validacion=True,publicacion=False))
                    return 0
                output = experiments/architecture
                if (output/'metrics.json').is_file():
                    continue
                state = dict(estado='entrenando',arquitectura=architecture,pid=os.getpid(),particiones=signature,
                             actualizado=time.time(),solo_validacion=True,publicacion=False)
                write_json(status_path,state)
                command = [sys.executable,str(Path(__file__).with_name('entrenar_cuda.py')),str(dataset),str(output),
                    '--arquitectura',architecture,'--epochs','30','--solo-validacion','--memoria-reducida',
                    '--ajustar-backbone','3','--lr','.001','--lr-backbone','.00001','--paciencia','7']
                if (output/'entrenamiento.pt').is_file():
                    command.append('--reanudar')
                # Log survives a closed conversation. No test scores used in this loop.
                with (experiments/f'{architecture}.log').open('a',encoding='utf8') as log:
                    child = subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT)
                    state['hijo']=child.pid
                    write_json(status_path,state)
                    try:
                        code=child.wait(timeout=max(1, deadline-time.time()) if deadline is not None else None)
                    except subprocess.TimeoutExpired:
                        child.terminate()
                        try:
                            child.wait(timeout=20)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait()
                        write_json(status_path,dict(**{**state,'estado':'interrumpido_por_plazo',
                            'codigo':None,'actualizado':time.time(),
                            'nota':'Se detuvo al vencer la misión; se conservan checkpoints existentes.'}))
                        return 0
                if code:
                    write_json(status_path,dict(**{**state,'estado':'fallo','codigo':code,'actualizado':time.time()}))
                    return code
                metrics=json.loads((output/'metrics.json').read_bytes())
                print(json.dumps(dict(arquitectura=architecture,accuracy=metrics['accuracy'],
                    cobertura=metrics['coverage'],precision_aceptada=metrics['accepted_accuracy'])),flush=True)
            summary=[]
            for architecture in ('mobilenetv2','mobilenetv3','efficientnetb0'):
                metrics=json.loads((experiments/architecture/'metrics.json').read_bytes())
                summary.append(dict(arquitectura=architecture,accuracy=metrics['accuracy'],
                    macro_f1=metrics['classification']['macro avg']['f1-score'],
                    cobertura=metrics['coverage'],precision_aceptada=metrics['accepted_accuracy'],
                    falsos_desconocidos=metrics['unknown_false_accept_rate']))
            summary.sort(key=lambda m:(m['macro_f1'],m['accuracy']),reverse=True)
            write_json(experiments/'comparacion.json',dict(particion='val',resultados=summary,
                publicable=False,razon='Requiere prueba independiente completa y validación en navegador.'))
            write_json(status_path,dict(estado='completado',pid=os.getpid(),particiones=signature,actualizado=time.time()))
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
    return 0


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--reintentos',type=int,default=30)
    parser.add_argument('--fin',help='Plazo ISO-8601 para detener el comparador local.')
    args=parser.parse_args()
    deadline=__import__('datetime').datetime.fromisoformat(args.fin).timestamp() if args.fin else None
    supervisor=args.dataset/'comparacion-supervisor.lock'
    with supervisor.open('a+b') as guard:
        guard.seek(0)
        try:
            msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            raise SystemExit('Ya existe un comparador prioritario activo.')
        for attempt in range(args.reintentos+1):
            if deadline is not None and time.time() >= deadline:
                break
            result=run(args.datos,args.dataset,deadline)
            if result==0:
                break
            status=args.dataset/'comparacion-v2/estado.json'
            state=json.loads(status.read_bytes())
            log=args.dataset/'comparacion-v2'/f"{state.get('arquitectura','')}.log"
            reason=log.read_text(encoding='utf8',errors='replace')[-1800:] if log.is_file() else ''
            resource_failure=result in (75,-1,4294967295) or 'MiB de RAM libre' in reason
            if not resource_failure or attempt==args.reintentos:
                break
            write_json(status,{**state,'estado':'esperando_recursos','reintento':attempt+1,'actualizado':time.time()})
            # Child exited and ciclo.lock was released; other agents continue normally.
            time.sleep(min(45,random.uniform(11,39),max(1,deadline-time.time()) if deadline is not None else 45))
        raise SystemExit(result)
