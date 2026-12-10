"""Prueba geometría coseno sobre embeddings SigLIP congelados; validation-only."""
import argparse, hashlib, json, os, time
from pathlib import Path

import numpy as np
from joblib import dump
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import KNeighborsClassifier
from sklearn.preprocessing import normalize
from sklearn.svm import SVC

from optimizar_clasificadores_siglip import matrix, metrics, validate_split


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('dataset',type=Path)
    p.add_argument('--output-dir',type=Path,required=True)
    a=p.parse_args(); out=a.output_dir.resolve()
    if (out/'summary.json').exists() or (out/'best-validation-candidate.joblib').exists():
        raise FileExistsError(f'No se sobrescribe un experimento previo: {out}')
    split=a.dataset/'splits.json'; raw=split.read_bytes(); data=json.loads(raw); validate_split(data)
    labels=data['labels']; train=data['train']; val=data['val']
    y=np.asarray([labels.index(r['modelo']) for r in train],dtype=np.int64)
    vy=np.asarray([labels.index(r['modelo']) for r in val],dtype=np.int64)
    x,audit=matrix('siglip',train); xv,val_audit=matrix('siglip',val)
    xn=normalize(x); xvn=normalize(xv); reports=[]; models=[]; start=time.perf_counter()
    candidates=[]
    for c in (0.3,1.0,3.0,10.0): candidates.append((f'cosine_linear_svc_c{c:g}',SVC(C=c,kernel='linear',class_weight=None,probability=True,random_state=42,cache_size=256)))
    for c in (0.3,1.0,3.0,10.0): candidates.append((f'cosine_rbf_svc_c{c:g}',SVC(C=c,kernel='rbf',gamma='scale',class_weight=None,probability=True,random_state=42,cache_size=256)))
    for c in (0.3,1.0,3.0): candidates.append((f'cosine_logreg_c{c:g}',LogisticRegression(C=c,class_weight=None,max_iter=1000,solver='lbfgs',random_state=42)))
    for k in (1,3,5,9):
        for weights in ('uniform','distance'):
            candidates.append((f'cosine_knn_k{k}_{weights}',KNeighborsClassifier(n_neighbors=k,weights=weights,metric='cosine',algorithm='brute',n_jobs=1)))
    for name,model in candidates:
        model.fit(xn,y); result=metrics(model,xvn,vy,labels)
        reports.append({'name':name,'metrics':result}); models.append((name,model))
        print(json.dumps({'candidate':name,'val_accuracy':result['accuracy'],'val_macro_f1':result['macro_f1'],
            'val_coverage':result['coverage'],'val_accepted_precision':result['accepted_precision'],
            'val_unknown_far':result['unknown_false_accept_rate']},ensure_ascii=False),flush=True)
    selected=max(reports,key=lambda row:(row['metrics']['macro_f1'],row['metrics']['accuracy'],row['metrics']['coverage']))
    fitted=next(m for n,m in models if n==selected['name'])
    out.mkdir(parents=True,exist_ok=True); artifact=out/'best-validation-candidate.joblib'
    bundle={'kind':'sklearn_pipeline','model':fitted,'feature_order':['siglip'],'labels':labels,
        'threshold':selected['metrics']['threshold'],'margin':selected['metrics']['margin'],
        'normalize_siglip_features':True,'identity':{'dataset_split_sha256':hashlib.sha256(raw).hexdigest(),'siglip':audit}}
    dump(bundle,artifact,compress=3)
    summary={'created':time.time(),'dataset':str(a.dataset.resolve()),'split_sha256':hashlib.sha256(raw).hexdigest(),
        'train_rows':len(train),'val_rows':len(val),'test_read':False,'published':False,
        'hypothesis':'The per-dimension StandardScaler may distort SigLIP semantic cosine geometry; compare cosine SVM, logistic and KNN without class weights.',
        'embedding_audit_train':audit,'embedding_audit_val':val_audit,'selected':selected,'candidates':reports,
        'artifact':str(artifact),'artifact_sha256':hashlib.sha256(artifact.read_bytes()).hexdigest(),
        'runtime_seconds':time.perf_counter()-start}
    tmp=out/'summary.json.tmp'; tmp.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf8'); os.replace(tmp,out/'summary.json')
    print(json.dumps({'status':'complete','selected':selected['name'],'metrics':selected['metrics'],
        'test_read':False,'published':False},ensure_ascii=False),flush=True)


if __name__=='__main__': main()
