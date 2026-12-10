"""Completa senales CUDA pendientes; cache persistente y un solo recolector."""
import csv,json,msvcrt,os,sqlite3,subprocess,sys,time
from pathlib import Path
from io_entrenamiento import atomic_json
from recursos import local_resources
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
REPO=Path(__file__).resolve().parents[2]
CONFIG=Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'mision-nocturna-activa.json'
CFG=json.loads(CONFIG.read_bytes());STATE=Path(CFG['estado'])
END=__import__('datetime').datetime.fromisoformat(CFG['fin']).timestamp()
GPU=ROOT/'entornos/cu126/Scripts/python.exe'
def run():
    if time.time()>=END:return
    if local_resources(ROOT)['ram_libre']<2*1024**3:
        atomic_json(STATE/'GPU.json',dict(fecha=time.time(),estado='aplazado_RAM',pid=os.getpid()));return
    with (ROOT/'ciclo.lock').open('a+b') as guard:
        guard.seek(0)
        try:msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:return
        rows=[r for r in csv.DictReader((ROOT/'consolidado.csv').open(encoding='utf-8-sig',newline='')) if r['modelo'] in CFG['vehiculos']]
        manifest=STATE/'vision.csv'
        with manifest.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
        jobs=[]
        for engine,rev in [('clip','1a25a446712ba5ee05982a381eed697ef9b435cf'),('siglip','7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed')]:
            with sqlite3.connect(ROOT/f'{engine}.sqlite',timeout=30) as db:seen={k for k, in db.execute('SELECT key FROM triage INNER JOIN vectores USING(key)')}
            missing=sum(f'{rev}:{r["sha256"]}:{r["modelo"]}' not in seen for r in rows)
            if missing:jobs.append((engine,missing,[str(GPU),'-B',str(REPO/'scripts/cotizador/clip_preliminar.py'),str(manifest),str(ROOT/f'{engine}.sqlite'),'--motor',engine,'--limite','64','--dispositivo','cuda']))
        with sqlite3.connect(ROOT/'deteccion.sqlite',timeout=30) as db:seen={s for s, in db.execute('SELECT sha FROM deteccion')}
        missing=sum(r['sha256'] not in seen for r in rows)
        weights=ROOT/'fuentes/ssdlite320_mobilenet_v3_large_coco-a79551df.pth'
        if missing and weights.exists():jobs.append(('detector',missing,[str(GPU),'-B',str(REPO/'scripts/cotizador/detectar_vehiculos.py'),str(manifest),str(ROOT/'deteccion.sqlite'),str(weights),'--limite','64','--dispositivo','cuda']))
        env=dict(os.environ,HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',TOKENIZERS_PARALLELISM='false')
        for engine,count,cmd in jobs:
            if time.time()>=END:break
            atomic_json(STATE/'GPU.json',dict(fecha=time.time(),pid=os.getpid(),motor=engine,pendientes=count,estado='inferencia_cuda_sin_entrenamiento'))
            with (STATE/'GPU.log').open('a',encoding='utf8') as output:
                p=subprocess.run(cmd,cwd=REPO,env=env,stdout=output,stderr=output,timeout=min(900,max(1,END-time.time())),creationflags=subprocess.CREATE_NO_WINDOW)
            atomic_json(STATE/'GPU.json',dict(fecha=time.time(),motor=engine,pendientes_antes=count,codigo=p.returncode,pid=os.getpid()))
        if not jobs:atomic_json(STATE/'GPU.json',dict(fecha=time.time(),estado='caches_completas_reutilizadas',pid=os.getpid(),fotos=len(rows)))
if __name__=='__main__':
    run()
    # El mismo disparador mantiene contadores de entrenamiento sin lanzar otro supervisor.
    corte=STATE/'corte-actual.json'
    if time.time()<END and (not corte.exists() or time.time()-corte.stat().st_mtime>1800) and local_resources(ROOT)['ram_libre']>768*1024**2:
        console=Path(sys.executable).with_name('python.exe')
        with (STATE/'actualizar-corte.log').open('a',encoding='utf8') as output:
            subprocess.run([str(console),'-B',str(REPO/'scripts/cotizador/informe_nocturno_codex.py'),'--provisional'],cwd=REPO,stdout=output,stderr=output,timeout=180,creationflags=subprocess.CREATE_NO_WINDOW)
