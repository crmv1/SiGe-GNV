"""Trabajador local real: huellas faltantes, recuperación documental y publicación."""
import csv
import hashlib
import io
import json
import msvcrt
import os
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path
from contextlib import contextmanager
import psutil
from PIL import Image,ImageOps
import imagehash
from io_entrenamiento import atomic_json,temporary_for,commit

REPO=Path(__file__).resolve().parents[2]
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
STATE=ROOT/'nocturna-codex-20261204'
MODELS=['Hyundai Accent','Toyota RAV4','Nissan Sunny','Suzuki Carry']
END=__import__('datetime').datetime.fromisoformat('2026-12-04T08:00:00-04:00').timestamp()

def log(evento,**v):
    with (ROOT/'validacion-codex.log').open('a',encoding='utf8') as f:
        f.write(json.dumps(dict(fecha=__import__('datetime').datetime.now().astimezone().isoformat(),agente='codex:productiva:20261203',evento=evento,**v),ensure_ascii=False)+'\n')

@contextmanager
def lock(name):
    with (ROOT/name).open('a+b') as f:
        f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        try:yield
        finally:f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)

def fingerprints():
    target=ROOT/'consolidado.csv'
    raw=target.read_bytes();rows=list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
    patch={};errors={};counts={m:0 for m in MODELS}
    for r in rows:
        if time.time()>=END:break
        if r['modelo'] not in MODELS:continue
        ph=r.get('phash','')
        if len(ph)==16 and all(c in '0123456789abcdefABCDEF' for c in ph):continue
        try:
            p=Path(r['archivo'])
            with p.open('rb') as f:digest=hashlib.file_digest(f,'sha256').hexdigest()
            if digest!=r['sha256']:raise ValueError('SHA original no coincide')
            with Image.open(p) as im:
                im=ImageOps.exif_transpose(im).convert('RGB')
                patch[r['sha256']]=str(imagehash.phash(im))
            counts[r['modelo']]+=1
        except Exception as e:errors[r['sha256']]=str(e)
    if patch:
        if target.read_bytes()!=raw:raise RuntimeError('Consolidado cambiado por otro escritor; se reintenta sin sobrescribir')
        tmp=temporary_for(target)
        with tmp.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader()
            for r in rows:
                if r['sha256'] in patch:r['phash']=patch[r['sha256']]
                w.writerow(r)
        if target.read_bytes()!=raw:raise RuntimeError('Consolidado cambiado durante preparación; candidato conservado')
        commit(tmp,target)
    atomic_json(STATE/'huellas-productivas.json',dict(fecha=time.time(),por_modelo=counts,sha=list(patch),errores=errors))
    log('huellas_reales',por_modelo=counts,errores=len(errors))
    return len(patch)

def doc_counts():
    with sqlite3.connect((ROOT/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True,timeout=30) as db:
        return {s for s,e in db.execute('SELECT sha,evidence FROM expedientes') if json.loads(e).get('documentos_confirmados')}

def once():
    from recuperar_documentos import run as recover
    before=doc_counts();started=time.time()
    with lock('ciclo.lock'):
        huellas=fingerprints()
        try:
            with lock('documentacion.lock'):
                recover(ROOT,500,90,only_human=True,models=MODELS,use_archives=False,only_pending=True)
            log('fase_humana_documental_cerrada',segundos=time.time()-started)
        except OSError:log('documentacion_humana_ocupada')
        if time.time()<END:
            try:
                with lock('documentacion.lock'):recover(ROOT,1000,120,models=MODELS,use_archives=False,only_pending=True)
            except OSError:log('documentacion_ocupada')
    after=doc_counts()
    from supervisor_nocturno_codex import publish
    p=publish()
    log('lote_productivo',huellas_nuevas=huellas,documentacion_completada=len(after-before),publicacion_codigo=p.returncode,segundos=time.time()-started,error=p.stderr[-500:])
    atomic_json(STATE/'checkpoint-productivo.json',dict(pid=os.getpid(),actualizado=time.time(),documentadas_nuevas_sha=sorted(after-before),huellas_nuevas=huellas,publicacion_codigo=p.returncode,proximo_lote=min(END,time.time()+300),fin=END,vehiculos=MODELS,errores_pendientes=[]))
    with sqlite3.connect((ROOT/'reservas-revision.sqlite').as_uri()+'?mode=ro',uri=True,timeout=30) as db:
        revised=db.execute('SELECT COUNT(*),MAX(fecha) FROM identidad_ia_revisiones').fetchone()
    signature=[len(after),*revised,(ROOT/'consolidado.csv').stat().st_mtime_ns]
    marker=STATE/'firma-corte.json'
    prior=json.loads(marker.read_bytes()) if marker.exists() else None
    if prior!=signature and time.time()<END and psutil.virtual_memory().available>768*1024**2:
        console=Path(sys.executable).with_name('python.exe')
        result=subprocess.run([str(console),'-B',str(REPO/'scripts/cotizador/informe_nocturno_codex.py'),'--provisional'],cwd=REPO,timeout=180,stdout=sys.stdout,stderr=sys.stderr,creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode==0:atomic_json(marker,signature)

def run():
    STATE.mkdir(exist_ok=True)
    sys.stdout=(STATE/'productivo.log').open('a',encoding='utf8',buffering=1);sys.stderr=sys.stdout
    previous=STATE/'huellas-productivas.json'
    if previous.exists() and not (STATE/'huellas-primer-lote.json').exists():
        atomic_json(STATE/'huellas-primer-lote.json',json.loads(previous.read_bytes()))
    with lock('validacion-codex-cinco.lock'):
        pidfile=STATE/'productivo.pid';pidfile.write_text(str(os.getpid()))
        log('trabajador_productivo_iniciado',pid=os.getpid(),fin=END)
        try:
            while time.time()<END:
                try:
                    if psutil.virtual_memory().available<512*1024**2:log('aplazado_ram')
                    else:once()
                except Exception:log('error_productivo_recuperable',error=traceback.format_exc());traceback.print_exc()
                for _ in range(30):
                    if time.time()>=END:break
                    time.sleep(min(10,END-time.time()))
            subprocess.run(['C:/Program Files/nodejs/node.exe',str(REPO/'scripts/cotizador/nocturna_codex.cjs'),'report','--final'],cwd=REPO,timeout=120)
        finally:
            pidfile.unlink(missing_ok=True);log('trabajador_productivo_finalizado',pid=os.getpid())

if __name__=='__main__':
    try:run()
    except OSError as e:
        if e.errno in (13,36):log('instancia_omitida_bloqueo_activo',pid=os.getpid())
        else:raise
