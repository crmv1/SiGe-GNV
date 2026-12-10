"""Evalúa una sonda ya congelada en el test; jamás calibra ni selecciona con test."""
import hashlib, json, os, sys
from datetime import datetime
from pathlib import Path

import numpy as np
from joblib import load
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score, precision_score, recall_score
from sklearn.preprocessing import normalize

from optimizar_clasificadores_siglip import matrix
from metricas_ligeras import UNKNOWN

def main():
    if len(sys.argv)!=2: raise SystemExit('Uso: evaluar_siglip_test_una_vez.py DATASET_V8B')
    dataset=Path(sys.argv[1]).resolve(); raw=(dataset/'splits.json').read_bytes(); split_hash=hashlib.sha256(raw).hexdigest(); d=json.loads(raw)
    labels=d['labels']; test=d['test']; state=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'/'dataset-mision-10-20261207'
    out=state/'siglip-classifiers-v8'; artifact=out/'best-validation-candidate.joblib'; bundle=load(artifact)
    if bundle.get('identity',{}).get('dataset_split_sha256')!=split_hash: raise RuntimeError('El artefacto no corresponde al split que se pretende evaluar')
    if any(r.get('estado_etiqueta') in ('provisional_ia','alta_confianza_ia') or r.get('origen_revision')=='ia_solo_train' for r in test):
        raise RuntimeError('El test contiene etiqueta IA-only; no evaluar')
    X,audit=matrix('siglip',test); truth=np.asarray([labels.index(r['modelo']) for r in test],dtype=np.int64)
    if bundle['kind']=='cosine_prototype':
        logits=(normalize(X)@bundle['prototypes'].T)/bundle['temperature']-bundle['prior_bias']*np.log(bundle['class_counts']/bundle['class_counts'].sum())[None,:]
        logits-=logits.max(axis=1,keepdims=True); p=np.exp(logits); probs=p/p.sum(axis=1,keepdims=True)
    else:
        features=X
        if bundle.get('feature_order')==['siglip','clip']:
            C,ca=matrix('clip',test); features=np.concatenate([normalize(X),normalize(C)],axis=1).astype(np.float32)
            audit={'siglip':audit,'clip':ca}
        estimator=bundle['model']; local=estimator.predict_proba(features); probs=np.zeros((len(test),len(labels)),dtype=np.float64)
        for i,class_id in enumerate(estimator.classes_): probs[:,int(class_id)]=local[:,i]
    pred=probs.argmax(1); unknown=labels.index(UNKNOWN); ordered=np.sort(probs,axis=1)
    threshold=bundle.get('threshold'); margin=bundle.get('margin')
    accept=(ordered[:,-1]>=threshold)&((ordered[:,-1]-ordered[:,-2])>=margin)&(pred!=unknown) if threshold is not None and margin is not None else np.zeros(len(test),bool)
    y=np.asarray(labels)[truth]; yhat=np.asarray(labels)[pred]
    detail={lab:{'precision':float(precision_score(y==lab,yhat==lab,zero_division=0)),
                 'recall':float(recall_score(y==lab,yhat==lab,zero_division=0)),
                 'f1':float(f1_score(y==lab,yhat==lab,zero_division=0)),
                 'support':int((y==lab).sum())} for lab in labels}
    selected=json.loads((out/'summary.json').read_bytes())['selected']['name']
    result={'created':datetime.now().astimezone().isoformat(),'dataset':str(dataset),'split_sha256':split_hash,
        'partition':'test','samples':len(test),'test_used_for_selection_or_calibration':False,
        'candidate':selected,
        'accuracy':float(accuracy_score(y,yhat)),'macro_f1':float(f1_score(y,yhat,labels=labels,average='macro',zero_division=0)),
        'per_class':detail,'confusion_matrix':{'labels':labels,'counts':confusion_matrix(y,yhat,labels=labels).tolist()},
        'coverage':float(accept.mean()),'accepted_count':int(accept.sum()),
        'accepted_precision':float((yhat[accept]==y[accept]).mean()) if accept.any() else None,
        'unknown_false_accept_rate':float(accept[truth==unknown].mean()) if (truth==unknown).any() else None,
        'threshold_margin_frozen_from_validation':{'threshold':threshold,'margin':margin},
        'support_limitations':{lab:detail[lab]['support'] for lab in labels if lab!='__desconocido__' and detail[lab]['support']<20},
        'feature_audit':audit,'artifact_sha256':hashlib.sha256(artifact.read_bytes()).hexdigest(),'published':False}
    path=out/'test-metrics.json'; tmp=path.with_suffix('.json.tmp'); tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(tmp,path)
    print(json.dumps({'test_accuracy':result['accuracy'],'test_macro_f1':result['macro_f1'],'coverage':result['coverage'],'support_limitations':result['support_limitations']},ensure_ascii=False),flush=True)

if __name__=='__main__': main()
