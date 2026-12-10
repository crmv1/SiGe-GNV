"""Consulta límites reales mediante el protocolo local de Codex, sin turnos de modelo."""
import argparse
import json
import queue
import subprocess
import threading
import time
from pathlib import Path


def read_limits(cli):
    process=subprocess.Popen([str(cli),'app-server','--stdio'],stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf8',
        creationflags=subprocess.CREATE_NO_WINDOW)
    messages=queue.Queue()
    def receive():
        for line in process.stdout:
            try: messages.put(json.loads(line))
            except ValueError: pass
    threading.Thread(target=receive,daemon=True).start()
    def request(identifier,method,params):
        process.stdin.write(json.dumps(dict(id=identifier,method=method,params=params))+'\n')
        process.stdin.flush()
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            message=messages.get(timeout=max(.1,deadline-time.monotonic()))
            if message.get('id')==identifier:
                if 'error' in message:
                    raise RuntimeError(str(message['error'].get('message','Error de límites'))[:300])
                return message['result']
        raise TimeoutError('No respondió la consulta de límites.')
    try:
        request(1,'initialize',dict(clientInfo=dict(name='sige_dataset',version='1.0')))
        process.stdin.write(json.dumps(dict(method='initialized'))+'\n')
        process.stdin.flush()
        response=request(2,'account/rateLimits/read',{})
        return {key:response[key] for key in ('rateLimits','rateLimitsByLimitId') if key in response}
    finally:
        process.terminate()
        try: process.wait(timeout=3)
        except subprocess.TimeoutExpired: process.kill(); process.wait()


def next_available(limits):
    buckets=limits.get('rateLimitsByLimitId') or {'codex':limits.get('rateLimits',{})}
    codex=buckets.get('codex') or limits.get('rateLimits',{})
    windows=[codex.get(key) for key in ('primary','secondary')]
    resets=[window.get('resetsAt') for window in windows if window
            and window.get('usedPercent',0)>=100 and window.get('resetsAt')]
    return max(resets) if resets else None


def exhausted(limits):
    buckets=limits.get('rateLimitsByLimitId') or {}
    codex=buckets.get('codex') or limits.get('rateLimits',{})
    return any(window and window.get('usedPercent',0)>=100
               for window in (codex.get('primary'),codex.get('secondary')))


def retry_delay(attempt, reset=None, now=None):
    """Espera acotada; consultar límites no consume un turno de modelo."""
    now=time.time() if now is None else now
    if reset and reset>now:
        return min(1800,max(60,reset-now+60))
    return min(3600,900*(2**min(max(attempt-1,0),2)))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli',type=Path,required=True)
    parser.add_argument('--salida',type=Path)
    args=parser.parse_args()
    result=read_limits(args.cli)
    if args.salida:
        temporary=args.salida.with_suffix('.tmp')
        temporary.write_text(json.dumps(result,indent=2),encoding='utf8')
        temporary.replace(args.salida)
    print(json.dumps(result))
