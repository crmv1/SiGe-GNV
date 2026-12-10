"""Entrena EffNetB0 en corte v6 train-only Kilo; usa sólo validación para selección."""
import json,msvcrt,os,subprocess,sys,time
from pathlib import Path
from datetime import datetime
from io_entrenamiento import atomic_json


def main():
    repo=Path(__file__).resolve().parents[2]; root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    cfg_path=Path(sys.argv[1]); cfg=json.loads(cfg_path.read_bytes()); end=cfg['fin']; deadline=datetime.fromisoformat(end).timestamp()
    dataset=repo/'docs/cotizador-dataset/prioritario-10-20261207-v6'; out=dataset/'comparacion-v4/efficientnetb0'; out.mkdir(parents=True,exist_ok=True)
    metrics=out/'metrics.json'
    if metrics.is_file() or time.time()>=deadline: return 0
    lockpath=out.parent/'supervisor.lock'
    with lockpath.open('a+b') as supervisor:
        if supervisor.seek(0,os.SEEK_END)==0: supervisor.write(b'0'); supervisor.flush()
        supervisor.seek(0)
        try: msvcrt.locking(supervisor.fileno(),msvcrt.LK_NBLCK,1)
        except OSError: return 0
        try:
            command=[str(root/'entornos/cu126/Scripts/python.exe'),'-B',str(repo/'scripts/cotizador/entrenar_cuda.py'),
              str(dataset),str(out),'--arquitectura','efficientnetb0','--epochs','30','--solo-validacion',
              '--memoria-reducida','--lr','.001','--lr-backbone','.000001','--ajustar-backbone','3','--paciencia','7','--precision-mixta']
            if (out/'entrenamiento.pt').is_file(): command.append('--reanudar')
            status=out/'estado-etapa.json'; atomic_json(status,{'state':'training','pid':os.getpid(),'command':command,
              'deadline':end,'test_used':False,'publication':False},critical=False)
            with (root/'ciclo.lock').open('a+b') as cycle:
                cycle.seek(0)
                try: msvcrt.locking(cycle.fileno(),msvcrt.LK_NBLCK,1)
                except OSError: return 75
                try:
                    with (out/'entrenamiento.log').open('a',encoding='utf-8') as log:
                        try: result=subprocess.run(command,cwd=repo,stdout=log,stderr=subprocess.STDOUT,
                             timeout=max(1,int(deadline-time.time())),creationflags=subprocess.CREATE_NO_WINDOW)
                        except subprocess.TimeoutExpired: return 0
                finally:
                    cycle.seek(0); msvcrt.locking(cycle.fileno(),msvcrt.LK_UNLCK,1)
            atomic_json(status,{'state':'complete' if result.returncode==0 and metrics.is_file() else 'retry',
              'returncode':result.returncode,'updated':datetime.now().astimezone().isoformat(),'test_used':False},critical=False)
            return result.returncode
        finally:
            supervisor.seek(0); msvcrt.locking(supervisor.fileno(),msvcrt.LK_UNLCK,1)


if __name__=='__main__': raise SystemExit(main())
