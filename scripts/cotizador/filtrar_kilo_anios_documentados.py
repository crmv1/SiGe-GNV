"""Crea corte Kilo más estricto por año explícito, sin tocar decisiones ni v5/v6."""
import csv,hashlib,json,os,re,sqlite3,time
from pathlib import Path


MODEL_RANGE={'Suzuki Alto':(1980,2026),'Mazda Familia':(1980,2003),
             'Toyota Hiace':(1980,2026),'Toyota Vitz':(1999,2020)}
MODEL_TERMS={'Suzuki Alto':('suzuki alto','suzuki_alto','alto_'),
             'Mazda Familia':('mazda familia','mazda_familia','familia '),
             'Toyota Hiace':('toyota hiace','toyota_hiace','hiace '),
             'Toyota Vitz':('toyota vitz','toyota_vitz','vitz ')}


def main():
    repo=Path(__file__).resolve().parents[2]; root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    v5=repo/'docs/cotizador-dataset/prioritario-10-20261206-v5'; v6=repo/'docs/cotizador-dataset/prioritario-10-20261207-v6'
    out=repo/'docs/cotizador-dataset/prioritario-10-20261207-v7'; out.mkdir(parents=True,exist_ok=True)
    old=json.loads((v5/'splits.json').read_bytes()); broad=json.loads((v6/'splits.json').read_bytes())
    candidates=set(broad.get('kilo_evidence',{}).get('added_train_sha256',[])); broad_rows={r['sha256']:r for r in broad['train'] if r['sha256'] in candidates}
    inventory={}
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as f:
        for row in csv.DictReader(f): inventory.setdefault(row.get('sha256',''),row)
    reasons={}; year_provenance={}; eligible=[]
    with sqlite3.connect((root/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True,timeout=20) as db:
        for sha in sorted(candidates):
            row=inventory.get(sha); model=(row or {}).get('modelo','')
            record=db.execute('SELECT evidence FROM expedientes WHERE sha=?',(sha,)).fetchone()
            evidence=json.loads(record[0]) if record else {}
            texts=[]
            archived=evidence.get('metadatos_archivados',[])
            if isinstance(archived,list):
                for item in archived:
                    if isinstance(item,dict):
                        for key in ('carpeta_origen','titulo','filename_origen'):
                            value=str(item.get(key,'')).strip()
                            if value: texts.append((key,value))
            title=str((row or {}).get('titulo','')).strip()
            if title: texts.append(('titulo_consolidado',title))
            # Never parse absolute storage paths, URLs, download dates, or retrieval timestamps as vehicle years.
            year=None; source=None
            for key,value in texts:
                if not any(term in value.casefold() for term in MODEL_TERMS.get(model,())):
                    continue
                match=re.search(r'(?<!\d)(?:19|20)\d{2}(?!\d)',value)
                if match:
                    y=int(match.group(0))
                    lo,hi=MODEL_RANGE.get(model,(1980,2026))
                    year,source=y,{'campo':key,'texto':value,'rango_modelo':[lo,hi]}
                    break
            if not row or sha not in broad_rows:
                status='no_en_corte_kilo_validado'
            elif year is None:
                status='anio_vehiculo_no_documentado'
            else:
                lo,hi=MODEL_RANGE.get(model,(1980,2026))
                status='anios_documentados_elegibles' if lo<=year<=hi else 'anio_fuera_rango_real_modelo'
            reasons[sha]={'modelo':model,'year':year,'status':status,'evidence':source}
            if status=='anios_documentados_elegibles': eligible.append(sha)
    split=json.loads(json.dumps(old)); additions=[]
    for sha in eligible:
        row=dict(broad_rows[sha]); evidence=reasons[sha]
        row['anio']=evidence['year']; row['anio_estado']='fuente_original_verificada'; row['fuente_anio']=evidence['evidence']
        row['estado_etiqueta']='kilo_certificada_anio_documentado'; row['origen_revision']='kilo'
        split['train'].append(row); additions.append(sha)
    delivery_sha=broad.get('kilo_evidence',{}).get('delivery_sha256')
    split['kilo_evidence']={'delivery_sha256':delivery_sha,'validated_identity_candidates':len(candidates),
      'year_documented_train_sha256':additions,'val_test_unchanged':True,'test_used_for_tuning':False}
    splitfile=out/'splits.json'; splitfile.write_text(json.dumps(split,ensure_ascii=False,indent=2),encoding='utf-8')
    counts={}
    for model in sorted(MODEL_RANGE):
        counts[model]={'validated_identity_candidates':sum(v['modelo']==model for v in reasons.values()),
          'year_documented_train_added':sum(reasons[s]['modelo']==model for s in additions),
          'train':sum(r['modelo']==model for r in split['train']),'val':sum(r['modelo']==model for r in split['val']),
          'test':sum(r['modelo']==model for r in split['test'])}
    report={'created':time.time(),'source_v5_split_sha256':hashlib.sha256((v5/'splits.json').read_bytes()).hexdigest(),
      'source_v6_kilo_audit_sha256':hashlib.sha256((v6/'auditoria-kilo-sha.json').read_bytes()).hexdigest(),
      'added_train_count':len(additions),'year_missing_count':sum(x['status']=='anio_vehiculo_no_documentado' for x in reasons.values()),
      'out_of_model_range_count':sum(x['status']=='anio_fuera_rango_real_modelo' for x in reasons.values()),
      'eligible_by_model':counts,'sha_results':reasons,'added_sha256':additions,
      'val_test_unchanged':all(split[p]==old[p] for p in ('val','test')),'decisions_modified':False,
      'absolute_paths_or_retrieval_dates_used_as_vehicle_year':False,'split_sha256':hashlib.sha256(splitfile.read_bytes()).hexdigest(),
      'note':'Only year values found in archived original folder/title or original title are used; retrieval timestamp and storage path are excluded.'}
    (out/'auditoria-kilo-anios.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:report[k] for k in ('added_train_count','year_missing_count','out_of_model_range_count','eligible_by_model','val_test_unchanged','split_sha256')},ensure_ascii=False))


if __name__=='__main__': main()
