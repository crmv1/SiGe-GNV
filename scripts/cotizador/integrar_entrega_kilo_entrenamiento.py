"""Audita la entrega Kilo por SHA y crea un corte train-only sin tocar votos."""
import csv
import hashlib
import json
import os
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote

from PIL import Image
from openverse_flickr import license_matches


MODELS = {'Toyota Hiace', 'Toyota Vitz', 'Suzuki Alto', 'Mazda Familia'}
AUTHORIZED = 'identidad_validada_procedencia_autorizada'


def file_sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda: f.read(1024*1024), b''):
            h.update(b)
    return h.hexdigest()


def tokens(row):
    source = unquote(row.get('fuente', '')).rstrip('/').casefold()
    author = row.get('autor', '').strip().casefold().split(' from ', 1)[0]
    values = [(0, source)] if source else []
    if author:
        bucket = ('coleccion:' + row.get('modelo', '')) if 'data.mendeley.com/' in source else 'autor:' + author
        values.append((1, bucket))
    for key, kind in (('grupo', 2), ('grupo_fisico', 3)):
        if row.get(key): values.append((kind, row[key]))
    return set(values)


def main():
    repo = Path(__file__).resolve().parents[2]
    root = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
    source_dir = repo / 'docs/cotizador-dataset/prioritario-10-20261206-v5'
    out = repo / 'docs/cotizador-dataset/prioritario-10-20261207-v6'
    out.mkdir(parents=True, exist_ok=True)
    delivery = json.loads((root/'entrega-kilo-codex-20261206.json').read_bytes())
    split = json.loads((source_dir/'splits.json').read_bytes())
    rows = {}
    with (root/'consolidado.csv').open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            sha = row.get('sha256','').lower()
            if len(sha) == 64: rows.setdefault(sha, row)
    old_sha = {r['sha256'] for part in ('train','val','test') for r in split[part]}
    old_ph = []
    split_raw = {r['sha256']:r for part in ('train','val','test') for r in split[part]}
    for sha, r in split_raw.items():
        try: old_ph.append((sha, int(r['phash'],16), r['modelo'], next(p for p in ('train','val','test') if r in split[p])))
        except (KeyError,ValueError): pass
    holdout_tokens = set()
    for part in ('val','test'):
        for r in split[part]:
            raw = rows.get(r['sha256'], r)
            holdout_tokens |= tokens(raw)
    human = defaultdict(list)
    with sqlite3.connect('file:'+str(root/'decisiones.sqlite')+'?mode=ro',uri=True,timeout=30) as db:
        for model, sha, decision in db.execute('SELECT modelo,sha,decision FROM identidad_revision'):
            human[sha].append((model,decision))
        for model, sha, decision in db.execute('SELECT modelo,sha,decision FROM identidad_calibracion'):
            human[sha].append((model,decision))
    entries=[]
    for model, info in delivery['por_modelo'].items():
        if model not in MODELS: continue
        for item in info.get('shas',[]):
            sha=item.get('sha256','').lower()
            row=rows.get(sha)
            reasons=[]
            if item.get('certificada') is not True or item.get('estado') != AUTHORIZED:
                reasons.append('sin_autorizacion_kilo_explicita')
            if sha in old_sha: reasons.append('ya_en_v5')
            if not row: reasons.append('sha_no_en_consolidado')
            else:
                if row.get('modelo') != model: reasons.append('clase_no_coincide')
                path=Path(row.get('archivo',''))
                if not path.is_file(): reasons.append('archivo_ausente')
                else:
                    try:
                        if file_sha(path)!=sha: reasons.append('sha_archivo_no_coincide')
                        with Image.open(path) as im:
                            if min(im.size)<224: reasons.append('resolucion_menor_224')
                            im.verify()
                    except (OSError,ValueError,Image.DecompressionBombError): reasons.append('imagen_invalida')
                if not row.get('autor','').strip() or not row.get('fuente','').startswith('https://'):
                    reasons.append('atribucion_o_fuente_incompleta')
                if not license_matches(row.get('licencia',''),row.get('licencia_url','')):
                    reasons.append('licencia_no_verificable')
                try: int(row.get('phash',''),16)
                except ValueError: reasons.append('phash_ausente')
                if any(d.casefold() not in ('correcto','aceptado') or m!=model for m,d in human.get(sha,[])):
                    reasons.append('decision_humana_conflictiva')
                if tokens(row) & holdout_tokens: reasons.append('grupo_fuente_autor_en_val_test')
            entries.append({'sha256':sha,'modelo':model,'certificada':item.get('certificada'),
                            'estado_kilo':item.get('estado'),'row':row,'reasons':reasons})
    base=[e for e in entries if not e['reasons']]
    # Retain the existing v5 representative whenever pHash distance <=4.
    candidates=[]
    for e in base:
        ph=int(e['row']['phash'],16)
        near=[s for s,h,m,p in old_ph if (ph^h).bit_count()<=4]
        if near:
            e['reasons'].append('phash_cercano_a_v5:'+','.join(near[:8]))
        else: candidates.append(e)
    # Among same-delivery neighbors, keep the highest-resolution original.
    parent={e['sha256']:e['sha256'] for e in candidates}
    def find(x):
        if parent[x]!=x: parent[x]=find(parent[x])
        return parent[x]
    def join(a,b):
        a,b=find(a),find(b)
        if a!=b: parent[max(a,b)]=min(a,b)
    for i,a in enumerate(candidates):
        pa=int(a['row']['phash'],16)
        for b in candidates[i+1:]:
            if (pa^int(b['row']['phash'],16)).bit_count()<=4: join(a['sha256'],b['sha256'])
    groups=defaultdict(list)
    for e in candidates: groups[find(e['sha256'])].append(e)
    keep=[]
    for group in groups.values():
        def quality(e):
            with Image.open(e['row']['archivo']) as im: area=im.width*im.height
            return (area, bool(e['row'].get('autor')), bool(e['row'].get('licencia_url')), e['sha256'])
        winner=max(group,key=quality); keep.append(winner)
        for e in group:
            if e is not winner: e['reasons'].append('phash_duplicado_kilo_mejor_original='+winner['sha256'])
    for e in keep:
        raw=e['row']; row=dict(raw)
        row.update(path=raw['archivo'],estado_etiqueta='kilo_certificada',origen_revision='kilo',
                   grupo='kilo:'+hashlib.sha256('|'.join(sorted(map(str,tokens(raw)))).encode()).hexdigest())
        split['train'].append(row)
    split['kilo_evidence']={'delivery_sha256':file_sha(root/'entrega-kilo-codex-20261206.json'),
                            'added_train_sha256':[e['sha256'] for e in keep],
                            'holdout_unchanged':True,'test_used_for_tuning':False}
    split_path=out/'splits.json'; split_path.write_text(json.dumps(split,ensure_ascii=False,indent=2),encoding='utf-8')
    by_model={}
    for model in sorted(MODELS):
        by_model[model]={'delivery_entries':sum(e['modelo']==model for e in entries),
            'explicitly_authorized':sum(e['modelo']==model and e['certificada'] is True and e['estado_kilo']==AUTHORIZED for e in entries),
            'added_train':sum(e['modelo']==model for e in keep),
            'new_train_total':sum(r['modelo']==model for r in split['train']),
            'val':sum(r['modelo']==model for r in split['val']), 'test':sum(r['modelo']==model for r in split['test'])}
    counts=Counter(reason.split(':',1)[0] for e in entries for reason in e['reasons'])
    report={'created':time.time(),'source_dataset':'prioritario-10-20261206-v5','source_splits_sha256':hashlib.sha256((source_dir/'splits.json').read_bytes()).hexdigest(),
        'delivery':str(root/'entrega-kilo-codex-20261206.json'),'delivery_sha256':file_sha(root/'entrega-kilo-codex-20261206.json'),
        'entries':len(entries),'unique_sha':len({e['sha256'] for e in entries}),'added_train_unique_sha':len(keep),
        'reasons':dict(counts),'by_model':by_model,'by_sha':[{'sha256':e['sha256'],'modelo':e['modelo'],'estado_kilo':e['estado_kilo'],'certificada':e['certificada'],'added_to_train':e in keep,'reasons':e['reasons']} for e in entries],
        'split_sha256':hashlib.sha256(split_path.read_bytes()).hexdigest(),'val_test_unchanged':all(split[p]==json.loads((source_dir/'splits.json').read_bytes())[p] for p in ('val','test')),
        'human_decisions_modified':False,'test_evaluated':False,'notes':['Train-only: no Kilo row enters val/test.','Candidates with missing year metadata are not assigned an invented year; the eligible label is model identity within the defined vehicle class.','New delivery pHash neighbors are collapsed to the highest-resolution documented original; prior v5 representatives are preserved.']}
    (out/'auditoria-kilo-sha.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:report[k] for k in ('entries','unique_sha','added_train_unique_sha','reasons','by_model','split_sha256','val_test_unchanged')},ensure_ascii=False))


if __name__=='__main__': main()
