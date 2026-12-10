"""Un recolector CPU, checkpoint Openverse y plazo fijo; nunca aprueba identidades."""
import json,msvcrt,os,sys,time,traceback
from pathlib import Path
from datetime import datetime
from openverse_flickr import collect
from io_entrenamiento import atomic_json
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
STATE=ROOT/'nocturna-codex-20261204'
END=datetime.fromisoformat('2026-12-04T08:00:00-04:00').timestamp()
MODELS=['Hyundai Accent','Toyota RAV4','Nissan Sunny','Suzuki Carry']
def run():
    sys.stdout=(STATE/'fuentes.log').open('a',encoding='utf8',buffering=1);sys.stderr=sys.stdout
    with (STATE/'fuentes.lock').open('a+b') as lock:
        lock.seek(0)
        try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:return
        atomic_json(STATE/'fuentes-pid.json',dict(pid=os.getpid(),inicio=time.time(),fin=END))
        for provider in ('flickr','wikimedia'):
            out=ROOT/'entrada'/f'codex-nocturna-openverse-{provider}-20261203'
            while time.time()<END:
                try:retry=collect(out,20,1,resume=True,sweep=True,known=[ROOT/'consolidado.csv'],provider=provider,selected=MODELS,deadline=END)
                except Exception:traceback.print_exc();retry=time.time()+1800
                atomic_json(STATE/'fuentes-checkpoint.json',dict(pid=os.getpid(),proveedor=provider,destino=str(out),actualizado=time.time(),retry_at=retry,fin=END))
                if not retry:break
                while time.time()<min(retry,END):time.sleep(max(.1,min(30,min(retry,END)-time.time())))
        atomic_json(STATE/'fuentes-fin.json',dict(pid=os.getpid(),fin=time.time()))
if __name__=='__main__':run()
