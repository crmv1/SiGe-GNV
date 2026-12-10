"""Reservas cooperativas por SHA para revisión humana e IA."""
import argparse
import json
import sqlite3
import time
import psutil
import secrets
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def database(root):
    db=sqlite3.connect(root/'reservas-revision.sqlite',timeout=20)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS reservas (sha TEXT PRIMARY KEY, propietario TEXT, vence REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS eventos (sha TEXT,propietario TEXT,resultado TEXT,fecha REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS aplazadas (sha TEXT,propietario TEXT,vence REAL,PRIMARY KEY(sha,propietario))')
        db.commit()
        db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def claim(root, owner, candidates, limit=20, ttl=1200):
    if not owner or len(owner)>120 or not 1<=limit<=200:
        raise ValueError('Propietario o tamaño de reserva no válido.')
    now=time.time()
    selected=[]
    legacy=legacy_kilo(root,owner)
    with database(root) as db:
        db.execute('DELETE FROM reservas WHERE vence<=?',(now,))
        leases=dict(db.execute('SELECT sha,propietario FROM reservas'))
        deferred={sha for sha, in db.execute('SELECT sha FROM aplazadas WHERE propietario=? AND vence>?',(owner,now))}
        for row in candidates:
            sha=row.get('sha',row.get('sha256'))
            if sha and sha not in legacy and sha not in deferred and leases.get(sha,owner)==owner and sha not in selected:
                db.execute('INSERT OR REPLACE INTO reservas VALUES (?,?,?)',(sha,owner,now+ttl))
                selected.append(sha)
                if len(selected)==limit:
                    break
        # Un cambio de filtro libera las imágenes que ya no se muestran a este dueño.
        for sha, in db.execute('SELECT sha FROM reservas WHERE propietario=?',(owner,)).fetchall():
            if sha not in selected:
                db.execute('DELETE FROM reservas WHERE sha=? AND propietario=?',(sha,owner))
    return selected


def legacy_kilo(root,owner):
    """Protege la cola de un worker ya iniciado hasta que cargue la versión cooperativa."""
    pid_file=root/'vision-priority.pid'
    coordinated=root/'vision-priority-coordinado.pid'
    try:
        pid=int(pid_file.read_text().strip())
        if owner==f'kilo:priority:{pid}' or (coordinated.is_file() and coordinated.read_text().strip()==str(pid)):
            return set()
        if not psutil.pid_exists(pid) or not any('vision_priority.py' in x for x in psutil.Process(pid).cmdline()):
            return set()
        import csv
        with (root/'decisiones-individuales-kilo.csv').open(encoding='utf-8-sig') as stream:
            return {r['sha256'] for r in csv.DictReader(stream)
                    if r['modelo'] in ('Hyundai Accent','Nissan Bluebird')}
    except (OSError,ValueError,psutil.Error):
        return set()


def finish(root, owner, shas, result):
    with database(root) as db:
        for sha in shas:
            db.execute('DELETE FROM reservas WHERE sha=? AND propietario=?',(sha,owner))
            db.execute('INSERT INTO eventos VALUES (?,?,?,?)',(sha,owner,result,time.time()))


def defer(root,owner,shas):
    with database(root) as db:
        for sha in shas:
            db.execute('INSERT OR REPLACE INTO aplazadas VALUES (?,?,?)',(sha,owner,time.time()+3600))
            db.execute('DELETE FROM reservas WHERE sha=? AND propietario=?',(sha,owner))


def available(root, owner, shas):
    with database(root) as db:
        reserved={sha for sha, in db.execute(
            'SELECT sha FROM reservas WHERE vence>? AND propietario<>?',(time.time(),owner))}
    return [sha for sha in shas if sha not in reserved]


def save_identity(root, owner, reviews):
    from decisiones_ia import identity_votes
    humans={sha for _,sha in identity_votes(root)}
    saved=0
    decisions_saved={}
    with database(root) as db:
        db.execute('CREATE TABLE IF NOT EXISTS identidad_ia (sha TEXT PRIMARY KEY,propietario TEXT,modelo TEXT,decision TEXT,evidencia TEXT,sha_integridad TEXT,fecha REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS identidad_ia_revisiones (sha TEXT,propietario TEXT,modelo TEXT,decision TEXT,evidencia TEXT,sha_integridad TEXT,fecha REAL,PRIMARY KEY(sha,propietario))')
        for row in reviews:
            sha=row['sha256']
            if sha in humans:
                continue
            lease=db.execute('SELECT propietario,vence FROM reservas WHERE sha=?',(sha,)).fetchone()
            if not lease or lease[0]!=owner or lease[1]<=time.time():
                raise ValueError('La fotografía no tiene una reserva activa de este revisor.')
            if (row.get('decision') not in ('correcto','incorrecto','dudoso')
                    or row.get('sha_integridad')!=sha or not row.get('evidencia','').strip()):
                raise ValueError('Falta decisión visual, integridad o evidencia individual.')
            exists=db.execute('SELECT 1 FROM identidad_ia WHERE sha=?',(sha,)).fetchone()
            table='identidad_ia_revisiones' if exists else 'identidad_ia'
            added=db.execute(f'INSERT OR IGNORE INTO {table} VALUES (?,?,?,?,?,?,?)',
                (sha,owner,row['modelo'],row['decision'],row['evidencia'],row['sha_integridad'],time.time())).rowcount
            saved+=added
            if added:decisions_saved[row['decision']]=decisions_saved.get(row['decision'],0)+1
            db.execute('DELETE FROM reservas WHERE sha=? AND propietario=?',(sha,owner))
            db.execute('INSERT INTO eventos VALUES (?,?,?,?)',(sha,owner,row['decision'],time.time()))
    if saved:
        marker=root/'identidad-ia-actualizada.json'
        temporary=root/('.identidad-ia-'+secrets.token_hex(6)+'.tmp')
        temporary.write_text(json.dumps(dict(actualizado=time.time())),encoding='utf8')
        temporary.replace(marker)
        if owner.startswith('codex:'):
            from datetime import datetime
            with (root/'validacion-codex.log').open('a',encoding='utf8') as log:
                log.write(json.dumps(dict(fecha=datetime.now().astimezone().isoformat(),agente='codex:nocturna:20261203',
                    evento='lote_visual_nocturna',propietario=owner,guardadas=saved,procesadas=saved,
                    aprobadas=decisions_saved.get('correcto',0),rechazadas=decisions_saved.get('incorrecto',0),
                    dudosas=decisions_saved.get('dudoso',0),metodo='revision_individual_historial_sin_sobrescribir'),ensure_ascii=False)+'\n')
    return saved


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('--propietario',required=True)
    parser.add_argument('--cola',type=Path,required=True)
    parser.add_argument('--limite',type=int,default=20)
    args=parser.parse_args()
    rows=json.loads(args.cola.read_bytes())
    selected=set(claim(args.datos,args.propietario,rows,args.limite))
    print(json.dumps([row for row in rows if row.get('sha',row.get('sha256')) in selected],ensure_ascii=False))
