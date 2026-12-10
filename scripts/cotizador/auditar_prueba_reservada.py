"""Verifica el holdout humano reservado contra train/val antes de la única evaluación."""
import hashlib,json,os,time
from pathlib import Path
from urllib.parse import unquote
from PIL import Image


def tokens(row):
    values=set(); source=unquote(row.get('fuente','')).rstrip('/').casefold(); author=row.get('autor','').strip().casefold().split(' from ',1)[0]
    if source: values.add(('source',source))
    if author: values.add(('author',author))
    if row.get('grupo'): values.add(('group',row['grupo']))
    return values


def main():
    repo=Path(__file__).resolve().parents[2]; base=repo/'docs/cotizador-dataset/prioritario-10-20261206-v5'
    root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'; state=root/'dataset-mision-10-20261207'
    split=json.loads((base/'splits.json').read_bytes()); reserve=json.loads((base/'prueba-independiente.json').read_bytes())['fotos']
    inventories={p:{r['sha256']:r for r in split[p]} for p in ('train','val','test')}
    result={'created':time.time(),'split_sha256':hashlib.sha256((base/'splits.json').read_bytes()).hexdigest(),
      'reserved_manifest_sha256':hashlib.sha256((base/'prueba-independiente.json').read_bytes()).hexdigest(),
      'n':len(reserve),'classes':{},'sha_overlap':{},'group_overlap':{},'phash_le4':{},'bad_file_sha':[],
      'human_verified_all':all(r.get('origen_revision')=='humana' and r.get('estado_etiqueta')=='verificada' for r in reserve)}
    for part in ('train','val','test'):
        old=list(inventories[part].values()); result['sha_overlap'][part]=sum(r['sha256'] in inventories[part] for r in reserve)
        oldtokens=set().union(*(tokens(r) for r in old)) if old else set()
        result['group_overlap'][part]=sum(bool(tokens(r)&oldtokens) for r in reserve)
        hashes=[]
        for r in old:
            try: hashes.append((int(r['phash'],16),r['sha256']))
            except (KeyError,ValueError): pass
        pairs=[]
        for r in reserve:
            try:
                ph=int(r['phash'],16)
                for other,sha in hashes:
                    if (ph^other).bit_count()<=4 and sha!=r['sha256']:
                        pairs.append({'reserved':r['sha256'],'neighbor':sha})
            except (KeyError,ValueError): pass
        result['phash_le4'][part]=pairs
    for r in reserve:
        result['classes'][r['modelo']]=result['classes'].get(r['modelo'],0)+1
        p=Path(r.get('path') or r['archivo'])
        try:
            with p.open('rb') as f: actual=hashlib.file_digest(f,'sha256').hexdigest()
            if actual!=r['sha256']: result['bad_file_sha'].append({'sha256':r['sha256'],'actual':actual})
            with Image.open(p) as im: im.verify()
        except Exception as e: result['bad_file_sha'].append({'sha256':r['sha256'],'error':type(e).__name__})
    result['disjoint_from_train_val']=not result['sha_overlap']['train'] and not result['sha_overlap']['val'] and not result['group_overlap']['train'] and not result['group_overlap']['val'] and not result['phash_le4']['train'] and not result['phash_le4']['val'] and not result['bad_file_sha']
    out=state/'prueba-reservada-auditoria.json'; temp=out.with_suffix('.tmp'); temp.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(temp,out)
    print(json.dumps({k:result[k] for k in ('n','classes','sha_overlap','group_overlap','phash_le4','bad_file_sha','human_verified_all','disjoint_from_train_val')},ensure_ascii=False))
    return 0 if result['disjoint_from_train_val'] else 2


if __name__=='__main__': raise SystemExit(main())
