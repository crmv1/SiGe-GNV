"""Sweep controlado de pesos de clase SigLIP sobre embeddings congelados; solo train/val."""
import argparse, hashlib, json, os, time
from pathlib import Path

import numpy as np
from joblib import dump
from sklearn.svm import SVC

from optimizar_clasificadores_siglip import matrix, metrics, validate_split


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args()
    output=args.output_dir.resolve()
    if (output/'summary.json').exists() or (output/'best-validation-candidate.joblib').exists():
        raise FileExistsError(f'No se sobrescribe un experimento existente: {output}')
    split_path=args.dataset/'splits.json'; raw=split_path.read_bytes(); data=json.loads(raw); validate_split(data)
    labels=data['labels']; train=data['train']; val=data['val']
    y=np.asarray([labels.index(r['modelo']) for r in train],dtype=np.int64)
    vy=np.asarray([labels.index(r['modelo']) for r in val],dtype=np.int64)
    x,audit=matrix('siglip',train); xv,val_audit=matrix('siglip',val)
    counts=np.bincount(y,minlength=len(labels)); total=len(y); k=len(labels)
    reports=[]; models=[]; started=time.perf_counter()
    for alpha in (0.0,0.5,0.75,1.0):
        raw_weights=(total/(k*counts.astype(np.float64)))**alpha
        raw_weights/=raw_weights.mean()
        weight_map={i:float(raw_weights[i]) for i in range(k)}
        for c in (0.3,1.0,3.0):
            model=SVC(C=c,kernel='rbf',class_weight=weight_map,probability=True,random_state=42,cache_size=256)
            model.fit(x,y)
            result=metrics(model,xv,vy,labels)
            name=f'siglip_rbf_weights_a{alpha:g}_c{c:g}'
            reports.append({'name':name,'alpha':alpha,'C':c,'class_weight':weight_map,'metrics':result})
            models.append((name,model))
            print(json.dumps({'candidate':name,'val_accuracy':result['accuracy'],'val_macro_f1':result['macro_f1'],
                'val_coverage':result['coverage'],'val_accepted_precision':result['accepted_precision'],
                'val_unknown_far':result['unknown_false_accept_rate']},ensure_ascii=False),flush=True)
    selected=max(reports,key=lambda row:(row['metrics']['macro_f1'],row['metrics']['accuracy'],row['metrics']['coverage']))
    fitted=next(model for name,model in models if name==selected['name'])
    output.mkdir(parents=True,exist_ok=True)
    artifact=output/'best-validation-candidate.joblib'
    bundle={'kind':'sklearn_pipeline','model':fitted,'feature_order':['siglip'],'labels':labels,
        'threshold':selected['metrics']['threshold'],'margin':selected['metrics']['margin'],
        'identity':{'dataset_split_sha256':hashlib.sha256(raw).hexdigest(),'siglip':audit}}
    dump(bundle,artifact,compress=3)
    summary={'created':time.time(),'dataset':str(args.dataset.resolve()),'split_sha256':hashlib.sha256(raw).hexdigest(),
        'train_rows':len(train),'val_rows':len(val),'test_read':False,'published':False,
        'hypothesis':'Balanced inverse-frequency weights overemphasize rare Alto/Familia/Sunny against unknown; compare exponent alpha in [0,.5,.75,1].',
        'train_counts':{labels[i]:int(counts[i]) for i in range(k)},'embedding_audit_train':audit,'embedding_audit_val':val_audit,
        'selected':selected,'candidates':reports,'artifact':str(artifact),
        'artifact_sha256':hashlib.sha256(artifact.read_bytes()).hexdigest(),'runtime_seconds':time.perf_counter()-started}
    temp=output/'summary.json.tmp'; temp.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8'); os.replace(temp,output/'summary.json')
    print(json.dumps({'status':'complete','selected':selected['name'],'metrics':selected['metrics'],
        'test_read':False,'published':False},ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
