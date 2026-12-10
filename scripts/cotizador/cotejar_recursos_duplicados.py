"""Agrupa solamente variantes del mismo recurso publicado; no aprueba fotos."""
import csv,json,os,re
from pathlib import Path
from urllib.parse import urlsplit,unquote
from collections import defaultdict,Counter
from decisiones_ia import records,identity_votes,exclusions
from io_entrenamiento import atomic_json
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset';STATE=ROOT/'nocturna-codex-20261204'
def key(row):
    for text in (row.get('descarga',''),row.get('fuente','')):
        try:
            u=urlsplit(text);host=u.hostname or '';p=unquote(u.path)
            if host.endswith('staticflickr.com'):
                m=re.search(r'/([0-9]+)_[^/]+\.[a-zA-Z]+$',p)
                if m:return 'flickr:'+m[1]
            if host.endswith('flickr.com'):
                m=re.search(r'/photos/[^/]+/([0-9]+)',p)
                if m:return 'flickr:'+m[1]
            if host in ('upload.wikimedia.org','thumb.wikimedia.org'):
                p=p.replace('/commons/thumb/','/commons/')
                parts=p.split('/')
                if parts[-1].startswith(tuple(str(n)+'px-' for n in (180,220,250,320,512,640,800,960,1024,1200,1280,1600,1920,2048))):p='/'.join(parts[:-1])
                elif re.match(r'\d+px-',parts[-1]):p='/'.join(parts[:-1])
                return 'commons:'+p
        except ValueError:pass
    return ''
def run():
    rows={r['sha256']:r for r in records(ROOT/'consolidado.csv')};human=identity_votes(ROOT)
    candidates=list(csv.DictReader((STATE/'auditoria-161.csv').open(encoding='utf-8-sig')))
    blocked={s for _,s in exclusions()};groups=defaultdict(set)
    for c in candidates:
        sha=c['sha256'];r=rows.get(sha,{})
        resource=key(r)
        if not resource:continue
        same={sha};other=[]
        for s in c['vecinos_sha'].split(';'):
            if not s:continue
            if key(rows.get(s,{}))==resource:same.add(s)
            else:other.append(s)
        if len(same)>1 and not other:groups[resource].update(same)
    output=[]
    for resource,shas in groups.items():
        votes=[s for s in shas if human.get((rows[s]['modelo'],s))=='correcto' and s not in blocked]
        output.append(dict(recurso=resource,sha=sorted(shas),humanas_positivas=votes,estado='mismo_recurso_publicado; elegir_original_unico_tras_integridad_y_documentos'))
    atomic_json(STATE/'duplicados-mismo-recurso.json',output)
    print(json.dumps(dict(grupos=len(output),sha=sum(len(x['sha']) for x in output),grupos_con_humana=sum(bool(x['humanas_positivas']) for x in output)),ensure_ascii=False))
if __name__=='__main__':run()
