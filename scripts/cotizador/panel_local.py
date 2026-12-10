"""Panel de revisión, accesible únicamente desde el equipo local."""
import argparse
import csv
import html
import io
import json
import logging
import secrets
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread, Event
from urllib.parse import parse_qs, urlencode, urlsplit

import numpy as np
from PIL import Image, ImageOps

from dataset import LABELS, LICENSES
from calibracion import evaluate
from decisiones_ia import exclusions
from grupos_pares import OPTIONS, read as pair_votes, save as save_pair, resolve as resolve_pairs
from hitos import next_milestone, PILOT
from openverse_flickr import license_matches

PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
CATEGORIES = {'alta':'Alta prioridad', 'manual':'Revisión manual', 'etiqueta':'Posible etiqueta incorrecta',
              'alternativa':'Ambos sugieren el mismo modelo alternativo',
              'duplicado':'Posible duplicado o mismo vehículo', 'licencia':'Licencia pendiente'}
FILTERS = ('buscar','prediccion','grupo','pagina','generacion_filtro','fuente','licencia','categoria','tamano')
PREDICTIONS = {'todos':'Cualquier predicción','coincide':'Ambos coinciden con la clase',
               'discrepa':'Algún motor sugiere otra clase','pendiente':'Falta al menos un motor'}


def pair_suggestion(pair):
    gap=pair['distancia_phash']
    if gap is not None and gap<=8:
        return 'duplicada'
    if pair['autor_coincide'] and min(pair['clip'],pair['siglip'])>=.90:
        return 'mismo'
    return None


def rows(root):
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as f:
        return {(r['modelo'],r['sha256']):r for r in csv.DictReader(f) if r.get('sha256')}


def approval_issue(root, row):
    license_id=row['licencia'].strip()
    source=row['fuente'].strip()
    if not source or not row['autor'].strip() or license_id not in LICENSES:
        return 'Faltan autor, procedencia o licencia admitida.'
    if license_id!='PERMISO-ESCRITO':
        page=urlsplit(source)
        if page.scheme not in ('http','https') or not page.hostname or not license_matches(license_id,row['licencia_url']):
            return 'Comprueba el enlace de origen y la URL canónica de la licencia.'
    try:
        path=Path(row['archivo']).resolve()
        if not path.is_relative_to(root):
            return 'El archivo está fuera del dataset.'
        with Image.open(path) as photo:
            if min(photo.size)<224 or photo.width*photo.height>45_000_000:
                return 'La foto requiere al menos 224 píxeles por lado y admite hasta 45 megapíxeles.'
            photo.verify()
    except (OSError,ValueError,Image.DecompressionBombError):
        return 'El archivo de imagen es ilegible.'
    return None

def historical_decisions(root):
    static=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/decisiones-visuales.csv'
    with static.open(encoding='utf-8-sig',newline='') as source:
        done={(row['modelo'],row['fuente'].rstrip('/')) for row in csv.DictReader(source)
              if row['decision']=='descartada'}
    path=root/'particiones.json'
    if path.is_file():
        splits=json.loads(path.read_text(encoding='utf8'))
        done.update((row['modelo'],row['fuente'].rstrip('/')) for part in ('train','val','test')
                    for row in splits[part] if row.get('revisada')=='si')
    return done


def decisions(root):
    db=sqlite3.connect(root/'decisiones.sqlite')
    db.execute('CREATE TABLE IF NOT EXISTS decisiones (modelo TEXT, sha TEXT, decision TEXT, generacion TEXT, angulo TEXT, grupo TEXT, evidencia TEXT, PRIMARY KEY(modelo,sha))')
    return db


def similar(root, model, sha):
    path=root/'clip.sqlite'
    if not path.is_file(): return []
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='vectores'").fetchone(): return []
        candidates=[(key.split(':')[1],np.frombuffer(blob,dtype='<f4')) for key,blob in db.execute('SELECT key,vector FROM vectores WHERE key LIKE ?',('%:'+model,))]
    source=next((vec for digest,vec in candidates if digest==sha),None)
    if source is None: return []
    return [(digest,score) for score,digest in sorted(((float(source@vec),digest) for digest,vec in candidates if digest!=sha),reverse=True)[:5] if score>=.80]


def predictions(root, model, engine):
    path=root/f'{engine}.sqlite'
    if not path.is_file(): return {}
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='triage'").fetchone(): return {}
        return {key.split(':',2)[1]:guess for key,guess in db.execute(
            'SELECT key,sugerencia FROM triage WHERE modelo=? ORDER BY rowid',(model,))}


def serve(root, port, progress_override=None):
    token=secrets.token_urlsafe(24)
    esc=lambda v:html.escape(str(v),quote=True)
    progress=progress_override or Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/progreso.json'
    evidence_dir=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset'
    snapshot=None
    snapshot_id=None
    snapshot_lock=Lock()
    publication_lock=Lock()
    publication_pending=Event()
    def publish_identity():
        publication_pending.set()
        if not publication_lock.acquire(blocking=False):
            return
        def worker():
            try:
                while publication_pending.is_set():
                    publication_pending.clear()
                    time.sleep(.5)
                    here=Path(__file__).resolve().parent
                    with (root/'revision-masiva-publicacion.log').open('a',encoding='utf8') as log:
                        python=Path(sys.executable).with_name('python.exe')
                        for name,values in (
                            ('progreso',[progress.parent,root/'consolidado.csv','--particiones',root/'particiones.json',
                                '--panel',root/'decisiones.sqlite','--experimentos',root/'experimentos',
                                '--decisiones',evidence_dir/'decisiones-visuales.csv'])):
                            if name=='progreso' and (root/'fichas.json').is_file():
                                values.extend(['--fichas',root/'fichas.json'])
                            result=subprocess.run([str(python),'-B',str(here/(name+'.py')),*map(str,values)],
                                timeout=90,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
                            if result.returncode:
                                break
            except (OSError,subprocess.TimeoutExpired):
                logging.exception('Publicación de revisión masiva aplazada al ciclo.')
            finally:
                publication_lock.release()
                if publication_pending.is_set():
                    publish_identity()
        Thread(target=worker,daemon=True).start()

    def candidates():
        nonlocal snapshot, snapshot_id
        with snapshot_lock:
            stat=(root/'consolidado.csv').stat()
            identity=(stat.st_mtime_ns,stat.st_size)
            if snapshot_id!=identity:
                snapshot=rows(root)
                snapshot_id=identity
            return snapshot

    class Handler(BaseHTTPRequestHandler):
        timeout=10
        def log_message(self, format, *args):
            logging.getLogger(__name__).info(format, *args)

        def send(self, data, kind='text/html; charset=utf-8', code=200):
            if urlsplit(self.path).path=='/identidad-masiva' and kind.startswith('text/'):
                data=json.dumps(dict(error=data),ensure_ascii=False)
                kind='application/json; charset=utf-8'
            self.send_response(code); self.send_header('Content-Type',kind); self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff'); self.end_headers(); self.wfile.write(data.encode() if isinstance(data,str) else data)

        def do_GET(self):
            if self.headers.get('Host')!=f'127.0.0.1:{port}': return self.send('Host inválido',code=403)
            q=parse_qs(urlsplit(self.path).query)
            model=q.get('modelo',[''])[0]; sha=q.get('sha',[''])[0]
            if urlsplit(self.path).path=='/estado':
                state=root/'estado-ciclo.json'
                return self.send(state.read_text(encoding='utf8') if state.exists() else '{}','application/json')
            if urlsplit(self.path).path=='/automatizacion':
                jobs=root/'cola-operativa.json'
                return self.send(jobs.read_text(encoding='utf8') if jobs.exists() else '{}','application/json')
            if urlsplit(self.path).path=='/api/revision-sesion':
                return self.send(json.dumps(dict(token=token)),'application/json')
            entries=candidates()
            if urlsplit(self.path).path=='/revision-masiva':
                from revision_masiva import page
                return self.send(page(token))
            if urlsplit(self.path).path=='/api/revision-masiva':
                from revision_masiva import data
                requested=q.get('tamano',['50'])[0]
                size=int(requested) if requested in ('50','100','200') else 50
                return self.send(json.dumps(data(root,entries,model,size,q.get('pendientes',['si'])[0]!='si',progress,
                    q.get('propietario',[None])[0],q.get('reservar',[''])[0]=='si',
                    set(q['visibles'][0].split(',')) if 'visibles' in q else None,
                    q.get('prioritarios',['si'])[0]!='no',q.get('completos',['no'])[0]=='si'),ensure_ascii=False),
                                 'application/json; charset=utf-8')
            if urlsplit(self.path).path in ('/foto','/miniatura'):
                r=entries.get((model,sha)); path=Path(r['archivo']).resolve() if r else None
                if not path or not path.is_relative_to(root): return self.send('No encontrada',code=404)
                try:
                    with Image.open(path) as im:
                        bounds=(230,165) if urlsplit(self.path).path=='/miniatura' else (850,650)
                        photo=ImageOps.contain(ImageOps.exif_transpose(im).convert('RGB'),bounds); out=io.BytesIO(); photo.save(out,'JPEG',quality=85)
                    return self.send(out.getvalue(),'image/jpeg')
                except (OSError,ValueError): return self.send('Ilegible',code=404)
            index=root/'cola-revision.json'
            queue=json.loads(index.read_text(encoding='utf8')) if index.is_file() else {}
            ranked=[r for r in queue.get('resumen',[]) if r['prioritarias']]
            model=model or (ranked[0]['modelo'] if ranked else 'Toyota Probox')
            with closing(decisions(root)) as db:
                votes={(m,s):(decision,group) for m,s,decision,group in db.execute('SELECT modelo,sha,decision,grupo FROM decisiones')}
                done=set(votes)
                rejected_ai=exclusions()
                calibration_view=q.get('categoria',[''])[0]=='calibracion'
                if not calibration_view:
                    done.update(rejected_ai)
                _,pair_duplicates,_=resolve_pairs(pair_votes(db))
                done.update((m,s) for m,s in entries if s in pair_duplicates)
                if urlsplit(self.path).path=='/historial':
                    records=db.execute('SELECT modelo,sha,decision,generacion,angulo,grupo,evidencia FROM decisiones WHERE modelo=? ORDER BY rowid DESC LIMIT 100',(model,))
                    return self.send('<meta charset="utf-8"><h1>Historial de decisiones</h1><a href="/">Volver</a><ul>'+
                        ''.join('<li>'+' · '.join(esc(v) for v in record if v)+'</li>' for record in records)+'</ul>')
            if urlsplit(self.path).path=='/calibracion':
                sample_path = root/'muestras-calibracion.json'
                if sample_path.is_file() and q.get('muestra') == ['kilo']:
                    samples = json.loads(sample_path.read_bytes())['samples']
                    with closing(decisions(root)) as db:
                        db.execute('CREATE TABLE IF NOT EXISTS identidad_calibracion (modelo TEXT, sha TEXT, decision TEXT NOT NULL, PRIMARY KEY(modelo,sha))')
                        identity_votes = {(m,s) for m,s in db.execute('SELECT modelo,sha FROM identidad_calibracion')}
                    pending = [(label,digest) for label, digests in samples.items()
                               for digest in digests if (label,digest) in entries and
                               (label,digest) not in identity_votes]
                    body = ('<meta charset="utf-8"><h1>Calibración · Muestra Kilo reservada</h1>'
                            '<p><a href="/revision-masiva">Revisión masiva para ampliar el dataset</a></p>'
                            '<p><a href="/calibracion">Volver a calibración</a></p>'
                            '<p>Estas decisiones registran identidad visual. Licencia, duplicados y grupo físico '
                            'se comprueban por separado.</p>'
                            f'<p>{len(pending)} pendientes disponibles.</p>'
                            '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(245px,1fr));gap:1rem">')
                    for label, digest in pending[:24]:
                        args = esc(urlencode(dict(modelo=label,sha=digest)))
                        body += (f'<article><h2>{esc(label)}</h2><a href="/foto?{args}" target="_blank">'
                                 f'<img src="/miniatura?{args}" alt="{esc(label)}"></a>'
                                 '<form action="/identidad-calibracion" method="post">'
                                 f'<input type="hidden" name="token" value="{esc(token)}">'
                                 f'<input type="hidden" name="modelo" value="{esc(label)}">'
                                 f'<input type="hidden" name="sha" value="{esc(digest)}">'
                                 '<button name="decision" value="correcto">Modelo correcto</button> '
                                 '<button name="decision" value="incorrecto">Incorrecto</button> '
                                 '<button name="decision" value="dudoso">Dudoso</button></form></article>')
                    return self.send(body+'</div>')
                batches=queue.get('muestra_calibracion',{})
                summaries={row['modelo']:row for row in queue.get('resumen',[])}
                first={'Hyundai Accent':0,'Suzuki Swift':1}
                ordered=sorted(batches.items(),key=lambda item:(
                    not summaries.get(item[0],{}).get('muestra_fijada'),
                    first.get(item[0],2),-len(item[1]),item[0]))
                body='<meta charset="utf-8"><h1>Muestra de calibración humana</h1><p><a href="/">Volver a revisión</a></p><ul>'
                if sample_path.is_file():
                    body += '<li><a href="/calibracion?muestra=kilo">Revisión rápida de identidad · Muestra Kilo</a></li>'
                for label,digests in ordered:
                    count=sum((label,sha) in entries and (label,sha) not in votes for sha in digests)
                    audit=summaries.get(label,{})
                    if count or audit.get('muestra_fijada') or audit.get('categorias'):
                        url=urlencode(dict(modelo=label,categoria='calibracion',tamano=100))
                        body+=f'<li><a href="/?{esc(url)}#contacto">{esc(label)} · {count} pendientes</a>'
                        fixed=queue.get('muestra_fijada',{}).get(label,[])
                        if fixed:
                            score=evaluate(fixed,{sha:votes[label,sha] for sha in fixed if (label,sha) in votes})
                            body+=f' · {score["revisadas"]}/{score["total"]} · {esc(score["estado"])}'
                            sources=audit.get('muestra_fuentes',{})
                            if sources:
                                body+=' · Fuentes: '+esc(', '.join(f'{host} ({count})' for host,count in sorted(sources.items())))
                            if score['inferior'] is not None:
                                body+=f' · Límite inferior unilateral al 95 %: {score["inferior"]:.1%}'
                        links=[]
                        for category,number in audit.get('categorias',{}).items():
                            if number:
                                args=urlencode(dict(modelo=label,categoria=category,tamano=100))
                                links.append(f'<a href="/?{esc(args)}#contacto">{esc(CATEGORIES[category])} ({number})</a>')
                        if links:
                            body+='<br>'+' · '.join(links)
                        body+='</li>'
                return self.send(body+'</ul>')
            if urlsplit(self.path).path=='/pares':
                path=root/'pares-revision.json'
                pairs=json.loads(path.read_bytes()).get('modelos',{}) if path.is_file() else {}
                body='<meta charset="utf-8"><h1>Pares para cotejo físico</h1><p><a href="/">Volver a revisión</a></p><p>Compara las dos fotos y sus fuentes antes de registrar el grupo físico.</p><nav>'
                body+=' · '.join(f'<a href="/pares?{urlencode(dict(modelo=label))}">{esc(label)} ({len(items)})</a>'
                                 for label,items in sorted(pairs.items()) if items)
                body+='</nav>'
                with closing(decisions(root)) as db:
                    recorded={(m,a,b):value for m,a,b,value in pair_votes(db)}
                items=pairs.get(model,[])
                remaining=[pair for pair in items if (model,*sorted((pair['a'],pair['b']))) not in recorded
                           and all((model,pair[k]) in entries for k in ('a','b'))]
                reviewed=sum(1 for m,_,_ in recorded if m==model)
                body+=f'<p>{esc(model)} · {reviewed} decisiones guardadas · {len(remaining)} pares pendientes en la cola actual.</p>'
                for suggestion in ('duplicada','mismo'):
                    sample=[recorded[model,*sorted((p['a'],p['b']))] for p in items
                            if (model,*sorted((p['a'],p['b']))) in recorded
                            and pair_suggestion(p)==suggestion]
                    assessed=[vote for vote in sample if vote!='duda']
                    if sample:
                        body+=f'<p>{esc(OPTIONS[suggestion])} · {assessed.count(suggestion)}/{len(assessed)} coincidencias en pares evaluables · {sample.count("duda")} dudas.</p>'
                body+='<p>Atajos 1 mismo vehículo, 2 diferentes, 3 duplicada, 4 duda. La opción duplicada conserva la primera foto.</p>'
                for pair in remaining[:1]:
                    pair=dict(pair)
                    pair['a'],pair['b']=sorted((pair['a'],pair['b']))
                    body+=f'<p>CLIP {pair["clip"]:.3f} · SigLIP {pair["siglip"]:.3f} · Distancia de huellas {esc(pair["distancia_phash"])}'
                    if pair['autor_coincide']:
                        body+=' · Mismo autor'
                    body+='</p>'
                    suggestion=pair_suggestion(pair)
                    if suggestion=='duplicada':
                        body+='<p>Sugerencia: comprobar si es la misma toma.</p>'
                    elif suggestion=='mismo':
                        body+='<p>Sugerencia: buscar rasgos del mismo vehículo en dos tomas.</p>'
                    if entries[model,pair['a']]['fuente']==entries[model,pair['b']]['fuente']:
                        body+='<p>Las dos fichas apuntan a la misma fuente.</p>'
                    for side in ('a','b'):
                        args=esc(urlencode(dict(modelo=model,sha=pair[side])))
                        source=entries[model,pair[side]]['fuente']
                        body+=f'<figure style="display:inline-block"><a href="/foto?{args}" target="_blank"><img width="260" src="/miniatura?{args}" alt="Foto {side.upper()}"></a>'
                        if urlsplit(source).scheme in ('http','https'):
                            body+=f'<figcaption><a href="{esc(source)}" target="_blank" rel="noopener noreferrer">VER FUENTE ORIGINAL {side.upper()}</a></figcaption>'
                        body+='</figure>'
                    body+='<form method="post" action="/decision-par">'
                    for key,value in dict(token=token,modelo=model,a=pair['a'],b=pair['b']).items():
                        body+=f'<input type="hidden" name="{key}" value="{esc(value)}">'
                    for value,label in OPTIONS.items():
                        body+=f'<button name="decision" value="{value}">{label}</button> '
                    body+='</form><script>document.addEventListener("keydown",e=>{if(e.repeat||e.ctrlKey||e.altKey||e.metaKey)return;const b=document.querySelectorAll("button[name=decision]")[Number(e.key)-1];if(b)b.click();});</script>'
                return self.send(body if remaining else body+'<p>Ya revisaste los pares disponibles para esta clase.</p>')
            if urlsplit(self.path).path=='/progreso':
                try:
                    report=json.loads(progress.read_text(encoding='utf8'))
                except (OSError,ValueError):
                    return self.send('El corte auditado está temporalmente indisponible. <a href="/progreso">Reintentar</a>',code=503)
                headers=('Modelo','Verificadas / 1.000','Humanas en panel','Automáticas','Pendientes','Descartadas','Descargadas',
                         'Avance','Grupos registrados','Grupos confirmados en panel','Entrenamiento','Restantes')
                body='<meta charset="utf-8"><title>Progreso del dataset</title><h1>Progreso de los 30 modelos</h1>'
                performance=root/'rendimiento.json'
                if performance.is_file():
                    observed=json.loads(performance.read_text(encoding='utf8'))
                    rates=observed['por_hora']
                    days=observed.get('plazo_dias',10)
                    daily=observed.get('meta_verificadas_diarias',(observed['totales']['restantes']+days-1)//days)
                    body+=f'<p>Ventana medida: {esc(observed["horas_observadas"])} h. Meta de {days} días: {daily} verificaciones al día.</p>'
                    if 'meta_descargas_diarias' in observed:
                        body+=f'<p>Mínimo teórico de nuevas candidatas por día, sumando los déficits por clase: {observed["meta_descargas_diarias"]}.</p>'
                    body+='<ul>'+''.join(f'<li>{label}: {esc(value if value is not None else "pendiente de un segundo corte")}</li>' for label,value in (
                        ('Descargadas únicas/h',rates['descargadas']),('Procesadas/h',rates['procesadas']),
                        ('Verificadas/h',rates['verificadas']),('Verificadas/día (ritmo observado)',observed['verificadas_por_dia']),
                        ('Cambio verificado del día observado',observed.get('verificadas_hoy_desde_primer_corte')),
                        ('Cumplimiento de la meta diaria (%)',observed.get('cumplimiento_dia')),
                        ('Días estimados',observed['dias_estimados'] if observed['dias_estimados'] is not None else
                         'sin ritmo positivo de verificación' if rates['verificadas'] is not None else None)))+'</ul>'
                    body+='<p>Verificadas automáticamente: 0. La aprobación automática necesita una muestra humana validada y evidencia de licencia e identidad física.</p>'
                    if 'minimo_por_clase' in observed:
                        body+=f'<p>Clases con al menos 100 verificadas y 12 grupos registrados: {esc(", ".join(observed["minimo_por_clase"]) or "ninguna")}.</p>'
                    next_classes=[]
                    for item in report:
                        point=item.get('siguiente_hito',next_milestone(PILOT.get(item['modelo'],0)))
                        if point:
                            next_classes.append((max(0,point-item['verificadas']),
                                max(0,12-item['grupos_registrados']),-item['pendientes'],item['modelo'],point))
                    body+='<details open><summary>Cercanía al siguiente hito por clase</summary><ul>'
                    for missing,groups,_,label,point in sorted(next_classes):
                        args=esc(urlencode(dict(modelo=label,categoria='alta',tamano=100)))
                        body+=f'<li><a href="/?{args}#contacto">{esc(label)}</a> · hito {point} · faltan {missing} verificadas y {groups} grupos.</li>'
                    if observed['dias_estimados'] is None or observed['dias_estimados']>days:
                        body+=f'<li>Riesgo de plazo: el ritmo medido no proyecta completar 30.000 en {days} días. La defensa puede mostrar las clases validadas y la selección manual para los demás vehículos.</li>'
                    body+='</ul></details>'
                    if observed.get('diario'):
                        body+='<details><summary>Cortes diarios</summary><table><thead><tr><th>Fecha</th><th>Descargadas</th><th>Verificadas</th><th>Pendientes</th><th>Descartadas</th><th>Cambio desde corte anterior</th></tr></thead><tbody>'
                        for day in reversed(observed['diario']):
                            body+='<tr>'+''.join(f'<td>{esc(day[key] if day[key] is not None else "—")}</td>'
                                for key in ('fecha','descargadas','verificadas','pendientes','descartadas','cambio_verificadas'))+'</tr>'
                        body+='</tbody></table></details>'
                    if observed.get('fuentes'):
                        import time
                        body+='<h2>Fuentes masivas</h2><ul>'+''.join(
                            f'<li>{esc(source["nombre"])} · {esc(time.strftime("%d/%m %H:%M",time.localtime(source["reintento"])) if source["reintento"] else "índice disponible" if source["indice_instalado"] else "índice pendiente")}</li>'
                            for source in observed['fuentes'])+'</ul>'
                    if observed.get('bloqueos'):
                        body+='<h2>Bloqueos que requieren intervención</h2><ul>'+''.join(
                            f'<li>{esc(blocker)}</li>' for blocker in observed['bloqueos'])+'</ul>'
                body+='<p><a href="/">Volver a revisión</a></p><table><caption>Último corte auditado</caption>'
                body+='<thead><tr>'+''.join(f'<th scope="col">{label}</th>' for label in headers)+'</tr></thead><tbody>'
                for item in report:
                    label=item['modelo']
                    verified=item['verificadas']
                    url=esc(urlencode(dict(modelo=label)))
                    cells=(f'{verified} / 1.000',item.get('verificadas_en_panel','—'),item.get('verificadas_automaticas','—'),
                           item['pendientes'],item['descartadas'],item['descargadas'],
                           f'{item["cumplimiento_pct"]:.2f} %',item['grupos_registrados'],
                           item.get('grupos_confirmados_en_panel','—'),item['entrenamiento'],
                           max(0,1000-verified))
                    body+=f'<tr><th scope="row"><a href="/?{url}">{esc(label)}</a></th>'
                    body+=''.join(f'<td>{esc(value)}</td>' for value in cells)+'</tr>'
                return self.send(body+'</tbody></table>')
            if urlsplit(self.path).path=='/recuperar':
                verified={r['modelo']:r['verificadas'] for r in json.loads(progress.read_text(encoding='utf8'))}
                recovery=queue.get('recuperacion',{})
                body='<meta charset="utf-8"><h1>Recuperar posibles etiquetas</h1><p><a href="/">Volver al panel</a></p>'
                for target, items in sorted(recovery.items(),key=lambda entry:(verified.get(entry[0],0),-len(entry[1]),entry[0])):
                    pending_items=[(item,entries[(item['origen'],item['sha'])]) for item in items
                                   if (item['origen'],item['sha']) in entries and (item['origen'],item['sha']) not in done]
                    if not pending_items:
                        continue
                    body+=f'<details><summary>{esc(target)} · {len(pending_items)} para revisar · {verified.get(target,0)} verificadas</summary><ul>'
                    for item,row in pending_items:
                        url=urlencode(dict(modelo=item['origen'],sha=item['sha'],categoria='alternativa'))
                        body+=f'<li><a href="/?{esc(url)}">{esc(row["titulo"] or item["sha"])}</a> · Etiqueta original {esc(item["origen"])}</li>'
                    body+='</ul></details>'
                return self.send(body)
            state=root/'estado-ciclo.json'; status=json.loads(state.read_text(encoding='utf8')) if state.exists() else {}
            filters={key:q.get(key,[''])[0] for key in FILTERS}
            def link(digest,prefix=''):
                params=dict(modelo=model,sha=digest)
                if not prefix: params.update(filters,pagina=page)
                return prefix+'?'+urlencode(params)
            historical=historical_decisions(root)
            pending=[r for (m,s),r in entries.items() if m==model and (m,s) not in done
                     and r.get('revisada') not in ('si','descartada') and (m,r['fuente'].rstrip('/')) not in historical]
            search=q.get('buscar',[''])[0].strip()
            prediction=q.get('prediccion',['todos'])[0]
            clip=predictions(root,model,'clip')
            siglip=predictions(root,model,'siglip')
            def matches_prediction(item):
                digest=item['sha256']
                guesses=(clip.get(digest),siglip.get(digest))
                if prediction=='coincide': return guesses==(model,model)
                if prediction=='discrepa': return any(guess and guess!=model for guess in guesses)
                if prediction=='pendiente': return None in guesses
                return True
            anchor=q.get('grupo',[''])[0]
            neighbors={digest for digest,_ in similar(root,model,anchor)} | {anchor} if anchor else None
            signals=queue.get('senales',{}).get(model,{})
            calibration=set(queue.get('muestra_calibracion',{}).get(model,[]))
            def signal(item):
                category,notes,*_=signals.get(item['sha256'],('manual',''))
                if neighbors and item['sha256'] != anchor and category not in ('licencia','etiqueta','alternativa'):
                    return 'duplicado',notes
                return category,notes
            plan={}
            visual_notes={}
            if filters['categoria']=='hito100':
                plan_path=progress.parent/'revision-hito-100.csv'
                if plan_path.is_file():
                    with plan_path.open(encoding='utf-8-sig',newline='') as stream:
                        plan={item['sha256']:int(item['orden']) for item in csv.DictReader(stream) if item['modelo']==model}
                visual_path=progress.parent/'inspeccion-ia-400.csv'
                if visual_path.is_file():
                    with visual_path.open(encoding='utf-8-sig',newline='') as stream:
                        visual_notes={item['sha256']:item for item in csv.DictReader(stream) if item['modelo']==model}
            matches=[item for item in pending if (neighbors is None or item['sha256'] in neighbors)
                and matches_prediction(item)
                and (not filters['categoria'] or signal(item)[0]==filters['categoria']
                     or (filters['categoria']=='calibracion' and item['sha256'] in calibration)
                     or (filters['categoria']=='hito100' and item['sha256'] in plan))
                and all(filters[key].casefold() in (item.get(field) or '').casefold()
                        for key,field in (('generacion_filtro','generacion'),('fuente','fuente'),('licencia','licencia')))
                and search.casefold() in ' '.join(
                item.get(field,'') or '' for field in ('titulo','autor','licencia','fuente')).casefold()]
            if plan:
                matches.sort(key=lambda item:plan[item['sha256']])
            elif filters['categoria']!='calibracion':
                def priority(item):
                    category,notes,*margin=signals.get(item['sha256'],('manual',''))
                    return (category!='alta', 'licencia' in notes or 'procedencia' in notes,
                            *(float('inf') if value is None else -value for value in (margin[0] if margin else [None,None])))
                matches.sort(key=priority)
            page_size=MAX_PAGE_SIZE if filters['tamano']=='100' else PAGE_SIZE
            pages=max(1,(len(matches)+page_size-1)//page_size)
            requested=q.get('pagina',['1'])[0]
            page=min(pages,max(1,int(requested))) if requested.isascii() and requested.isdigit() and len(requested)<=8 else 1
            r=next((item for item in pending if item['sha256']==sha),None)
            if r is None and matches:
                r=matches[(page-1)*page_size]
            counts={m:sum(label==m for label,_ in entries) for m in LABELS}
            body=f'<h1>Dataset GNV</h1><p>Etapa: <span id="etapa">{esc(status.get("etapa","sin señal"))}</span> · {len(entries)} candidatos · {len(done)} decisiones</p>'
            body+="<script>setInterval(async()=>{try{const r=await fetch('/estado');const s=await r.json();document.querySelector('#etapa').textContent=s.etapa||'sin señal'}catch{}},5000)</script>"
            body+=f'<p><a href="/progreso">Progreso de los 30 modelos</a> · <a href="/calibracion">Muestra de calibración</a> · <a href="/pares?{esc(urlencode(dict(modelo=model)))}">Pares similares</a> · <a href="/recuperar">Recuperar por modelo sugerido</a> · <a href="/historial?{esc(urlencode(dict(modelo=model)))}">Historial de la clase</a></p><form><select name="modelo">'+''.join(f'<option {"selected" if m==model else ""}>{esc(m)}</option>' for m in sorted(LABELS,key=counts.get))+'</select>'
            body+=f' <label>Buscar por título, autor, licencia o fuente <input name="buscar" value="{esc(search)}"></label>'
            body+=' <label>Predicción preliminar <select name="prediccion">'+''.join(
                f'<option value="{key}" {"selected" if key==prediction else ""}>{label}</option>'
                for key,label in PREDICTIONS.items())+'</select></label>'
            body+=''.join(f' <label>{label}<input name="{key}" value="{esc(filters[key])}"></label>'
                          for key,label in (('generacion_filtro','Generación'),('fuente','Fuente'),('licencia','Licencia')))
            body+=' <label>Prioridad<select name="categoria"><option value="">Todas</option>'+''.join(
                f'<option value="{key}" {"selected" if key==filters["categoria"] else ""}>{label}</option>'
                for key,label in (*CATEGORIES.items(),('calibracion','Muestra de calibración'),('hito100','Selección de 100 para entrenamiento')) )+'</select></label>'
            body+=f' <label>Fotos por hoja<select name="tamano"><option>50</option><option {"selected" if page_size==100 else ""}>100</option></select></label> <button>Filtrar</button></form>'
            body+=f'<p>{esc(model)} · {len(pending)} pendientes / {counts.get(model,0)} candidatos</p>'
            body+='<nav aria-label="Colas prioritarias">'+''.join(
                f'<a href="?{esc(urlencode(dict(modelo=item["modelo"],categoria="alta")))}">{esc(item["modelo"])} · {item["prioritarias"]} al último corte</a><br>'
                for item in ranked)+'</nav>'
            alternative_count=next((item.get('etiqueta_alternativa',0) for item in queue.get('resumen',[]) if item['modelo']==model),0)
            if alternative_count:
                alternative_link=urlencode(dict(modelo=model,categoria='alternativa',tamano=page_size))
                body+=f'<p><a href="?{esc(alternative_link)}">{alternative_count} sugerencias coincidentes de otro modelo al último corte</a></p>'
            if r:
                sha=r['sha256']; source=r['fuente']; valid=urlsplit(source).scheme in ('https','http')
                body+=f'<h2>{esc(r["titulo"])}</h2><img width="560" src="{esc(link(sha,"/foto"))}"><p>{esc(r["autor"])} · {esc(r["licencia"])} · {"metadatos coinciden" if license_matches(r["licencia"],r["licencia_url"]) else "revisar metadatos"}</p>'
                if valid: body+=f'<p><a target="_blank" rel="noopener noreferrer" href="{esc(source)}">Ver licencia y fuente original</a></p>'
                body+=f'<p>CLIP: {esc(clip.get(sha,"pendiente"))} · SigLIP: {esc(siglip.get(sha,"pendiente"))}</p>'
                multimodal=root/'multimodal.sqlite'
                if multimodal.is_file():
                    with closing(sqlite3.connect(multimodal.as_uri()+'?mode=ro',uri=True)) as db:
                        if db.execute("SELECT 1 FROM sqlite_master WHERE name='observaciones'").fetchone():
                            note=db.execute('SELECT nota FROM observaciones WHERE sha=? ORDER BY rowid DESC LIMIT 1',(sha,)).fetchone()
                            if note:
                                body+=f'<p>Observación multimodal para cotejar: {esc(note[0])}</p>'
                category, notes=signal(r)
                if notes:
                    body+=f'<p>{esc(CATEGORIES[category])} · {esc(notes)}</p>'
                group_link=urlencode(dict(filters,modelo=model,grupo=sha,pagina=1,categoria=''))
                body+=f'<p><a href="?{esc(group_link)}#contacto">Revisar vecinas visuales en la hoja</a></p>'
                body+='<p>Posibles vistas similares (no prueban identidad): '+''.join(f'<a href="{esc(link(s))}">{value:.2f}</a> ' for s,value in similar(root,model,sha))+'</p>'
                body+=f'<form id="revision-individual" method="post"><input type="hidden" name="token" value="{token}"><input type="hidden" name="modelo" value="{esc(model)}"><input type="hidden" name="sha" value="{esc(sha)}">'
                body+=''.join(f'<input type="hidden" name="{key}" value="{esc(value)}">'
                              for key,value in dict(filters,pagina=page).items())
                proposed=dict(r)
                note=visual_notes.get(sha,{})
                if note.get('angulo_ia') and proposed.get('angulo') in (None,'','desconocido'):
                    proposed['angulo']=note['angulo_ia']
                if note.get('evidencia'):
                    body+=f'<p>Observación de IA: {esc(note["evidencia"])}</p>'
                with closing(decisions(root)) as db:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='borradores_revision'").fetchone():
                        draft=db.execute('SELECT datos FROM borradores_revision WHERE modelo=? AND sha=?',(model,sha)).fetchone()
                        if draft:
                            proposed.update(json.loads(draft[0]))
                if (proposed.get('grupo') or '').startswith(('commons-','mendeley-')):
                    proposed['grupo']=''
                body+=''.join(f'<label>{key}<input name="{key}" maxlength="250" value="{esc(proposed.get(key) or "")}"></label> ' for key in ('generacion','angulo','grupo','evidencia'))
                body+='<label>Modelo confirmado <select name="modelo_confirmado">'+''.join(
                    f'<option {"selected" if label==model else ""}>{esc(label)}</option>' for label in LABELS)+'</select></label>'
                body+='<p><button name="decision" value="aprobada">Aprobar revisión</button> <button name="decision" value="descartada">Descartar</button> <button name="decision" value="borrador">Guardar revisión parcial</button></p></form>'
                body+="""<script>
                    const review=document.querySelector('#revision-individual');
                    for(const field of review.querySelectorAll('input:not([type=hidden])')){
                        const key=['revision-gnv',review.elements.modelo.value,review.elements.sha.value,field.name].join(':');
                        try {
                            field.value=sessionStorage.getItem(key) ?? field.value;
                            field.addEventListener('input',()=>sessionStorage.setItem(key,field.value));
                        } catch {}
                    }
                </script>"""
            body+=f'<h2 id="contacto">Hoja de contacto</h2><p>{len(matches)} resultados · Página {page} de {pages}</p>'
            if anchor:
                clear_link=urlencode(dict(modelo=model))
                body+=f'<p>Fotos visualmente próximas. Confirma por separado la identidad de cada vehículo. <a href="?{esc(clear_link)}#contacto">Mostrar toda la clase</a></p>'
            body+='<p>Atajos fuera de los campos: / buscar, ← página anterior, → página siguiente.</p>'
            for target,label in ((page-1,'Anterior'),(page+1,'Siguiente')):
                if 1<=target<=pages:
                    url=urlencode(dict(filters,modelo=model,pagina=target))
                    body+=f'<a id="pagina-{label.lower()}" href="?{esc(url)}#contacto">{label}</a> '
            body+="""<script>document.addEventListener('keydown', event=>{
                if(event.altKey||event.ctrlKey||event.metaKey||event.shiftKey||
                    event.target.closest('input,textarea,select,button,[contenteditable]')) return;
                const selectors={'/':'input[name=buscar]','ArrowLeft':'#pagina-anterior','ArrowRight':'#pagina-siguiente'};
                if(!(event.key in selectors)) return;
                const target=document.querySelector(selectors[event.key]);
                if(!target) return;
                event.preventDefault();
                if(event.key==='/') target.focus(); else target.click();
            });</script>"""
            if matches:
                body+=f'<form method="post" action="/descartar-lote"><input type="hidden" name="token" value="{token}"><input type="hidden" name="modelo" value="{esc(model)}">'
                body+=''.join(f'<input type="hidden" name="{key}" value="{esc(value)}">' for key,value in dict(filters,pagina=page).items())
                body+='<p>Atajos en la hoja: J/K para recorrer, X para seleccionar, F para abrir la fuente.</p><button type="button" id="select-page">Seleccionar esta hoja</button> <button type="button" id="clear-page">Quitar selección</button> <span id="selection-count" role="status"></span><div class="contacto">'
                start=(page-1)*page_size
                for item in matches[start:start+page_size]:
                    digest=item['sha256']
                    title=item.get('titulo') or 'Foto sin título'
                    if digest in plan:
                        title=f'{plan[digest]}. {title}'
                    category,notes=signal(item)
                    body+=f'<article tabindex="-1"><a href="{esc(link(digest))}"><img loading="lazy" src="{esc(link(digest,"/miniatura"))}" alt="{esc(title)}">{esc(title)}</a><small title="{esc(notes)}">{CATEGORIES[category]}</small><small>{esc(item.get("autor",""))} · {esc(item.get("licencia",""))}</small><label><input type="checkbox" name="sha" value="{esc(digest)}"> Seleccionar foto</label>'
                    margin=signals.get(digest,['','',[]])[2:]
                    margins=margin[0] if margin else [None,None]
                    guesses=[f'{name}: {values.get(digest,"pendiente")}' + (f' (margen {gap:g})' if gap is not None else '')
                             for name,values,gap in zip(('CLIP','SigLIP'),(clip,siglip),margins)]
                    evidence=f'{" · ".join(map(esc,guesses))}'
                    if filters['categoria']=='calibracion':
                        body+=f'<small>Esperado: {esc(model)}</small><details><summary>Ver predicciones</summary><small>{evidence}</small></details>'
                    else:
                        body+=f'<small>Esperado: {esc(model)} · {evidence}</small>'
                    note=visual_notes.get(digest,{})
                    if (model,digest) in rejected_ai and not calibration_view:
                        body+='<small>Excluida por inspección de IA.</small>'
                    if note.get('evidencia'):
                        body+=f'<small>Observación de IA: {esc(note["evidencia"])}</small>'
                    if note.get('relacion_posible'):
                        body+=f'<small>Cotejar posible vehículo repetido con {esc(note["relacion_posible"].replace(";", ", "))} de esta hoja.</small>'
                    if note.get('metadatos_licencia_coinciden')=='False':
                        body+='<small>Revisar la correspondencia de licencia o procedencia.</small>'
                    source=item['fuente']
                    if urlsplit(source).scheme in ('http','https'):
                        body+=f'<a data-fuente href="{esc(source)}" target="_blank" rel="noopener noreferrer">Fuente original</a>'
                    terms=item.get('licencia_url','')
                    if urlsplit(terms).scheme in ('http','https') and urlsplit(terms).hostname=='creativecommons.org':
                        body+=f'<a href="{esc(terms)}" target="_blank" rel="noopener noreferrer">Texto de licencia</a>'
                    reassignment=''
                    if category in ('etiqueta','alternativa'):
                        reassignment='<label>Modelo confirmado <select data-modelo-confirmado>'+''.join(
                            f'<option {"selected" if label==model else ""}>{esc(label)}</option>' for label in LABELS)+'</select></label>'
                    body+='<details class="anotacion"><summary>Datos por foto</summary>'+reassignment+''.join(
                        f'<label>{label}<input name="{name}:{digest}" maxlength="250" disabled></label>'
                        for name,label in (('generacion','Generación'),('angulo','Ángulo'),('grupo','Grupo físico'),('evidencia','Evidencia o descarte')))+ '<button type="button" data-decision="aprobada">Confirmar foto y guardar</button> <button type="button" data-decision="descartada">Descartar y guardar</button> <small role="status"></small></details></article>'
                body+='</div><label>Evidencia común de licencia o motivo de descarte <input name="evidencia" maxlength="250"></label> <button>Descartar seleccionadas</button>'
                body+='<fieldset><legend>Aprobar vistas del mismo vehículo</legend>'
                body+=''.join(f'<label>{key}<input name="{key}" maxlength="250"></label> ' for key in ('generacion','angulo','grupo'))
                body+='<p><label><span><input type="checkbox" name="confirmacion" value="si"> Revisé cada foto y su fuente. Confirmo que comparten vehículo, generación, ángulo y evidencia de licencia.</span></label></p>'
                body+='<button formaction="/aprobar-lote">Aprobar vistas del mismo vehículo</button></fieldset>'
                body+='<p><label><span><input type="checkbox" name="revision_individual" value="si"> Revisé cada foto seleccionada y confirmé sus datos individuales.</span></label> <button formaction="/aprobar-hoja">Guardar aprobaciones individuales</button></p></form>'
                body+="<script>for(const box of document.querySelectorAll('article input[name=sha]')){const details=box.closest('article').querySelector('.anotacion');const toggle=()=>{details.open=box.checked;for(const field of details.querySelectorAll('input')) field.disabled=!box.checked};box.addEventListener('change',toggle);toggle()}</script>"
                body+="""<script>
                    const sheet=document.querySelector('form[action="/descartar-lote"]');
                    const boxes=[...sheet.querySelectorAll('article input[name=sha]')];
                    function selected(){document.querySelector('#selection-count').textContent=boxes.filter(box=>box.checked&&!box.disabled).length+' seleccionadas';}
                    sheet.addEventListener('change',selected);
                    for(const [id,value] of [['select-page',true],['clear-page',false]]){
                        document.getElementById(id).onclick=()=>{
                            for(const box of boxes) if(!box.disabled){box.checked=value;box.dispatchEvent(new Event('change'));}
                            selected();
                        };
                    }
                    sheet.addEventListener('click',async event=>{
                        const button=event.target.closest('[data-decision]');
                        if(!button) return;
                        const card=button.closest('article'), box=card.querySelector('input[name=sha]');
                        const status=card.querySelector('[role=status]');
                        const params=new URLSearchParams({token:sheet.elements.token.value,modelo:sheet.elements.modelo.value,sha:box.value,decision:button.dataset.decision});
                        const confirmed=card.querySelector('[data-modelo-confirmado]');
                        if(confirmed) params.set('modelo_confirmado',confirmed.value);
                        for(const field of ['generacion','angulo','grupo','evidencia']){
                            const input=card.querySelector('input[name="'+field+':'+box.value+'"]');
                            params.set(field,input.value);
                        }
                        const buttons=card.querySelectorAll('[data-decision]');
                        for(const action of buttons) action.disabled=true;
                        status.textContent='Guardando…';
                        try{
                            const reply=await fetch('/decision-individual',{method:'POST',body:params});
                            status.textContent=await reply.text();
                            if(!reply.ok) throw new Error(status.textContent);
                            box.checked=false; box.disabled=true;
                            for(const input of card.querySelectorAll('details input,details select')) input.disabled=true;
                            selected();
                        }catch(error){
                            status.textContent=error.message;
                            for(const action of buttons) action.disabled=false;
                        }
                    });
                    selected();
                </script>"""
                body+="""<script>document.addEventListener('keydown', event=>{
                    if(event.altKey||event.ctrlKey||event.metaKey||event.shiftKey||
                        event.target.closest('input,textarea,select,button,[contenteditable]')) return;
                    const cards=[...document.querySelectorAll('.contacto article')];
                    const i=cards.indexOf(event.target.closest('article'));
                    if(!cards.length||!['j','k','x','f'].includes(event.key)) return;
                    const current=cards[Math.max(0,i)];
                    event.preventDefault();
                    if(event.key==='j'||event.key==='k'){
                        const next=i<0?0:Math.min(cards.length-1,Math.max(0,i+(event.key==='j'?1:-1)));
                        cards[next].focus();
                    }else if(event.key==='x'){current.querySelector('input[name=sha]').click();current.focus();}
                    else{current.querySelector('[data-fuente]')?.click();}
                });</script>"""
            self.send('<meta charset="utf-8"><style>body{font:16px system-ui;max-width:950px;margin:30px auto}label{display:inline-grid}img{max-width:100%;height:auto}.contacto{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:1rem;margin:1rem 0}.contacto article{display:grid;align-content:start;gap:.4rem}.contacto img{display:block;height:135px;width:100%;object-fit:contain}.contacto label{display:block}</style>'+body)

        def do_POST(self):
            if self.headers.get('Host')!=f'127.0.0.1:{port}' or self.headers.get('Origin')!=f'http://127.0.0.1:{port}': return self.send('Origen inválido',code=403)
            try:
                size=int(self.headers.get('Content-Length',0))
                if not 0<size<=320000: raise ValueError('El formulario está vacío o excede el tamaño permitido.')
                route=urlsplit(self.path).path
                batch=route in ('/descartar-lote','/aprobar-lote','/aprobar-hoja')
                form=parse_qs(self.rfile.read(size).decode(),max_num_fields=5*MAX_PAGE_SIZE+len(FILTERS)+12)
                get=lambda k:form.get(k,[''])[0].strip()[:250]
                m,s,d=(get(k) for k in ('modelo','sha','decision'))
                fields=[get(k) for k in ('generacion','angulo','grupo','evidencia')]
                if not secrets.compare_digest(get('token'),token):
                    if route=='/identidad-masiva':
                        return self.send(json.dumps(dict(error='La sesión venció.',codigo='sesion_vencida')),
                                         'application/json',403)
                    raise ValueError('La sesión del formulario venció. Recarga la página.')
                entries=candidates()
                if route=='/identidad-masiva':
                    from revision_masiva import write
                    try:
                        items=json.loads(form.get('items',['[]'])[0])
                        if not isinstance(items,list) or not all(isinstance(x,dict) for x in items):
                            raise ValueError('La selección no es válida.')
                        if d=='siguiente':
                            if not 1<=len(items)<=200 or any((x.get('modelo'),x.get('sha')) not in entries for x in items):
                                raise ValueError('El lote no es válido.')
                            from reservas_revision import defer
                            defer(root,get('propietario') or 'humano',[x['sha'] for x in items])
                            return self.send(json.dumps(dict(guardadas=0,aplazadas=len(items))),'application/json')
                        outcome=write(root,entries,items,d,get('propietario') or 'humano',details=True)
                    except (ValueError,KeyError,TypeError) as error:
                        return self.send(json.dumps(dict(error=str(error))),'application/json',400)
                    publish_identity()
                    from decisiones_ia import human_acceptances
                    try:
                        accepted,pending=human_acceptances(entries.values(),root)
                        from revision_masiva import remember_eligible
                        remember_eligible(root,accepted)
                        reasons=sorted({reason for item in items for reason in pending.get(item['sha'],[])})
                    except (OSError,ValueError,sqlite3.Error):
                        logging.exception('Decisión guardada; elegibilidad pendiente')
                        accepted={}
                        reasons=['La decisión está guardada; la publicación se comprobará automáticamente.']
                    return self.send(json.dumps(dict(**outcome,
                        elegibles=sum(item['sha'] in accepted for item in items),
                        motivos=reasons),ensure_ascii=False),'application/json')
                if route=='/identidad-calibracion':
                    sample_path = root/'muestras-calibracion.json'
                    samples = json.loads(sample_path.read_bytes())['samples'] if sample_path.is_file() else {}
                    if d not in ('correcto','incorrecto','dudoso') or (m,s) not in entries or s not in samples.get(m,[]):
                        raise ValueError('La decisión o la fotografía no pertenece a la muestra de identidad.')
                    with closing(decisions(root)) as db, db:
                        db.execute('CREATE TABLE IF NOT EXISTS identidad_calibracion (modelo TEXT, sha TEXT, decision TEXT NOT NULL, PRIMARY KEY(modelo,sha))')
                        db.execute('INSERT OR IGNORE INTO identidad_calibracion VALUES (?,?,?)',(m,s,d))
                    publish_identity()
                    self.send_response(303)
                    self.send_header('Location','/calibracion?muestra=kilo')
                    self.end_headers()
                    return
                if route=='/decision-par':
                    a,b=sorted((get('a'),get('b')))
                    pairs=json.loads((root/'pares-revision.json').read_bytes()).get('modelos',{})
                    if d not in OPTIONS or a==b or not all((m,key) in entries for key in (a,b)) or not any(
                            sorted((pair['a'],pair['b']))==[a,b] for pair in pairs.get(m,[])):
                        raise ValueError('El par ya no figura en la cola actual o la decisión no es válida.')
                    historical=historical_decisions(root)
                    if d=='duplicada' and (m,entries[m,b]['fuente'].rstrip('/')) in historical:
                        return self.send('La segunda foto tiene una decisión histórica.',code=409)
                    try:
                        with closing(decisions(root)) as db, db:
                            save_pair(db,m,a,b,d)
                    except ValueError as error:
                        return self.send(esc(error),code=409)
                    self.send_response(303)
                    self.send_header('Location','/pares?'+urlencode(dict(modelo=m)))
                    self.end_headers()
                    return
                historical=historical_decisions(root)
                def pending(digest):
                    row=entries.get((m,digest))
                    return row and row.get('revisada') not in ('si','descartada') and (m,row['fuente'].rstrip('/')) not in historical
                def review_issue(digest, group):
                    row=entries[m,digest]
                    with closing(decisions(root)) as db:
                        records=pair_votes(db)
                        approved=list(db.execute("SELECT sha,grupo FROM decisiones WHERE decision='aprobada' OR decision LIKE 'aprobada:%'"))
                    _,duplicates,conflict=resolve_pairs(records,[*approved,(digest,group)])
                    if digest in duplicates or conflict:
                        return 'La foto es una copia descartada o su grupo contradice una decisión de pares.'
                    if group==row.get('grupo') and group.startswith(('commons-','mendeley-')):
                        return 'Registra el grupo físico confirmado. El identificador de la fuente es provisional.'
                    return approval_issue(root,row)
                if batch:
                    selected=list(dict.fromkeys(form.get('sha',[])))
                    if not 0<len(selected)<=MAX_PAGE_SIZE:
                        raise ValueError(f'Selecciona entre 1 y {MAX_PAGE_SIZE} fotos.')
                    if not all(map(pending,selected)):
                        raise ValueError('Al menos una foto seleccionada ya no está pendiente. Recarga la hoja.')
                    if route=='/aprobar-hoja':
                        if get('revision_individual')!='si':
                            return self.send('Confirma que revisaste cada foto y su fuente.',code=400)
                        records=[]
                        for digest in selected:
                            annotation=[get(f'{key}:{digest}') for key in ('generacion','angulo','grupo','evidencia')]
                            issue=review_issue(digest,annotation[2])
                            if issue or not all(annotation):
                                return self.send(f'{digest[:12]} · {issue or "Completa los cuatro datos individuales."}',code=400)
                            records.append((m,digest,'aprobada',*annotation))
                        with closing(decisions(root)) as db, db:
                            db.executemany('INSERT OR IGNORE INTO decisiones VALUES (?,?,?,?,?,?,?)',records)
                        return self.redirect(m,**{key:get(key) for key in FILTERS})
                    if not fields[-1]: raise ValueError('Escribe la evidencia de licencia o el motivo del descarte.')
                    approval=route=='/aprobar-lote'
                    if approval and (get('confirmacion')!='si' or not all(fields)):
                        return self.send('Revisa cada foto y confirma la licencia y los datos comunes.',code=400)
                    if approval:
                        for digest in selected:
                            issue=review_issue(digest,fields[2])
                            if issue:
                                return self.send(f'{digest[:12]} · {issue}',code=400)
                    decision='aprobada' if approval else 'descartada'
                    recorded=fields if approval else ('','','',fields[-1])
                    with closing(decisions(root)) as db, db:
                        db.executemany('INSERT OR IGNORE INTO decisiones VALUES (?,?,?,?,?,?,?)',
                                       [(m,digest,decision,*recorded) for digest in selected])
                    return self.redirect(m,**{key:get(key) for key in FILTERS})
                if not pending(s):
                    raise ValueError('La foto ya no está pendiente o no pertenece a esta clase.')
                if d=='borrador':
                    data=dict(zip(('generacion','angulo','grupo','evidencia'),fields))
                    with closing(decisions(root)) as db, db:
                        db.execute('CREATE TABLE IF NOT EXISTS borradores_revision (modelo TEXT, sha TEXT, datos TEXT, PRIMARY KEY(modelo,sha))')
                        db.execute('INSERT OR REPLACE INTO borradores_revision VALUES (?,?,?)',(m,s,json.dumps(data,ensure_ascii=False)))
                    return self.redirect(m,sha=s,**{key:get(key) for key in FILTERS})
                if d not in ('aprobada','descartada'):
                    raise ValueError('Selecciona aprobar, descartar o guardar una revisión parcial.')
                if not fields[-1]:
                    raise ValueError('Falta la evidencia de licencia o el motivo de descarte.')
                if d=='aprobada' and not all(fields): return self.send('Completa generación, ángulo, grupo y evidencia de revisión de licencia.',code=400)
                if d=='aprobada':
                    issue=review_issue(s,fields[2])
                    if issue:
                        return self.send(issue,code=400)
                    confirmed_model=get('modelo_confirmado') or m
                    if confirmed_model not in LABELS:
                        raise ValueError('El modelo confirmado está fuera del catálogo.')
                    if confirmed_model!=m:
                        d=f'aprobada:{confirmed_model}'
                with closing(decisions(root)) as db, db:
                    saved=db.execute('INSERT OR IGNORE INTO decisiones VALUES (?,?,?,?,?,?,?)',(m,s,d,*fields)).rowcount
                if route=='/decision-individual':
                    return self.send('Decisión guardada.' if saved else 'Ya existe una decisión para esta foto.',
                                     'text/plain; charset=utf-8',200 if saved else 409)
                self.redirect(m,**{key:get(key) for key in FILTERS})
            except UnicodeError:
                self.send('La codificación del formulario no es válida. Recarga la página.',code=400)
            except ValueError as error:
                self.send(str(error) or 'El formulario contiene un valor no admitido.', 'text/plain; charset=utf-8',400)
            except (sqlite3.Error,OSError):
                if urlsplit(self.path).path=='/identidad-masiva':
                    logging.exception('Guardado masivo aplazado')
                    self.send(json.dumps(dict(error='No se pudo confirmar el guardado. Conserva la selección y reintenta.')),
                              'application/json',503)
                else:
                    raise

        def redirect(self, model, **filters):
            self.send_response(303)
            self.send_header('Location','/?'+urlencode(dict(modelo=model,**filters)))
            self.end_headers()
    class PanelServer(ThreadingHTTPServer):
        def handle_error(self,request,client_address):
            logging.exception('Error de solicitud en panel desde %s',client_address)
    PanelServer(('127.0.0.1',port),Handler).serve_forever()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('datos',type=Path); p.add_argument('--puerto',type=int,default=8768)
    p.add_argument('--progreso',type=Path)
    a=p.parse_args()
    from logging.handlers import RotatingFileHandler
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',
        handlers=[RotatingFileHandler(a.datos/'panel-local.log',maxBytes=2_000_000,backupCount=3,encoding='utf8')])
    serve(a.datos.resolve(),a.puerto,a.progreso)
