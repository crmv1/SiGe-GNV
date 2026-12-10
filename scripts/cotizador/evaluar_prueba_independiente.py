"""Selecciona por validación y evalúa una única vez el subconjunto externo reservado."""
import hashlib,json,msvcrt,os,sqlite3,sys,time
from pathlib import Path
from datetime import datetime
import numpy as np
import torch
from torch import nn
from PIL import Image
from torchvision import models
from metricas_ligeras import classification,UNKNOWN
from recursos import inference_device
from io_entrenamiento import atomic_json


def main():
    repo=Path(__file__).resolve().parents[2]; root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    cfg_path=Path(sys.argv[1]); cfg=json.loads(cfg_path.read_bytes()); v5=repo/'docs/cotizador-dataset/prioritario-10-20261206-v5'
    v7=repo/'docs/cotizador-dataset/prioritario-10-20261207-v7'; state=Path(cfg['estado_informe'])
    candidates=[]
    for arch in ('mobilenetv2','mobilenetv3','efficientnetb0'):
        path=v5/'comparacion-v2'/arch/'metrics.json'
        if path.is_file(): candidates.append((json.loads(path.read_bytes()),arch,'linear',path,v5/'comparacion-v2'/arch))
    for arch in ('mobilenetv2','mobilenetv3','efficientnetb0'):
      for strategy in ('sampler','class_weights'):
        base=v5/'comparacion-v3'/f'{arch}-{strategy}'; path=base/'metrics.json'
        if path.is_file(): candidates.append((json.loads(path.read_bytes()),arch,'mlp',path,base))
    for engine in ('clip','siglip'):
      for strategy in ('sampler','class_weights'):
        base=state/'embeddings'/f'{engine}-{strategy}'; path=base/'metrics.json'
        if path.is_file(): candidates.append((json.loads(path.read_bytes()),engine,'embedding-linear',path,base))
    path=v7/'comparacion-v4/efficientnetb0/metrics.json'
    if path.is_file(): candidates.append((json.loads(path.read_bytes()),'efficientnetb0','linear',path,v7/'comparacion-v4/efficientnetb0'))
    if not candidates: raise RuntimeError('No hay candidatos con métricas de validación; no se usa test.')
    # Candidate choice is validation-only. No test row or prediction enters this ordering.
    chosen=max(candidates,key=lambda x:(x[0].get('macro_f1',x[0].get('classification',{}).get('macro avg',{}).get('f1-score',0)),x[0].get('coverage',0),x[0].get('accuracy',0)))
    metrics,arch,head_type,metric_path,run_dir=chosen
    labels=json.loads((v5/'splits.json').read_bytes())['labels']; width={'efficientnetb0':1280,'mobilenetv2':1280,'mobilenetv3':1024,'clip':512,'siglip':768}[arch]
    reserve=json.loads((v5/'prueba-independiente.json').read_bytes())['fotos']
    audit_path=state/'prueba-reservada-auditoria.json'
    if not audit_path.is_file() or not json.loads(audit_path.read_bytes()).get('disjoint_from_train_val'):
        raise RuntimeError('La auditoría SHA/grupo/pHash del holdout no acredita separación; test no se abre.')
    reserved={'manifest_sha256':hashlib.sha256((v5/'prueba-independiente.json').read_bytes()).hexdigest(),
      'split_sha256':hashlib.sha256((v5/'splits.json').read_bytes()).hexdigest(),'candidate_metrics_sha256':hashlib.sha256(metric_path.read_bytes()).hexdigest(),
      'architecture':arch,'head_type':head_type,'candidate_metrics_path':str(metric_path),'candidate_selected_by':'validation_macro_f1_then_coverage',
      'threshold':metrics.get('threshold'),'margin':metrics.get('margin'),'started':datetime.now().astimezone().isoformat(),
      'expected_sha256':[r['sha256'] for r in reserve],'test_used_for_tuning':False}
    if arch in ('clip','siglip'):
        reserved['embedding_model']=metrics['identity']['model']; reserved['embedding_revision']=metrics['identity']['revision']
    out=state/'prueba-independiente'; out.mkdir(parents=True,exist_ok=True); attempt=out/'candidato-fijado.json'; result_path=out/'metricas.json'
    if result_path.is_file(): return 0
    if attempt.is_file():
        prior=json.loads(attempt.read_bytes())
        if prior['candidate_metrics_sha256']!=reserved['candidate_metrics_sha256'] or prior['architecture']!=arch:
            raise RuntimeError('La prueba ya se inició con otro candidato; no se repite ni cambia el candidato.')
        reserved=prior
    else: atomic_json(attempt,reserved)
    # Fixed split/label assertions before opening any holdout image.
    split=json.loads((v5/'splits.json').read_bytes()); trainval={r['sha256'] for p in ('train','val') for r in split[p]}
    if any(r['sha256'] in trainval for r in reserve): raise ValueError('El holdout reservado filtra a train/val.')
    with (root/'ciclo.lock').open('a+b') as lock:
        lock.seek(0)
        try: msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError: return 75
        try:
            torch.set_num_threads(2)
            embedding=arch in ('clip','siglip')
            device='cpu' if embedding else inference_device(torch,requested='cuda')
            extractor=None
            if not embedding:
                constructors={'efficientnetb0':(models.efficientnet_b0,models.EfficientNet_B0_Weights.DEFAULT),
                  'mobilenetv2':(models.mobilenet_v2,models.MobileNet_V2_Weights.DEFAULT),
                  'mobilenetv3':(models.mobilenet_v3_small,models.MobileNet_V3_Small_Weights.DEFAULT)}
                constructor,weights=constructors[arch]; extractor=constructor(weights=weights)
                width_actual=extractor.classifier[-1].in_features; extractor.classifier[-1]=nn.Identity()
                if width_actual!=width: raise ValueError(f'Ancho de características no coincide: {width_actual} != {width}')
                extractor.eval().to(device)
                tune=run_dir/'ajuste-backbone.pt'
                if tune.is_file():
                    checkpoint=torch.load(tune,map_location='cpu',weights_only=True)
                    best=checkpoint.get('best',{}).get('extractor')
                    if best: extractor.load_state_dict(best)
            if head_type in ('linear','embedding-linear'):
                head=nn.Linear(width,len(labels)); hp=run_dir/'best-head.pt'
                if not hp.is_file(): raise FileNotFoundError(hp)
                head.load_state_dict(torch.load(hp,map_location='cpu',weights_only=True))
            else:
                head=nn.Sequential(nn.LayerNorm(width),nn.Linear(width,256),nn.ReLU(),nn.Dropout(.3),nn.Linear(256,len(labels)))
                cp=torch.load(run_dir/'entrenamiento.pt',map_location='cpu',weights_only=True)
                head.load_state_dict(cp['best_weights'])
            head.eval().to(device); prep=weights.transforms() if not embedding else None; pred_file=out/'predicciones.jsonl'
            done={}
            if pred_file.is_file():
                for line in pred_file.read_text(encoding='utf-8').splitlines():
                    try:
                        row=json.loads(line); done[row['sha256']]=row
                    except (ValueError,KeyError): pass
            external={}
            if embedding:
                wanted={r['sha256']:r for r in reserve}; found={}; revision=reserved['embedding_revision']
                db=root/f'{arch}.sqlite'
                with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=30) as conn:
                    for key,blob in conn.execute('SELECT key,vector FROM vectores'):
                        try: rev,digest,stored_label=key.split(':',2)
                        except ValueError: continue
                        if rev!=revision or digest not in wanted: continue
                        vector=np.frombuffer(blob,dtype='<f4').copy()
                        if vector.shape!=(width,) or not np.isfinite(vector).all(): raise ValueError(f'Vector de test invÃ¡lido para SHA {digest}')
                        previous=found.get(digest)
                        if previous is not None and not np.allclose(previous,vector,rtol=0,atol=1e-4):
                            raise ValueError(f'Vectores ambiguos para SHA de test {digest}')
                        if previous is None or stored_label==wanted[digest]['modelo']: found[digest]=vector
                missing=set(wanted)-set(found)
                if missing: raise ValueError(f'Embeddings de prueba faltantes: {len(missing)} SHA')
                external=found
            batch=[]
            for row in reserve:
                if row['sha256'] in done: continue
                if embedding:
                    image=torch.from_numpy(external[row['sha256']])
                else:
                    path=Path(row['path']); h=hashlib.sha256(path.read_bytes()).hexdigest()
                    if h!=row['sha256']: raise ValueError(f'SHA externo no coincide: {row["sha256"]}')
                    with Image.open(path) as im: image=prep(im.convert('RGB'))
                batch.append((row,image))
                if len(batch)>=8:
                    write_predictions(batch,extractor,head,device,labels,pred_file,done); batch=[]
            if batch: write_predictions(batch,extractor,head,device,labels,pred_file,done)
            truth=np.asarray([labels.index(r['modelo']) for r in reserve]); probs=np.asarray([done[r['sha256']]['probabilities'] for r in reserve])
            predicted=probs.argmax(1); report,matrix=classification(truth,predicted,labels); unknown=labels.index(UNKNOWN)
            threshold=reserved.get('threshold'); margin=reserved.get('margin'); ranked=np.sort(probs,axis=1)
            mask=(ranked[:,-1]>=threshold)&((ranked[:,-1]-ranked[:,-2])>=margin)&(predicted!=unknown) if threshold is not None and margin is not None else np.zeros(len(truth),bool)
            data={'candidate':reserved,'partition':'independent-human-reserved','n':len(truth),'accuracy':report['accuracy'],'macro_f1':report['macro avg']['f1-score'],
              'classification':report,'confusion_matrix':{'labels':labels,'counts':matrix},'coverage':float(mask.mean()),'accepted_count':int(mask.sum()),
              'accepted_accuracy':float((predicted[mask]==truth[mask]).mean()) if mask.any() else None,'unknown_count':int((truth==unknown).sum()),
              'unknown_false_accepts':int(mask[truth==unknown].sum()),'unknown_false_accept_rate':float(mask[truth==unknown].mean()),
              'classes_absent':[labels[i] for i in range(len(labels)) if not (truth==i).any()],
              'unique_sha':len({r['sha256'] for r in reserve}),'all_rows_human_verified':all(r.get('estado_etiqueta')=='verificada' and r.get('origen_revision')=='humana' for r in reserve),
              'training_or_tuning_on_test':False,'used_once':True,'test_duration_seconds':time.time()-datetime.fromisoformat(reserved['started']).timestamp()}
            atomic_json(result_path,data)
            return 0
        finally:
            lock.seek(0); msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)


def write_predictions(batch,extractor,head,device,labels,path,done):
    with torch.inference_mode():
        x=torch.stack([item[1] for item in batch]).to(device)
        features=x if extractor is None else extractor(x)
        probs=head(features).softmax(1).cpu().numpy()
    with path.open('a',encoding='utf-8') as stream:
        for (row,_),values in zip(batch,probs):
            rec={'sha256':row['sha256'],'model':row['modelo'],'probabilities':values.tolist()}
            stream.write(json.dumps(rec,ensure_ascii=False)+'\n'); stream.flush(); done[row['sha256']]=rec


if __name__=='__main__': raise SystemExit(main())
