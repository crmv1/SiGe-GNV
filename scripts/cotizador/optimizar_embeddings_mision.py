"""Linear probes sobre vectores CLIP/SigLIP ya auditados; solo train/val."""
import hashlib
import json
import msvcrt
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import torch
from torch import nn

from io_entrenamiento import atomic_json, commit, single_writer, temporary_for
from metricas_ligeras import UNKNOWN, classification


ENGINES = {
    'clip': ('laion/CLIP-ViT-B-32-laion2B-s34B-b79K', '1a25a446712ba5ee05982a381eed697ef9b435cf', 512),
    'siglip': ('google/siglip-base-patch16-224', '7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed', 768),
}


def sha_file(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def vectors_for(root, dataset, engine, rows):
    model_id, revision, width = ENGINES[engine]
    db_path = root / f'{engine}.sqlite'
    db_before = sha_file(db_path)
    wanted = {r['sha256']: r for r in rows}
    found = {}
    labels_by_sha = defaultdict(list)
    bad = []
    with sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
        db.execute('BEGIN')
        for key, blob in db.execute('SELECT key,vector FROM vectores'):
            try:
                rev, digest, stored_label = key.split(':', 2)
            except ValueError:
                continue
            if digest not in wanted or rev != revision:
                continue
            if len(blob) != width * 4:
                bad.append({'sha256': digest, 'length': len(blob), 'expected': width * 4})
                continue
            vector = np.frombuffer(blob, dtype='<f4').copy()
            if not np.isfinite(vector).all():
                bad.append({'sha256': digest, 'reason': 'non_finite'})
                continue
            labels_by_sha[digest].append(stored_label)
            old = found.get(digest)
            if old is not None and not np.allclose(old, vector, rtol=0, atol=1e-4):
                bad.append({'sha256': digest, 'reason': 'conflicting_vectors'})
                continue
            # Prefer a vector whose stored label agrees with the authoritative
            # split label. The embedding itself is keyed to the exact image SHA.
            if old is None or stored_label == wanted[digest]['modelo']:
                found[digest] = vector
    db_after = sha_file(db_path)
    if db_before != db_after:
        raise RuntimeError(f'{engine}.sqlite cambió durante la lectura; reintentar con snapshot estable.')
    missing = sorted(set(wanted) - set(found))
    if missing or bad:
        raise RuntimeError(json.dumps({'engine': engine, 'missing_sha': missing[:10], 'missing_count': len(missing), 'bad': bad[:10]}))
    ordered = np.stack([found[r['sha256']] for r in rows]).astype(np.float32, copy=False)
    label_drift = Counter()
    duplicate_shas = 0
    for digest, stored in labels_by_sha.items():
        expected = wanted[digest]['modelo']
        for label in stored:
            if label != expected:
                label_drift[(expected, label)] += 1
        if len(stored) > 1:
            duplicate_shas += 1
    raw_hash = hashlib.sha256(ordered.astype('<f4', copy=False).tobytes()).hexdigest()
    audit = {
        'engine': engine, 'model': model_id, 'revision': revision, 'feature_width': width,
        'database': str(db_path), 'database_sha256': db_before,
        'split': str(dataset / 'splits.json'), 'split_sha256': hashlib.sha256((dataset / 'splits.json').read_bytes()).hexdigest(),
        'rows': len(rows), 'unique_sha': len(found), 'feature_matrix_sha256_in_split_order': raw_hash,
        'missing_sha': 0, 'bad_vectors': bad, 'duplicate_sha_vectors': duplicate_shas,
        'stored_label_drift': {f'{expected} <- {stored}': count for (expected, stored), count in label_drift.items()},
        'label_source': 'modelo por SHA del manifiesto v5; decisiones humanas y etiquetas del manifiesto inmutables',
    }
    return ordered, audit


def load_or_create_features(root, state, dataset, engine, part, splits):
    rows = splits[part]
    cache = state / 'embeddings' / 'cache' / engine / f'{part}.npy'
    audit_path = cache.with_name(f'{part}-auditoria.json')
    if cache.is_file() and audit_path.is_file():
        audit = json.loads(audit_path.read_bytes())
        if (audit.get('split_sha256') == hashlib.sha256((dataset / 'splits.json').read_bytes()).hexdigest()
            and audit.get('rows') == len(rows) and audit.get('engine') == engine
            and audit.get('revision') == ENGINES[engine][1] and audit.get('feature_width') == ENGINES[engine][2]):
            matrix = np.load(cache, mmap_mode='r')
            if matrix.shape == (len(rows), ENGINES[engine][2]):
                digest = hashlib.sha256(np.asarray(matrix, dtype='<f4').tobytes()).hexdigest()
                if digest == audit.get('feature_matrix_sha256_in_split_order'):
                    return matrix
                raise RuntimeError(f'Cache de vectores alterada; se conserva para auditoría: {cache}')
    matrix, audit = vectors_for(root, dataset, engine, rows)
    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = temporary_for(cache)
    with temp.open('wb') as stream:
        np.save(stream, matrix, allow_pickle=False)
    commit(temp, cache)
    atomic_json(audit_path, audit)
    return np.load(cache, mmap_mode='r')


def train_one(args, engine, strategy, splits, labels, train_x, val_x, state_root, split_hash):
    started = time.perf_counter()
    seed = 42 + sum(ord(ch) for ch in f'{engine}:{strategy}')
    torch.manual_seed(seed)
    target = state_root / 'embeddings' / f'{engine}-{strategy}'
    metrics_path = target / 'metrics.json'
    if metrics_path.is_file():
        return json.loads(metrics_path.read_bytes())
    target.mkdir(parents=True, exist_ok=True)
    width = ENGINES[engine][2]
    y = torch.tensor([labels.index(r['modelo']) for r in splits['train']], dtype=torch.long)
    vy = np.asarray([labels.index(r['modelo']) for r in splits['val']], dtype=np.int64)
    counts = y.bincount(minlength=len(labels)).float()
    if strategy == 'sampler':
        sampler = torch.utils.data.WeightedRandomSampler((1 / counts)[y], len(y), replacement=True)
        loader = torch.utils.data.DataLoader(torch.utils.data.TensorDataset(torch.from_numpy(np.asarray(train_x).copy()), y),
            batch_size=128, sampler=sampler, num_workers=0)
        class_weight = None
    else:
        loader = torch.utils.data.DataLoader(torch.utils.data.TensorDataset(torch.from_numpy(np.asarray(train_x).copy()), y),
            batch_size=128, shuffle=True, num_workers=0)
        class_weight = counts.rsqrt()
    model = nn.Linear(width, len(labels))
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.003, weight_decay=0.01)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode='min', factor=0.5, patience=4, min_lr=1e-5)
    criterion = nn.CrossEntropyLoss(weight=class_weight, label_smoothing=0.02)
    identity = {'dataset_split_sha256': split_hash, 'engine': engine, 'model': ENGINES[engine][0],
        'revision': ENGINES[engine][1], 'feature_width': width, 'strategy': strategy, 'head': 'linear-probe-v1',
        'optimizer': 'AdamW', 'lr': 0.003, 'weight_decay': 0.01, 'label_smoothing': 0.02,
        'device': 'cpu', 'seed': seed, 'test_read': False}
    checkpoint = target / 'checkpoint.pt'
    start = 0; best_macro = -1.0; best_loss = float('inf'); best_weights = None; stale = 0
    if checkpoint.is_file():
        saved = torch.load(checkpoint, map_location='cpu', weights_only=True)
        if saved.get('identity') != identity:
            raise RuntimeError(f'Checkpoint incompatible: {checkpoint}')
        model.load_state_dict(saved['model']); optimizer.load_state_dict(saved['optimizer']); scheduler.load_state_dict(saved['scheduler'])
        start, best_macro, best_loss, best_weights, best_record, stale = saved['epoch'], saved['best_macro'], saved['best_loss'], saved['best_weights'], saved['best_record'], saved['stale']
        torch.set_rng_state(saved['rng'])
    history = []
    best_record = None
    for epoch in range(start, 100):
        model.train(); train_loss = 0.0
        for feature, truth in loader:
            optimizer.zero_grad(set_to_none=True)
            loss = criterion(model(feature), truth)
            loss.backward(); optimizer.step(); train_loss += float(loss.detach()) * len(truth)
        model.eval(); values=[]; val_loss=0.0
        with torch.no_grad():
            for offset in range(0, len(vy), 256):
                feature=torch.from_numpy(np.asarray(val_x[offset:offset+256]).copy())
                truth=torch.from_numpy(vy[offset:offset+256])
                logits=model(feature); loss=criterion(logits,truth)
                val_loss += float(loss) * len(truth); values.extend(logits.softmax(1).numpy())
        probs=np.asarray(values); pred=probs.argmax(1); report,matrix=classification(vy,pred,labels)
        macro=report['macro avg']['f1-score']; scheduler.step(val_loss/len(vy))
        if (macro, report['accuracy']) > ((best_macro, (best_record or {}).get('accuracy', -1))):
            best_macro=macro; best_loss=val_loss/len(vy); stale=0
            best_weights={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
            best_record={'accuracy':report['accuracy'],'macro_f1':macro,'classification':report,
                'confusion_matrix':{'labels':labels,'counts':matrix}}
        else: stale += 1
        record={'epoch':epoch+1,'train_loss':train_loss/len(y),'val_loss':val_loss/len(vy),
            'val_accuracy':report['accuracy'],'val_macro_f1':macro,'lr':optimizer.param_groups[0]['lr']}
        history.append(record)
        tmp=temporary_for(checkpoint)
        torch.save({'identity':identity,'epoch':epoch+1,'model':model.state_dict(),'optimizer':optimizer.state_dict(),
            'scheduler':scheduler.state_dict(),'best_macro':best_macro,'best_loss':best_loss,'best_weights':best_weights,
            'best_record':best_record,'stale':stale,'rng':torch.get_rng_state()},tmp); commit(tmp,checkpoint)
        atomic_json(target/'estado.json',{'state':'training','pid':os.getpid(),**record},critical=False)
        print(json.dumps({'engine':engine,'strategy':strategy,**record},ensure_ascii=False),flush=True)
        if stale >= 12: break
    model.load_state_dict(best_weights); model.eval(); values=[]
    with torch.no_grad():
        for offset in range(0,len(vy),256):
            values.extend(model(torch.from_numpy(np.asarray(val_x[offset:offset+256]).copy())).softmax(1).numpy())
    probs=np.asarray(values); pred=probs.argmax(1); report,matrix=classification(vy,pred,labels)
    unknown=labels.index(UNKNOWN); best_gate=[]
    for threshold in np.arange(.5,1,.01):
        for margin in (.05,.1,.15,.25,.35,.45,.55):
            ranked=np.sort(probs,axis=1); accept=(ranked[:,-1]>=threshold)&((ranked[:,-1]-ranked[:,-2])>=margin)&(pred!=unknown)
            if accept.any() and accept[vy==unknown].mean()<=.05 and (pred[accept]==vy[accept]).mean()>=.95:
                best_gate.append((int(accept.sum()),float(threshold),float(margin)))
    accepted,threshold,margin=max(best_gate) if best_gate else (0,None,None)
    ranked=np.sort(probs,axis=1); mask=(ranked[:,-1]>=threshold)&((ranked[:,-1]-ranked[:,-2])>=margin)&(pred!=unknown) if best_gate else np.zeros(len(vy),bool)
    metrics={'architecture':engine,'strategy':strategy,'partition':'val','samples':len(vy),
        'accuracy':report['accuracy'],'macro_f1':report['macro avg']['f1-score'],'classification':report,
        'confusion_matrix':{'labels':labels,'counts':matrix},'coverage':float(mask.mean()),'accepted_count':int(mask.sum()),
        'accepted_accuracy':float((pred[mask]==vy[mask]).mean()) if mask.any() else None,
        'unknown_samples':int((vy==unknown).sum()),'unknown_false_accept_rate':float(mask[vy==unknown].mean()),
        'threshold':threshold,'margin':margin,'training_seconds':time.perf_counter()-started,
        'history':history,'n_train_original':len(splits['train']),'augmentation_train_only':False,
        'test_read':False,'publicable':False,'identity':identity,'features_audit':{
            'train':str(state_root/'embeddings'/'cache'/engine/'train-auditoria.json'),
            'val':str(state_root/'embeddings'/'cache'/engine/'val-auditoria.json')}}
    # Use a dedicated deployment-compatible linear head checkpoint; keep all epoch state too.
    head_path=target/'best-head.pt'; temp=temporary_for(head_path); torch.save(best_weights,temp); commit(temp,head_path)
    atomic_json(metrics_path,metrics); atomic_json(target/'estado.json',{'state':'complete','updated':datetime.now().astimezone().isoformat(),'best_macro_f1':metrics['macro_f1']})
    return metrics


def main():
    repo=Path(__file__).resolve().parents[2]; root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    config=json.loads(Path(sys.argv[1]).read_bytes()); dataset=Path(config['training_dataset']); state=Path(config['estado_informe'])
    raw=(dataset/'splits.json').read_bytes(); splits=json.loads(raw); split_hash=hashlib.sha256(raw).hexdigest(); labels=splits['labels']
    if any(r.get('estado_etiqueta') in ('provisional_ia','alta_confianza_ia') for p in ('val','test') for r in splits[p]):
        raise RuntimeError('IA-only row in val/test; abort embeddings.')
    if {r['modelo'] for r in splits['train']} != set(labels) or not splits['val']:
        raise RuntimeError('El corte no contiene todas las clases en train o carece de val.')
    for key in ('sha256','grupo','path'):
        groups=[{r[key] for r in splits[part]} for part in ('train','val','test')]
        if any(group & previous for i,group in enumerate(groups) for previous in groups[:i]):
            raise RuntimeError(f'Fuga por {key} entre particiones; abortar sondeos.')
    paths=[(state/'embeddings'/'clip-sampler'/'metrics.json'),(state/'embeddings'/'clip-class_weights'/'metrics.json'),
           (state/'embeddings'/'siglip-sampler'/'metrics.json'),(state/'embeddings'/'siglip-class_weights'/'metrics.json')]
    if all(p.is_file() for p in paths): return 0
    torch.set_num_threads(2); torch.manual_seed(42)
    lock_path=root/'ciclo.lock'
    with lock_path.open('a+b') as lock:
        lock.seek(0)
        try: msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError: return 75
        try:
            for engine in ('clip','siglip'):
                train_x=load_or_create_features(root,state,dataset,engine,'train',splits)
                val_x=load_or_create_features(root,state,dataset,engine,'val',splits)
                for strategy in ('sampler','class_weights'):
                    metrics=train_one(None,engine,strategy,splits,labels,train_x,val_x,state,split_hash)
                    print(json.dumps({'engine':engine,'strategy':strategy,'accuracy':metrics['accuracy'],
                        'macro_f1':metrics['macro_f1'],'coverage':metrics['coverage'],
                        'accepted_accuracy':metrics['accepted_accuracy']},ensure_ascii=False),flush=True)
        finally:
            lock.seek(0)
            try: msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
            except OSError: pass
    return 0


if __name__=='__main__':
    raise SystemExit(main())
