"""Recupera evidencia documental con caché y checkpoint; no predice identidad."""
import argparse
import hashlib
import json
import sqlite3
import time
import io
import socket
import msvcrt
import re
from email.utils import parsedate_to_datetime
from urllib.error import URLError
from PIL import Image, ImageOps
import imagehash
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit
from urllib.error import HTTPError
from urllib.request import Request,urlopen

from commons import fetch, clean
from decisiones_ia import records, identity_votes
from decisiones_ia import source_key
from openverse_flickr import license_matches
from semisupervisado import original_folder_matches

VERSION=6


def request_json(db, url):
    now=time.time()
    cached=db.execute('SELECT payload,retry FROM cache WHERE url=?',(url,)).fetchone()
    if cached and cached[1]>now:
        return json.loads(cached[0])
    host=urlsplit(url).hostname
    backoff=db.execute('SELECT retry FROM hosts WHERE host=?',(host,)).fetchone()
    if backoff and backoff[0]>now:
        return {'error':'host_en_espera','retry_at':backoff[0]}
    try:
        payload=json.loads(fetch(url,4_000_000)); retry=now+7*86400
    except HTTPError as exc:
        delay=3600
        header=exc.headers.get('Retry-After','')
        if header.isdigit():
            delay=max(delay,int(header))
        elif header:
            try: delay=max(delay,parsedate_to_datetime(header).timestamp()-now)
            except (ValueError,TypeError): pass
        payload={'error':f'HTTP_{exc.code}','url':url}
        retry=now+delay
        if exc.code==429:
            db.execute('INSERT OR REPLACE INTO hosts VALUES (?,?)',(host,retry))
    except (URLError,OSError,ValueError) as exc:
        payload={'error':'timeout' if isinstance(exc,(TimeoutError,socket.timeout)) or
                 'timed out' in str(exc).lower() else type(exc).__name__,'detalle':str(exc)}
        retry=now+3600
    db.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?)',(url,json.dumps(payload),retry))
    db.commit()
    # Commons limita con 429 a los clientes anónimos y el trabajador de
    # descarga comparte el mismo host. Un segundo entre consultas evita volver
    # a entrar en backoff y respeta el límite de solicitudes de la misión.
    time.sleep(1.0)
    return payload


def local_metadata(root,needed=None):
    result={}
    sources=set((root/'opencode-staging/lotes').glob('*/metadatos_completos.jsonl'))
    sources.update((root/'importados').glob('*/metadatos_completos.jsonl'))
    sources.update((root/'entrada').glob('*/metadatos_completos.jsonl'))
    for provider in ('flickr','wikimedia','carimages','hugging-face'):
        sources.update((root/provider).glob('*meta*.jsonl'))
    for file in sorted(sources):
        try:
            with file.open(encoding='utf-8-sig') as stream:
                for line in stream:
                    try: row=json.loads(line)
                    except ValueError: continue
                    if row.get('sha256') and (needed is None or row['sha256'] in needed):
                        result.setdefault(row['sha256'],[]).append(dict(row,registro_original=str(file)))
        except OSError:
            continue
    return result


def exact_resource(db, url, raw):
    """Compara bytes del recurso exacto; pHash se conserva como evidencia auxiliar."""
    if urlsplit(url).scheme!='https' or urlsplit(url).hostname not in (
            'upload.wikimedia.org','thumb.wikimedia.org') and not (
            urlsplit(url).hostname or '').endswith('.staticflickr.com'):
        return {'error':'recurso_no_autorizado'}
    key='bytes:'+url
    host=urlsplit(url).hostname
    pause=db.execute('SELECT retry FROM hosts WHERE host=?',(host,)).fetchone()
    if pause and pause[0]>time.time():
        return {'error':'host_en_espera','retry_at':pause[0]}
    cached=db.execute('SELECT payload,retry FROM cache WHERE url=?',(key,)).fetchone()
    if cached and cached[1]>time.time():
        evidence=json.loads(cached[0])
    else:
        try:
            remote=fetch(url,20_000_000)
            with Image.open(io.BytesIO(remote)) as im:
                fingerprint=str(imagehash.phash(ImageOps.exif_transpose(im).convert('RGB')))
            evidence=dict(sha256=hashlib.sha256(remote).hexdigest(),phash=fingerprint,url=url)
        except (OSError,ValueError) as exc:
            evidence={'error':f'HTTP_{exc.code}' if isinstance(exc,HTTPError) else type(exc).__name__}
            if isinstance(exc,HTTPError) and exc.code==429:
                delay=exc.headers.get('Retry-After','3600')
                db.execute('INSERT OR REPLACE INTO hosts VALUES (?,?)',
                           (host,time.time()+max(3600,int(delay) if delay.isdigit() else 3600)))
        db.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?)',
                   (key,json.dumps(evidence),time.time()+(3600 if 'error' in evidence else 7*86400)))
        db.commit()
    return dict(evidence,bytes_coinciden=evidence.get('sha256')==hashlib.sha256(raw).hexdigest())


def openverse(db, row):
    parts=urlsplit(row['fuente'])
    if parts.hostname=='api.openverse.org' and '/images/' in parts.path:
        return request_json(db,row['fuente'])
    query=urlencode(dict(q=row['fuente'],page_size=20))
    data=request_json(db,'https://api.openverse.org/v1/images/?'+query)
    if 'error' in data:
        return data
    matches=[r for r in data.get('results',[]) if r.get('foreign_landing_url','').rstrip('/')==
             row['fuente'].rstrip('/') and r.get('url')==row.get('descarga')]
    return matches[0] if len(matches)==1 else {'error':'openverse_sin_coincidencia_univoca'}


def flickr(db,row):
    # oEmbed público no necesita clave y confirma autor y publicación.
    data=request_json(db,'https://www.flickr.com/services/oembed/?'+urlencode(
        dict(url=row['fuente'],format='json')))
    return data


def flickr_document(db,row):
    """Public per-photo JSON-LD: attribution/license without downloading images."""
    key='flickr-jsonld:'+row['fuente']
    now=time.time()
    cached=db.execute('SELECT payload,retry FROM cache WHERE url=?',(key,)).fetchone()
    if cached and cached[1]>now:return json.loads(cached[0])
    host=urlsplit(row['fuente']).hostname
    pause=db.execute('SELECT retry FROM hosts WHERE host=?',(host,)).fetchone()
    if pause and pause[0]>now:return dict(error='host_en_espera',retry_at=pause[0])
    try:
        request=Request(row['fuente'],headers={'User-Agent':'SIGE-GNV educational attribution audit/1.0'})
        with urlopen(request,timeout=15) as response:raw=response.read(4_000_001)
        if len(raw)>4_000_000:raise ValueError('Página excede límite de metadatos')
        text=raw.decode('utf8',errors='replace')
        images=[]
        for body in re.findall(r'<script[^>]*type=["\x27]application/ld\+json["\x27][^>]*>(.*?)</script>',text,re.S|re.I):
            try:payload=json.loads(body)
            except ValueError:continue
            images.extend(item for item in payload.get('@graph',[payload]) if item.get('@type')=='ImageObject')
        photo_id=urlsplit(row['fuente']).path.rstrip('/').split('/')[-1]
        matches=[item for item in images if urlsplit(item.get('acquireLicensePage','')).path.rstrip('/').split('/')[-1]==photo_id]
        if len(matches)!=1:result=dict(error='jsonld_sin_fotografia_univoca')
        else:
            item=matches[0]
            result=dict(pagina=row['fuente'],photo_id=photo_id,url_publicada=item.get('contentUrl'),
                pagina_licencia=item.get('acquireLicensePage'),licencia_url=item.get('license'),
                autor=item.get('author',{}).get('name'),autor_url=item.get('author',{}).get('url'),
                pagina_sha256=hashlib.sha256(raw).hexdigest(),fecha_consulta=now,
                url_descarga_en_pagina=row.get('descarga','').replace('https:','') in text.replace('\\/','/'))
        retry=now+(3600 if 'error' in result else 7*86400)
    except (OSError,ValueError) as error:
        result=dict(error=type(error).__name__,detalle=str(error));retry=now+3600
        if isinstance(error,HTTPError) and error.code==429:
            delay=error.headers.get('Retry-After','3600')
            retry=now+max(3600,int(delay) if delay.isdigit() else 3600)
            db.execute('INSERT OR REPLACE INTO hosts VALUES (?,?)',(host,retry))
    db.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?)',(key,json.dumps(result,ensure_ascii=False),retry));db.commit()
    time.sleep(1)
    return result


def save(path, value):
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
    temporary.replace(path)


def prior_confirmation_still_matches(previous, row, sha):
    """Reuse an exact-SHA licence proof when a transient retry is all that changed."""
    if (not previous or previous.get('documentos_confirmados') is not True
        or previous.get('sha256') != sha or previous.get('sha_local_coincide') is not True):
        return False
    from openverse_flickr import license_matches
    archived=previous.get('metadatos_archivados',[])
    if isinstance(archived,list):
        for item in archived:
            if not isinstance(item,dict):
                continue
            if (item.get('sha256')==sha and item.get('autor')==row.get('autor')
                and source_key(item.get('fuente',''))==source_key(row.get('fuente',''))
                and item.get('licencia')==row.get('licencia')
                and str(item.get('licencia_url','')).rstrip('/')==str(row.get('licencia_url','')).rstrip('/')
                and license_matches(item.get('licencia',''),item.get('licencia_url',''))):
                return True
    # Some providers keep the verified original attribution directly in evidence.
    return bool(previous.get('sha1_original_coincide') is True
        and previous.get('autor_original')==row.get('autor')
        and previous.get('licencia_original')==row.get('licencia')
        and previous.get('licencia_url_original')==row.get('licencia_url')
        and license_matches(row.get('licencia',''),row.get('licencia_url','')))


def run(root, limit, seconds, only_human=False, models=None,use_archives=True,only_pending=False,shas=None):
    started=time.monotonic()
    doc=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset'
    inventory={r['sha256']:r for r in records(root/'consolidado.csv')}
    if models is not None:
        inventory={s:r for s,r in inventory.items() if r['modelo'] in models}
    if shas is not None:
        wanted={str(s).lower() for s in shas}
        inventory={s:r for s,r in inventory.items() if s.lower() in wanted}
    partial=json.loads((doc/'checkpoint-visual-codex-cert50.json').read_bytes())['filas']
    kilo_path=root/'manifiesto-alta-confianza-completo.json'
    kilo=json.loads(kilo_path.read_bytes()).get('manifest',[]) if kilo_path.is_file() else []
    queue=list(dict.fromkeys([r['sha256'] for r in partial if r['estado']=='parcial']+
                             [r['sha256'] for r in kilo if r.get('is_high_confidence')]))
    historical=json.loads((root/'particiones.json').read_bytes())
    protected={r['sha256']:part for part in ('train','val','test') for r in historical[part]}
    protected.update({sha:'calibracion' for _,sha in identity_votes(root,calibration_only=True)})
    protected.update({r['sha256']:r.get('particion','referencia') for r in records(
        doc/'referencias-experimentales.csv')})
    index_path=root/'opencode-staging/mendeley-cc5h2j9w68-indice.json'
    index=json.loads(index_path.read_bytes()) if index_path.is_file() else {}
    published={r['download_url']:r for r in index.get('files',[])}
    queue=list(dict.fromkeys(queue+[sha for sha,row in inventory.items() if row['fuente'] in published]
                             +list(inventory)))
    correct={sha for (_,sha),vote in identity_votes(root).items() if vote=='correcto'}
    if use_archives:
        # Con un subconjunto explícito basta cargar sus registros archivados:
        # `local_metadata` recorre cientos de archivos y no hace falta leerlos
        # todos cuando solo se van a cotejar unas pocas fotos.
        needed=correct if only_human else (set(inventory) if shas is not None else None)
        archived=local_metadata(root,needed)
    else:
        archived={}
    # Tras los parciales, los recursos estructurados pueden resolverse sin red.
    queue=[sha for sha in queue if sha in inventory]
    priority=queue[:48]
    if only_human:
        queue=sorted([sha for sha in queue if sha in correct],key=lambda sha:(
            inventory.get(sha,{}).get('fuente') not in published,sha not in archived,sha))
    else:
        queue=priority+sorted(queue[48:],key=lambda sha:(
        inventory.get(sha,{}).get('fuente') not in published,
        sha not in archived,sha not in correct))
    processed=0
    with closing(sqlite3.connect(root/'documentacion.sqlite')) as db:
        # Codex y Kilo escriben esta misma base sin pasar por el candado de
        # archivo: sin espera explícita cada commit perdía la carrera y el
        # ciclo entero moría con `database is locked`. 20 s basta para que el
        # otro escritor termine su transacción y el proceso siga vivo.
        db.execute('PRAGMA busy_timeout=20000')
        db.execute('CREATE TABLE IF NOT EXISTS cache (url TEXT PRIMARY KEY, payload TEXT, retry REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS hosts (host TEXT PRIMARY KEY, retry REAL)')
        for url,payload,retry in db.execute('SELECT url,payload,retry FROM cache WHERE retry>?',(time.time(),)).fetchall():
            if '429' in str(json.loads(payload).get('error','')):
                host=urlsplit(url).hostname
                if host:
                    db.execute('INSERT OR REPLACE INTO hosts VALUES (?,?)',(host,retry))
        db.commit()
        db.execute('CREATE TABLE IF NOT EXISTS expedientes (sha TEXT PRIMARY KEY, signature TEXT, evidence TEXT, updated REAL)')
        for sha in queue:
            if processed>=limit or time.monotonic()-started>=seconds:
                break
            row=inventory.get(sha)
            if not row:
                continue
            signature=hashlib.sha256(json.dumps([VERSION,row,protected.get(sha),archived.get(sha)],sort_keys=True).encode()).hexdigest()
            previous=db.execute('SELECT signature,evidence FROM expedientes WHERE sha=?',(sha,)).fetchone()
            previous_evidence=json.loads(previous[1]) if previous else {}
            if previous and previous[0]!=signature and prior_confirmation_still_matches(previous_evidence,row,sha):
                try:
                    with Path(row['archivo']).open('rb') as stream:
                        if hashlib.file_digest(stream,'sha256').hexdigest()==sha:
                            # Do not replace archived rights proof with a cooldown/429 result.
                            continue
                except OSError:
                    pass
            if previous and only_pending and json.loads(previous[1]).get('documentos_confirmados'):
                continue
            if previous and previous[0]==signature:
                old=json.loads(previous[1])
                if (old.get('next_retry') or 0)>time.time() or old.get('documentos_confirmados'):
                    continue
            result=dict(sha256=sha,modelo=row['modelo'],documentos_confirmados=False,
                        grupo_propuesto='procedencia:'+row['autor'].casefold(),
                        grupo_fisico_confirmado=False,reserva=protected.get(sha),
                        bloqueos=[],next_retry=time.time()+86400)
            path=Path(row['archivo'])
            try:
                raw=path.read_bytes()
                result['sha_local_coincide']=hashlib.sha256(raw).hexdigest()==sha
                result['metadatos_archivados']=archived.get(sha,[])
                result['evidencia_archivada_compatible']=[
                    a['registro_original'] for a in archived.get(sha,[])
                    if all(a.get(k)==row.get(k) for k in ('sha256','autor','licencia'))
                    and license_matches(a.get('licencia',''),a.get('licencia_url',''))]
                archived_proof=[a for a in archived.get(sha,[])
                    if a.get('sha256')==sha and a.get('autor')==row['autor']
                    and a.get('licencia')==row['licencia']
                    and source_key(a.get('fuente',''))==source_key(row['fuente'])
                    and license_matches(a.get('licencia',''),a.get('licencia_url',''))
                    and a.get('pageid') and a.get('size')==len(raw)]
                fingerprint=row.get('phash','')
                result['posibles_duplicados']=[r['sha256'] for r in inventory.values()
                    if r['sha256']!=sha and re.fullmatch('[0-9a-fA-F]{16}',fingerprint)
                    and re.fullmatch('[0-9a-fA-F]{16}',r.get('phash',''))
                    and (int(fingerprint,16)^int(r['phash'],16)).bit_count()<=4]
                result['cruces_perceptuales']={s:protected[s] for s in result['posibles_duplicados'] if s in protected}
                source=urlsplit(row['fuente'])
                if archived_proof and result['sha_local_coincide']:
                    result.update(documentos_confirmados=True,
                                  metodo_documental='manifiesto_original_sha_tamano_y_atribucion',
                                  pagina_commons=str(archived_proof[0]['pageid']),
                                  registro_probatorio=archived_proof[0]['registro_original'])
                elif source.hostname=='commons.wikimedia.org':
                    title=unquote(source.path.split('/wiki/',1)[1])
                    with Image.open(io.BytesIO(raw)) as image:
                        width=image.width
                    url='https://commons.wikimedia.org/w/api.php?'+urlencode(dict(
                        action='query',titles=title,prop='imageinfo',iiprop='url|sha1|extmetadata',
                        iiurlwidth=width,format='json',formatversion=2))
                    cached=db.execute('SELECT payload,retry FROM cache WHERE url=?',(url,)).fetchone()
                    if cached and cached[1]>time.time():
                        payload=json.loads(cached[0])
                    else:
                        payload=request_json(db,url)
                    if 'error' in payload:
                        result['bloqueos'].append('fuente_no_accesible')
                        result['error_fuente']=payload
                        # Un backoff de host no caduca en una hora fija: se
                        # reprograma para el instante en que el host vuelve a
                        # aceptar consultas, sin repetir la consulta antes.
                        if payload.get('error')=='host_en_espera':
                            result['next_retry']=(payload.get('retry_at') or time.time())+15
                        else:
                            result['next_retry']=time.time()+3600
                    else:
                        page=payload['query']['pages'][0]
                        info=page.get('imageinfo',[{}])[0]
                        meta=info.get('extmetadata',{})
                        value=lambda k:meta.get(k,{}).get('value','')
                        author=clean(value('Artist'))
                        license_id=value('LicenseShortName').replace(' ','-')
                        license_url=value('LicenseUrl')
                        digest=hashlib.sha1(raw).hexdigest()
                        expected=info.get('sha1','')
                        match=bool(expected) and (digest==expected or int(digest,16)==int(expected,36))
                        if not match:
                            thumbnail=info.get('thumburl')
                            if thumbnail:
                                evidence=exact_resource(db,thumbnail,raw)
                                result['cotejo_miniatura']=evidence
                                match=evidence.get('bytes_coinciden',False)
                        result.update(pagina_commons=str(page.get('pageid','')),autor_original=author,
                                      licencia_original=license_id,licencia_url_original=license_url,
                                      recurso_publicado=info.get('url'),sha1_original_coincide=match)
                        for failed,reason in ((not match,'copia_local_distinta_del_original'),
                                              (author!=row['autor'],'atribucion_no_coincide'),
                                              (license_id!=row['licencia'],'licencia_no_coincide'),
                                              (not result['sha_local_coincide'],'integridad_local')):
                            if failed:
                                result['bloqueos'].append(reason)
                        result['documentos_confirmados']=bool(match and result['sha_local_coincide'] and
                            author==row['autor'] and license_id==row['licencia'] and
                            license_matches(license_id,license_url) and not value('Restrictions'))
                elif row['fuente'] in published:
                    original=published[row['fuente']]
                    result['indice_original']=original
                    result['documentos_confirmados']=bool(original.get('sha256')==sha and
                        result['sha_local_coincide'] and original_folder_matches(row['modelo'],original.get('folder',''))
                        and license_matches(row['licencia'],row['licencia_url']) and
                        license_matches(row['licencia'],index.get('license',{}).get('url','')))
                else:
                    if source.hostname in ('flickr.com','www.flickr.com'):
                        public=flickr_document(db,row)
                        result['flickr_jsonld']=public
                        if ('error' not in public and public.get('autor')==row['autor']
                                and license_matches(row['licencia'],public.get('licencia_url',''))
                                and (public.get('url_publicada')==row.get('descarga') or public.get('url_descarga_en_pagina'))
                                and result['sha_local_coincide']):
                            result.update(documentos_confirmados=True,metodo_documental='flickr_jsonld_publico_url_autor_licencia_y_sha_local')
                            result['bloqueos'].append('grupo_fisico_por_resolver')
                            if result['reserva']:result['bloqueos'].append('reserva_evaluacion_o_entrenamiento')
                            db.execute('INSERT OR REPLACE INTO expedientes VALUES (?,?,?,?)',
                                (sha,signature,json.dumps(result,ensure_ascii=False),time.time()))
                            db.commit();processed+=1
                            continue
                        result['flickr_original']=flickr(db,row)
                    result['openverse_original']=openverse(db,row)
                    original=result['openverse_original']
                    if 'error' not in original:
                        lid=('CC-'+str(original.get('license'))+'-'+str(original.get('license_version'))).upper().replace('CC-CC0','CC0')
                        resource=exact_resource(db,original.get('url',''),raw)
                        result['cotejo_recurso']=resource
                        result['documentos_confirmados']=bool(resource.get('bytes_coinciden') and
                            original.get('creator')==row['autor'] and lid==row['licencia']
                            and license_matches(lid,original.get('license_url','')))
                    else:
                        result['bloqueos'].append(original['error'])
                if not result['documentos_confirmados']:
                    result['bloqueos'].append('documentacion_incompleta')
                if result['reserva'] or result['cruces_perceptuales']:
                    result['bloqueos'].append('reserva_evaluacion_o_entrenamiento')
                if result['posibles_duplicados']:
                    result['bloqueos'].append('posible_duplicado')
                result['bloqueos'].append('grupo_fisico_por_resolver')
            except (OSError,ValueError,KeyError,IndexError) as exc:
                result['bloqueos'].append('error_documental:'+str(exc))
            db.execute('INSERT OR REPLACE INTO expedientes VALUES (?,?,?,?)',
                       (sha,signature,json.dumps(result,ensure_ascii=False),time.time()))
            db.commit()
            processed+=1
        evidence=[json.loads(r[0]) for r in db.execute('SELECT evidence FROM expedientes')]
    elapsed=time.monotonic()-started
    report=dict(candidatas_kilo=sum(bool(r.get('is_high_confidence')) for r in kilo),
                cola_unica=len(queue),procesados_esta_ejecucion=processed,total_cache=len(evidence),
                documentados=sum(r['documentos_confirmados'] for r in evidence),
                bloqueos=dict(Counter(k for r in evidence for k in r['bloqueos'])),
                segundos=elapsed,segundos_por_foto=elapsed/processed if processed else None,
                fotos_hora=processed*3600/elapsed if processed else 0,
                incorporaciones=0)
    report['errores_fuente']=dict(Counter(r.get('error_fuente',{}).get('error','sin_error_remoto')
                                          for r in evidence))
    save(root/'documentacion-resumen.json',report)
    print(json.dumps({k:v for k,v in report.items() if k not in ('bloqueos','errores_fuente')},ensure_ascii=True))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('--limite',type=int,default=500)
    parser.add_argument('--segundos',type=int,default=90)
    parser.add_argument('--votos-humanos',action='store_true')
    args=parser.parse_args()
    root=args.datos.resolve()
    with (root/'documentacion.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            raise SystemExit(75)
        run(root,args.limite,args.segundos,args.votos_humanos)
