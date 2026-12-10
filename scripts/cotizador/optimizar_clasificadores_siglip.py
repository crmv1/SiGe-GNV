"""Compara sondas ligeras sobre embeddings ya existentes; solo usa train/val."""
import argparse, hashlib, json, os, sqlite3, sys, time
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
from sklearn.calibration import CalibratedClassifierCV
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score, precision_score, recall_score
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler, normalize
from sklearn.svm import LinearSVC, SVC
from joblib import dump

from metricas_ligeras import UNKNOWN

ROOT = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
STATE = ROOT / 'dataset-mision-10-20261207'
ENGINES = {
    'siglip': ('google/siglip-base-patch16-224', '7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed', 768),
    'clip': ('laion/CLIP-ViT-B-32-laion2B-s34B-b79K', '1a25a446712ba5ee05982a381eed697ef9b435cf', 512),
}

def sha256(data):
    if isinstance(data, Path):
        h=hashlib.sha256()
        with data.open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
        return h.hexdigest()
    return hashlib.sha256(data).hexdigest()

def matrix(engine, rows):
    model, revision, width = ENGINES[engine]
    dbpath = ROOT / f'{engine}.sqlite'
    before = sha256(dbpath)
    wanted = {r['sha256'].lower(): r for r in rows}
    found = {}
    with sqlite3.connect(dbpath.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
        for key, blob in db.execute('SELECT key,vector FROM vectores'):
            try: rev, digest, stored_label = key.split(':', 2)
            except ValueError: continue
            if digest not in wanted or rev != revision: continue
            if len(blob) != width * 4: raise RuntimeError(f'Vector width inválido para {digest}')
            value = np.frombuffer(blob, dtype='<f4').copy()
            if not np.isfinite(value).all(): raise RuntimeError(f'NaN/Inf en embedding {digest}')
            if digest in found and not np.allclose(found[digest], value, rtol=0, atol=1e-4):
                raise RuntimeError(f'Embeddings conflictivos para {digest}')
            found[digest] = value
    if sha256(dbpath) != before: raise RuntimeError(f'{engine}.sqlite cambió durante lectura')
    missing = sorted(set(wanted) - set(found))
    if missing: raise RuntimeError(f'Faltan {len(missing)} embeddings {engine}; ejemplo SHA {missing[:3]}')
    arr = np.stack([found[r['sha256'].lower()] for r in rows]).astype(np.float32)
    return arr, {'database_sha256': before, 'model': model, 'revision': revision,
                 'width': width, 'rows': len(rows), 'sha_order_sha256': sha256('\n'.join(r['sha256'] for r in rows).encode())}

def validate_split(d):
    labels=d['labels']; tr=d['train']; va=d['val']
    if len(set(r['sha256'] for r in tr+va)) != len(tr)+len(va): raise RuntimeError('SHA duplicado en train/val')
    for field in ('grupo','path'):
        a={str(r.get(field) or '').casefold() for r in tr if r.get(field)}
        b={str(r.get(field) or '').casefold() for r in va if r.get(field)}
        if a&b: raise RuntimeError(f'Fuga de {field} train/val')
    for r in va:
        if r.get('estado_etiqueta') in ('provisional_ia','alta_confianza_ia') or r.get('origen_revision')=='ia_solo_train':
            raise RuntimeError('Validación contiene etiqueta IA-only')
    if set(r['modelo'] for r in tr) != set(labels): raise RuntimeError('Clases incompletas en train')

def metrics(model, X, y, labels):
    probs=np.asarray(model.predict_proba(X),dtype=np.float64)
    classes=list(model.classes_)
    full=np.zeros((len(y),len(labels)),dtype=np.float64)
    for ix,label in enumerate(classes):
        # sklearn estimators are trained with integer label indexes; the
        # prototype probe exposes canonical text labels directly.
        column=int(label) if isinstance(label,(int,np.integer)) else labels.index(label)
        full[:,column]=probs[:,ix]
    pred=np.asarray(labels)[full.argmax(1)]; truth=np.asarray(labels)[y]
    acc=float(accuracy_score(truth,pred)); macro=float(f1_score(truth,pred,labels=labels,average='macro',zero_division=0))
    unknown=labels.index(UNKNOWN); rank=np.sort(full,axis=1); accepted_candidates=[]
    for threshold in np.arange(.30,.991,.01):
        for margin in (.02,.05,.08,.12,.16,.20,.25,.30,.40):
            mask=(rank[:,-1]>=threshold)&((rank[:,-1]-rank[:,-2])>=margin)&(full.argmax(1)!=unknown)
            if mask.any():
                prec=float((pred[mask]==truth[mask]).mean()); far=float(mask[y==unknown].mean()) if (y==unknown).any() else 0
                if prec>=.95 and far<=.05: accepted_candidates.append((int(mask.sum()),float(threshold),float(margin),prec,far))
    gate=max(accepted_candidates,default=(0,None,None,None,None))
    cm=confusion_matrix(truth,pred,labels=labels).tolist()
    return {'accuracy':acc,'macro_f1':macro,'per_class':{
        lab:{'precision':float(precision_score(truth==lab,pred==lab,zero_division=0)),
             'recall':float(recall_score(truth==lab,pred==lab,zero_division=0)),
             'support':int((truth==lab).sum())} for lab in labels},
        'confusion_matrix':{'labels':labels,'counts':cm},
        'coverage':gate[0]/len(y),'accepted_count':gate[0],'accepted_precision':gate[3],
        'unknown_false_accept_rate':gate[4],'threshold':gate[1],'margin':gate[2],
        'selection_rule':'max coverage at accepted precision >= .95 and unknown FAR <= .05; threshold selected on val'}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config',type=Path)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('--output-dir',type=Path,
        help='Directorio versionado para el candidato; nunca sustituye otro checkpoint.')
    args=parser.parse_args()
    cfg=json.loads(args.config.read_bytes()); dataset=args.dataset.resolve()
    out=(args.output_dir.resolve() if args.output_dir else STATE/'siglip-classifiers-v8')
    if (out/'summary.json').exists() or (out/'best-validation-candidate.joblib').exists():
        raise FileExistsError(f'El directorio ya contiene un candidato y no se sobrescribe: {out}')
    splitpath=dataset/'splits.json'; raw=splitpath.read_bytes(); data=json.loads(raw); validate_split(data)
    labels=data['labels']; tr=data['train']; va=data['val']
    y=np.asarray([labels.index(r['modelo']) for r in tr],dtype=np.int64)
    vy=np.asarray([labels.index(r['modelo']) for r in va],dtype=np.int64)
    start=time.perf_counter(); sx,sa=matrix('siglip',tr); sv,sva=matrix('siglip',va)
    X=np.concatenate([sx,sv]); Y=np.concatenate([y,vy]); n=len(y); xv=X[n:]
    reports=[]; out.mkdir(parents=True,exist_ok=True)
    models=[]
    # Logistic regression and margin classifiers; all fitting is CPU-side on cached vectors.
    for c in (.03,.1,.3,1.0,3.0):
        models.append((f'siglip_logreg_c{c}',make_pipeline(StandardScaler(),LogisticRegression(C=c,class_weight='balanced',max_iter=700,solver='lbfgs',random_state=42))))
    for c in (.03,.1,.3,1.0):
        base=make_pipeline(StandardScaler(),LinearSVC(C=c,class_weight='balanced',random_state=42,dual='auto',max_iter=4000))
        models.append((f'siglip_linearsvc_c{c}',CalibratedClassifierCV(base,cv=3,method='sigmoid',n_jobs=1)))
    for c in (.1,1.0,3.0):
        models.append((f'siglip_rbf_svc_c{c}',SVC(C=c,kernel='rbf',class_weight='balanced',probability=True,random_state=42,cache_size=256)))
    for alpha in (.001,.01):
        models.append((f'siglip_mlp_a{alpha}',make_pipeline(StandardScaler(),MLPClassifier(hidden_layer_sizes=(256,),alpha=alpha,learning_rate_init=.0005,max_iter=180,early_stopping=True,n_iter_no_change=12,validation_fraction=.12,batch_size=128,random_state=42))))
    for name,model in models:
        model.fit(sx,y); m=metrics(model,sv,vy,labels); reports.append({'name':name,'family':name.split('_')[1],'metrics':m})
        print(json.dumps({'candidate':name,'val_accuracy':m['accuracy'],'val_macro_f1':m['macro_f1'],'val_coverage':m['coverage']},ensure_ascii=False),flush=True)
    # Cosine class prototypes, with temperature and prior-bias selection on validation only.
    train_norm=normalize(sx); val_norm=normalize(sv); prototypes=[]
    for i in range(len(labels)):
        if not np.any(y==i): raise RuntimeError(f'Clase sin ejemplos: {labels[i]}')
        prototypes.append(normalize(train_norm[y==i].mean(0,keepdims=True))[0])
    proto=np.stack(prototypes); sim=val_norm@proto.T
    class_counts=np.bincount(y,minlength=len(labels)).astype(np.float64)
    for temp in (.02,.04,.07,.10,.15,.22):
        for bias in (0.0,.25,.5):
            logits=sim/temp - bias*np.log(class_counts/class_counts.sum())[None,:]
            class Proto:
                classes_=np.asarray(labels)
                def predict_proba(self, x):
                    z=(normalize(x)@proto.T)/temp-bias*np.log(class_counts/class_counts.sum())[None,:]
                    z-=z.max(1,keepdims=True); e=np.exp(z); return e/e.sum(1,keepdims=True)
            pm=Proto(); m=metrics(pm,sv,vy,labels)
            reports.append({'name':f'siglip_prototype_t{temp}_b{bias}','family':'prototype','metrics':m})
    # Fused, normalized SigLIP+CLIP embeddings; vectors stay on CPU and are read sequentially.
    cx,ca=matrix('clip',tr); cv,cva=matrix('clip',va)
    fx=np.concatenate([normalize(sx),normalize(cx)],axis=1).astype(np.float32)
    fv=np.concatenate([normalize(sv),normalize(cv)],axis=1).astype(np.float32)
    for c in (.1,.3,1.0):
        model=make_pipeline(StandardScaler(),LogisticRegression(C=c,class_weight='balanced',max_iter=700,random_state=42))
        model.fit(fx,y); m=metrics(model,fv,vy,labels); name=f'siglip_clip_fusion_logreg_c{c}'
        reports.append({'name':name,'family':'fusion','metrics':m}); print(json.dumps({'candidate':name,'val_accuracy':m['accuracy'],'val_macro_f1':m['macro_f1'],'val_coverage':m['coverage']},ensure_ascii=False),flush=True)
    # Select by validation macro F1, then global accuracy, then accepted coverage.
    selected=max(reports,key=lambda r:(r['metrics']['macro_f1'],r['metrics']['accuracy'],r['metrics']['coverage']))
    selname=selected['name']; fused=selname.startswith('siglip_clip_')
    if selname.startswith('siglip_prototype_'):
        bits=selname.split('_'); temp=float(bits[2][1:]); bias=float(bits[3][1:])
        fitted={'kind':'cosine_prototype','prototypes':proto.astype(np.float32),'temperature':temp,'prior_bias':bias,
                'class_counts':class_counts,'labels':labels,'threshold':selected['metrics']['threshold'],
                'margin':selected['metrics']['margin'],'identity':{'dataset_split_sha256':sha256(raw),'siglip':sa}}
    else:
        selected_model=next(m for n,m in models if n==selname) if not fused else None
        if fused:
            c=float(selname.rsplit('c',1)[1]); selected_model=make_pipeline(StandardScaler(),LogisticRegression(C=c,class_weight='balanced',max_iter=700,random_state=42)).fit(fx,y)
            fitted={'kind':'sklearn_pipeline','model':selected_model,'feature_order':['siglip','clip'],'labels':labels,
                    'threshold':selected['metrics']['threshold'],'margin':selected['metrics']['margin'],
                    'identity':{'dataset_split_sha256':sha256(raw),'siglip':sa,'clip':ca}}
        else:
            selected_model.fit(sx,y)
            fitted={'kind':'sklearn_pipeline','model':selected_model,'feature_order':['siglip'],'labels':labels,
                    'threshold':selected['metrics']['threshold'],'margin':selected['metrics']['margin'],
                    'identity':{'dataset_split_sha256':sha256(raw),'siglip':sa}}
    artifact=out/'best-validation-candidate.joblib'; dump(fitted,artifact,compress=3)
    summary={'created':datetime.now().astimezone().isoformat(),'dataset':str(dataset),'split_sha256':sha256(raw),
        'train_rows':len(tr),'val_rows':len(va),'test_read':False,'models_compared':len(reports),
        'embedding_audits':{'siglip_train':sa,'siglip_val':sva,'clip_train':ca,'clip_val':cva},
        'priority_classes':['Nissan Sunny','Mazda Familia','Suzuki Alto','Toyota Corolla'],
        'selected_by':'validation_macro_f1_then_accuracy_then_coverage','selected':selected,
        'baseline_v5_siglip_class_weights_metrics':str(STATE/'embeddings'/'siglip-class_weights'/'metrics.json'),
        'candidates':reports,'artifact':str(artifact),'artifact_sha256':sha256(artifact.read_bytes()),
        'runtime_seconds':time.perf_counter()-start,'test_accessed':False,'published':False}
    temp=out/'summary.json.tmp'; temp.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(temp,out/'summary.json')
    print(json.dumps({'status':'complete','selected':selname,'metrics':selected['metrics'],'artifact':str(artifact),'test_read':False},ensure_ascii=False),flush=True)

if __name__=='__main__': main()
