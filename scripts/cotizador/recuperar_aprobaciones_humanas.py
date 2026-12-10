"""Recupera huellas y expedientes de votos humanos; no escribe decisiones."""
import argparse
import csv
import hashlib
import io
import json
import logging
import msvcrt
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from collections import Counter
from contextlib import closing
from pathlib import Path
from PIL import Image,ImageOps
import imagehash
from decisiones_ia import identity_votes,human_acceptances,records
from io_entrenamiento import atomic_json,commit,temporary_for
from recuperar_documentos import local_metadata,run as recover_docs
from revision_masiva import remember_eligible,TOP10

REPO=Path(__file__).resolve().parents[2]


def once(root,out,models=None):
    started=time.time()
    positive={(m,s) for (m,s),vote in identity_votes(root).items() if vote=='correcto'}
    if models is not None:
        positive={(m,s) for m,s in positive if m in models}
    raw=(root/'consolidado.csv').read_bytes()
    items=list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
    inventory={r['sha256']:r for r in items}
    metadata=local_metadata(root,{s for _,s in positive})
    updates={};issues={};computed=0
    with closing(sqlite3.connect(root/'huellas.sqlite',timeout=30)) as db:
        for model,sha in positive:
            row=inventory.get(sha)
            if not row:issues[sha]=['SHA aprobado sin fila en consolidado'];continue
            row=dict(row);path=Path(row.get('archivo',''))
            try:
                with path.open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
                if actual!=sha:issues[sha]=['El archivo local no coincide con el SHA aprobado; no se cambia el voto.'];continue
                if not re.fullmatch('[0-9a-fA-F]{16}',row.get('phash','')):
                    with Image.open(path) as image:
                        image=ImageOps.exif_transpose(image).convert('RGB')
                        ph=str(imagehash.phash(image));mirror=str(imagehash.phash(ImageOps.mirror(image)))
                    row['phash']=ph;computed+=1
                    stat=path.stat()
                    db.execute('INSERT OR REPLACE INTO fingerprints VALUES (?,?,?,?,?,?)',
                        (str(path),stat.st_size,stat.st_mtime_ns,sha,ph,mirror))
                # Fill absent fields only, from an archived per-photo record with exact SHA.
                for evidence in metadata.get(sha,[]):
                    for key in ('autor','fuente','licencia','licencia_url','descarga'):
                        if not row.get(key) and evidence.get(key):row[key]=evidence[key]
                if row!=inventory[sha]:updates[sha]=row
            except (OSError,ValueError) as error:issues[sha]=[f'Archivo no verificable: {type(error).__name__}: {error}']
        db.commit()
    if updates:
        # Re-read the current snapshot and merge by SHA, preserving all other fields.
        for attempt in range(5):
            current=(root/'consolidado.csv').read_bytes()
            rows=list(csv.DictReader(io.StringIO(current.decode('utf-8-sig'))))
            names=list(rows[0]);temporary=temporary_for(root/'consolidado.csv')
            with temporary.open('w',encoding='utf-8-sig',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=names);writer.writeheader()
                for row in rows:
                    patch=updates.get(row['sha256'],{})
                    for key in ('phash','autor','fuente','licencia','licencia_url','descarga'):
                        if ((key=='phash' and not re.fullmatch('[0-9a-fA-F]{16}',row.get(key,''))) or not row.get(key)) and patch.get(key):row[key]=patch[key]
                    writer.writerow(row)
            if (root/'consolidado.csv').read_bytes()!=current:continue
            commit(temporary,root/'consolidado.csv');break
        else:raise RuntimeError('Consolidado ocupado por otro escritor; actualizaciones conservadas para reintento.')
    atomic_json(out/'huellas.json',dict(positivas=len(positive),huellas_nuevas=computed,
        filas_enriquecidas=len(updates),errores=issues,actualizado=time.time()))
    print(json.dumps(dict(fase='huellas',positivas=len(positive),huellas_nuevas=computed,filas_enriquecidas=len(updates),errores=len(issues))),flush=True)
    with (root/'documentacion.lock').open('a+b') as lock:
        # El ciclo documental de OpenCode sostiene este candado hasta ~240 s por
        # vuelta. Sin espera, esta recuperación se saltaba la fase de documentación
        # casi siempre y los votos humanos seguían bloqueados por "procedencia sin
        # confirmación". Se espera como máximo 120 s; si sigue ocupado, se retoma
        # en la vuelta siguiente como antes.
        adquirido=False
        deadline=time.monotonic()+120
        while not adquirido:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                adquirido=True
            except OSError:
                if time.monotonic()>=deadline:
                    print('Documentación ocupada; se retomará en siguiente vuelta.',flush=True)
                    break
                time.sleep(5)
        if adquirido:
            try:
                print('documentacion: inicio',flush=True)
                recover_docs(root,limit=10000,seconds=180,only_human=True,models=models)
                print('documentacion: fin',flush=True)
            finally:lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
    inventory=records(root/'consolidado.csv')
    eligible,blocked=human_acceptances(inventory,root)
    remember_eligible(root,eligible)
    positive_now={s for (_,s),v in identity_votes(root).items() if v=='correcto'}
    reasons=Counter(reason for sha,values in blocked.items() if sha in positive_now for reason in values)
    publisher_python=Path(sys.executable)
    if publisher_python.name.lower()=='pythonw.exe':publisher_python=publisher_python.with_name('python.exe')
    command=[str(publisher_python),'-B',str(Path(__file__).with_name('progreso.py')),str(REPO/'docs/cotizador-dataset'),
        str(root/'consolidado.csv'),'--particiones',str(root/'particiones.json'),'--panel',str(root/'decisiones.sqlite'),
        '--experimentos',str(root/'experimentos'),'--decisiones',str(REPO/'docs/cotizador-dataset/decisiones-visuales.csv')]
    try:code=subprocess.run(command,check=False,stdout=sys.stdout,stderr=sys.stderr,timeout=120).returncode
    except subprocess.TimeoutExpired:code=75;print('Publicacion aplazada por timeout; decisiones y documentos conservados.',flush=True)
    progress=json.loads((REPO/'docs/cotizador-dataset/progreso.json').read_bytes())
    per_class=[]
    for model in TOP10:
        accepted={s for (m,s),v in identity_votes(root).items() if m==model and v=='correcto'}
        per_class.append(dict(modelo=model,aceptadas_humanas=len(accepted),
            elegibles_humanas=sum(s in eligible for s in accepted),pendientes_documentacion=sum(s not in eligible for s in accepted)))
    report=dict(pid=os.getpid(),actualizado=time.time(),aceptadas_humanas=len(positive_now),
        elegibles_humanas=len(eligible),aceptadas_bloqueadas=len(positive_now-set(eligible)),
        motivos=dict(reasons),bloqueos_por_sha=blocked,por_modelo=per_class,huellas_nuevas=computed,
        publicacion_codigo=code,verificadas_publicadas=sum(r['verificadas'] for r in progress),
        verificadas_prioritarias=sum(r['verificadas'] for r in progress if r['modelo'] in TOP10),
        segundos=time.time()-started,nota='No se crean votos ni se inventan grupos físicos. Histórico completo preservado.')
    atomic_json(root/'aprobaciones-humanas-recuperacion.json',report)
    atomic_json(out/'estado.json',report)
    print(json.dumps({k:v for k,v in report.items() if k!='bloqueos_por_sha'},ensure_ascii=True),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path);parser.add_argument('salida',type=Path);parser.add_argument('--continuo',action='store_true')
    parser.add_argument('--modelo',action='append',dest='models',help='Limita la recuperación a un vehículo asignado; se puede repetir.')
    parser.add_argument('--log',type=Path)
    parser.add_argument('--fin',help='Fin ISO-8601 para cerrar el trabajador con la misiÃ³n.')
    args=parser.parse_args();args.salida.mkdir(parents=True,exist_ok=True)
    end=datetime.fromisoformat(args.fin).timestamp() if args.fin else float('inf')
    if args.log:
        sys.stdout=args.log.open('a',encoding='utf8',buffering=1)
        sys.stderr=sys.stdout
    logging.basicConfig(level=logging.INFO)
    with (args.datos/'recuperacion-humana.lock').open('a+b') as guard:
        guard.seek(0)
        try:msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            print('Otra recuperación humana ya está en marcha; esta instancia termina.',flush=True)
            raise SystemExit(0)
        while time.time()<end:
            try:
                once(args.datos,args.salida,models=args.models)
            except SystemExit:
                raise
            except BaseException:
                logging.exception('Fallo recuperable; votos y checkpoints conservados.')
            if not args.continuo or time.time()>=end:break
            time.sleep(min(45,max(0,end-time.time())))
