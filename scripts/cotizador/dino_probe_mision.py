"""DINOv2-Small frozen-feature probe; fits on train, selects on val, tests once."""
import hashlib
import json
import msvcrt
import os
import sys
import time
import traceback
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
import psutil
import torch
from PIL import Image, ImageOps
from torch import nn
from torch.utils.data import DataLoader, TensorDataset, WeightedRandomSampler

from io_entrenamiento import atomic_json, commit, temporary_for
from metricas_ligeras import UNKNOWN, classification


MODEL_ID = 'facebook/dinov2-small'
REVISION = 'ed25f3a31f01632728cabb09d1542f84ab7b0056'
FEATURE_WIDTH = 768  # CLS (384) + mean patch token (384)
SEED = 601207


def sha256_file(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def json_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def audit_splits(dataset):
    split_path = dataset / 'splits.json'
    raw = split_path.read_bytes()
    splits = json.loads(raw)
    labels = splits['labels']
    if UNKNOWN not in labels or len(labels) != 11:
        raise RuntimeError('Se esperaba 10 modelos prioritarios y __desconocido__.')
    seen = {}
    for part in ('train', 'val', 'test'):
        if not splits.get(part):
            raise RuntimeError(f'Partición vacía: {part}')
        for row in splits[part]:
            if row.get('modelo') not in labels:
                raise RuntimeError(f"Etiqueta fuera de catálogo en {part}: {row.get('modelo')}")
            digest = row.get('sha256', '').lower()
            if len(digest) != 64:
                raise RuntimeError(f'SHA inválido en {part}')
            if digest in seen:
                raise RuntimeError(f"SHA repetido entre particiones: {digest}")
            seen[digest] = part
            if not row.get('path') or not row.get('fuente') or not row.get('licencia'):
                raise RuntimeError(f"Procedencia/documentación esencial vacía para {digest}")
        if part in ('val', 'test'):
            bad = [r['sha256'] for r in splits[part]
                   if r.get('estado_etiqueta') in ('provisional_ia', 'alta_confianza_ia')
                   or r.get('origen_revision') == 'ia_solo_train']
            if bad:
                raise RuntimeError(f'{part} contiene {len(bad)} imágenes etiquetadas solo por IA.')
    for field in ('grupo', 'phash', 'path'):
        groups = [{str(r.get(field) or '').lower() for r in splits[p] if r.get(field)}
                  for p in ('train', 'val', 'test')]
        if any(groups[i] & groups[j] for i in range(3) for j in range(i)):
            raise RuntimeError(f'Fuga de {field} entre train/val/test.')
    if {r['modelo'] for r in splits['train']} != set(labels):
        raise RuntimeError('Faltan clases en train.')
    return splits, hashlib.sha256(raw).hexdigest()


def load_model(root):
    # Keep weights local to the dataset; no paid inference service or package install.
    hf_home = root / 'modelos' / 'huggingface'
    hf_home.mkdir(parents=True, exist_ok=True)
    os.environ['HF_HOME'] = str(hf_home)
    os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'
    from transformers import AutoImageProcessor, AutoModel

    processor = AutoImageProcessor.from_pretrained(
        MODEL_ID, revision=REVISION, cache_dir=str(hf_home), local_files_only=False)
    model = AutoModel.from_pretrained(
        MODEL_ID, revision=REVISION, cache_dir=str(hf_home),
        use_safetensors=True, low_cpu_mem_usage=True)
    if int(model.config.hidden_size) != 384:
        raise RuntimeError(f'Ancho DINO inesperado: {model.config.hidden_size}')
    if not torch.cuda.is_available():
        raise RuntimeError('DINOv2-Small requiere CUDA para este lote; GPU no disponible.')
    torch.cuda.empty_cache()
    model.to('cuda').eval()
    return processor, model


def feature_batch(images, processor, model):
    batch = processor(images=images, return_tensors='pt')['pixel_values'].to('cuda', non_blocking=False)
    with torch.inference_mode(), torch.autocast('cuda', dtype=torch.float16):
        tokens = model(pixel_values=batch).last_hidden_state.float()
    cls = tokens[:, 0, :]
    patch_mean = tokens[:, 1:, :].mean(dim=1)
    return torch.cat((cls, patch_mean), dim=1).cpu().numpy().astype(np.float32)


def extract_part(rows, part, feature_dir, processor, model, split_hash, augment_flip=False):
    cache = feature_dir / f'{part}-orig.npy'
    flip_cache = feature_dir / 'train-flip.npy' if part == 'train' and augment_flip else None
    identity = {'split_sha256': split_hash, 'part': part, 'model': MODEL_ID,
                'revision': REVISION, 'width': FEATURE_WIDTH, 'processor': 'hf-default-518-imagenet',
                'sha_order_sha256': json_hash([r['sha256'] for r in rows]),
                'flip': bool(flip_cache)}
    audit_path = feature_dir / f'{part}-audit.json'
    if cache.is_file() and audit_path.is_file():
        audit = json.loads(audit_path.read_bytes())
        if audit.get('identity') == identity and audit.get('features_sha256') == sha256_file(cache):
            if not flip_cache or (flip_cache.is_file() and audit.get('flip_sha256') == sha256_file(flip_cache)):
                return np.load(cache, mmap_mode='r'), np.load(flip_cache, mmap_mode='r') if flip_cache else None
        raise RuntimeError(f'Cache DINO incompatible o alterada; se conserva: {cache}')

    work = feature_dir / f'{part}-orig.work.npy'
    flip_work = feature_dir / 'train-flip.work.npy' if flip_cache else None
    progress = feature_dir / f'{part}-progress.json'
    cursor = 0
    if work.exists() and progress.exists():
        saved = json.loads(progress.read_bytes())
        if saved.get('identity') != identity:
            raise RuntimeError(f'Checkpoint de extracción DINO incompatible: {progress}')
        cursor = int(saved.get('cursor', 0))
        if not 0 <= cursor <= len(rows):
            raise RuntimeError(f'Cursor DINO inválido: {cursor}')
    elif work.exists() or progress.exists():
        raise RuntimeError(f'Checkpoint DINO parcial incompleto; no se elimina: {part}')
    mode = 'r+' if cursor else 'w+'
    orig_mm = np.lib.format.open_memmap(work, mode=mode, dtype=np.float32,
                                        shape=(len(rows), FEATURE_WIDTH))
    flip_mm = (np.lib.format.open_memmap(flip_work, mode=mode, dtype=np.float32,
                                         shape=(len(rows), FEATURE_WIDTH)) if flip_work else None)
    batch_n = 1  # Two views with train mirroring; bounded for 6 GB VRAM/RAM.
    for start in range(cursor, len(rows), batch_n):
        end = min(len(rows), start + batch_n)
        images = []
        expected = []
        for row in rows[start:end]:
            path = Path(row['path'])
            digest = sha256_file(path)
            if digest != row['sha256']:
                raise RuntimeError(f"SHA no coincide durante extracción: {row['sha256']}")
            with Image.open(path) as image:
                rgb = ImageOps.exif_transpose(image).convert('RGB')
                images.append(rgb.copy())
                if flip_mm is not None:
                    images.append(ImageOps.mirror(rgb))
            expected.append(digest)
        vectors = feature_batch(images, processor, model)
        if flip_mm is not None:
            orig_mm[start:end] = vectors[0::2]
            flip_mm[start:end] = vectors[1::2]
        else:
            orig_mm[start:end] = vectors
        orig_mm.flush()
        if flip_mm is not None:
            flip_mm.flush()
        cursor = end
        atomic_json(progress, {'identity': identity, 'cursor': cursor, 'total': len(rows),
                               'last_sha': expected[-1], 'updated': datetime.now().astimezone().isoformat()}, critical=False)
        if cursor % 64 == 0 or cursor == len(rows):
            atomic_json(feature_dir / 'worker-state.json', {'state': 'extracting', 'part': part,
                'cursor': cursor, 'total': len(rows), 'pid': os.getpid(),
                'gpu': torch.cuda.get_device_name(0), 'updated': datetime.now().astimezone().isoformat()}, critical=False)
    del orig_mm, flip_mm
    commit(work, cache)
    if flip_work:
        commit(flip_work, flip_cache)
    audit = {'identity': identity, 'features_sha256': sha256_file(cache),
             'flip_sha256': sha256_file(flip_cache) if flip_cache else None,
             'shape': [len(rows), FEATURE_WIDTH], 'completed': datetime.now().astimezone().isoformat()}
    atomic_json(audit_path, audit)
    progress.unlink(missing_ok=True)
    return np.load(cache, mmap_mode='r'), np.load(flip_cache, mmap_mode='r') if flip_cache else None


def gate_metrics(probs, y, labels, report, matrix, calibrate=True,
                 fixed_threshold=None, fixed_margin=None, **identity):
    pred = probs.argmax(1)
    unknown = labels.index(UNKNOWN)
    ranked = np.sort(probs, axis=1)
    candidates = []
    if calibrate:
        for threshold in np.arange(.5, .991, .01):
            for margin in (.05, .1, .15, .25, .35, .45, .55):
                accept = (ranked[:, -1] >= threshold) & ((ranked[:, -1] - ranked[:, -2]) >= margin) & (pred != unknown)
                if accept.any() and (not np.any(y == unknown) or accept[y == unknown].mean() <= .05) \
                        and (pred[accept] == y[accept]).mean() >= .95:
                    candidates.append((int(accept.sum()), float(threshold), float(margin)))
        accepted, threshold, margin = max(candidates) if candidates else (0, None, None)
        mask = ((ranked[:, -1] >= threshold) & ((ranked[:, -1] - ranked[:, -2]) >= margin)
                & (pred != unknown)) if candidates else np.zeros(len(y), dtype=bool)
    elif fixed_threshold is None or fixed_margin is None:
        threshold, margin = None, None
        mask = np.zeros(len(y), dtype=bool)
    else:
        threshold, margin = float(fixed_threshold), float(fixed_margin)
        mask = ((ranked[:, -1] >= threshold) & ((ranked[:, -1] - ranked[:, -2]) >= margin)
                & (pred != unknown))
    return {'samples': int(len(y)), 'accuracy': float(report['accuracy']),
        'macro_f1': float(report['macro avg']['f1-score']), 'classification': report,
        'confusion_matrix': {'labels': labels, 'counts': matrix}, 'coverage': float(mask.mean()),
        'accepted_count': int(mask.sum()), 'accepted_accuracy': float((pred[mask] == y[mask]).mean()) if mask.any() else None,
        'unknown_samples': int((y == unknown).sum()),
        'unknown_false_accept_rate': float(mask[y == unknown].mean()) if np.any(y == unknown) else None,
        'threshold': threshold, 'margin': margin, **identity}


def train_probe(name, mode, use_flip, strategy, train_raw, train_flip, val_raw,
                y, vy, labels, target, split_hash):
    width = 384 if mode == 'cls' else FEATURE_WIDTH
    train_x = np.asarray(train_raw[:, :width], dtype=np.float32)
    if use_flip:
        train_x = np.concatenate((train_x, np.asarray(train_flip[:, :width], dtype=np.float32)), axis=0)
        train_y = np.concatenate((y, y))
    else:
        train_y = y.copy()
    val_x = np.asarray(val_raw[:, :width], dtype=np.float32)
    mean = train_x.mean(axis=0, dtype=np.float64).astype(np.float32)
    std = train_x.std(axis=0, dtype=np.float64).astype(np.float32)
    std[std < 1e-6] = 1.0
    train_x = np.ascontiguousarray((train_x - mean) / std)
    val_x = np.ascontiguousarray((val_x - mean) / std)
    tx, ty = torch.from_numpy(train_x), torch.from_numpy(train_y).long()
    vx, vty = torch.from_numpy(val_x), torch.from_numpy(vy).long()
    counts = ty.bincount(minlength=len(labels)).float()
    torch.manual_seed(SEED + sum(ord(c) for c in name))
    if strategy == 'sampler':
        weights = (1.0 / counts.clamp_min(1))[ty]
        sampler = WeightedRandomSampler(weights, len(ty), replacement=True)
        loader = DataLoader(TensorDataset(tx, ty), batch_size=256, sampler=sampler, num_workers=0)
        class_weights = None
    else:
        loader = DataLoader(TensorDataset(tx, ty), batch_size=256, shuffle=True, num_workers=0)
        class_weights = counts.rsqrt()
    model = nn.Linear(width, len(labels))
    optimizer = torch.optim.AdamW(model.parameters(), lr=.003, weight_decay=.01)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode='min', factor=.5,
                                                           patience=4, min_lr=1e-5)
    criterion = nn.CrossEntropyLoss(weight=class_weights, label_smoothing=.02)
    identity = {'split_sha256': split_hash, 'model': MODEL_ID, 'revision': REVISION,
        'mode': mode, 'train_flip_augmentation': bool(use_flip), 'strategy': strategy,
        'width': width, 'optimizer': 'AdamW', 'lr': .003, 'weight_decay': .01,
        'label_smoothing': .02, 'train_rows_including_aug': int(len(train_y)), 'seed': SEED}
    ckpt = target / f'{name}.checkpoint.pt'
    best_path = target / f'{name}.best.pt'
    target.mkdir(parents=True, exist_ok=True)
    start = 0; best_score = (-1.0, -1.0); best_weights = None; best_report = None; best_loss = float('inf'); stale = 0; history=[]
    if ckpt.exists():
        saved = torch.load(ckpt, map_location='cpu', weights_only=True)
        if saved.get('identity') != identity:
            raise RuntimeError(f'Checkpoint de clasificador incompatible: {ckpt}')
        model.load_state_dict(saved['model']); optimizer.load_state_dict(saved['optimizer']); scheduler.load_state_dict(saved['scheduler'])
        start=saved['epoch']; best_score=tuple(saved['best_score']); best_weights=saved['best_weights']; best_report=saved['best_report']; best_loss=saved['best_loss']; stale=saved['stale']; history=saved['history']; torch.set_rng_state(saved['rng'])
    torch.set_num_threads(2)
    for epoch in range(start, 80):
        model.train(); total=0.0
        for xb,yb in loader:
            optimizer.zero_grad(set_to_none=True); loss=criterion(model(xb),yb); loss.backward(); optimizer.step(); total+=float(loss.detach())*len(yb)
        model.eval()
        with torch.no_grad():
            logits=model(vx); val_loss=float(criterion(logits,vty)); probs=logits.softmax(1).numpy()
        pred=probs.argmax(1); report,matrix=classification(vy,pred,labels)
        score=(float(report['macro avg']['f1-score']),float(report['accuracy']))
        if score > best_score:
            best_score=score; best_loss=val_loss; stale=0
            best_weights={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
            best_report={'classification':report,'confusion_matrix':{'labels':labels,'counts':matrix},
                         'val_loss':val_loss,'epoch':epoch+1}
            tmp=temporary_for(best_path); torch.save({'identity':identity,'weights':best_weights,
                'mean':torch.from_numpy(mean),'std':torch.from_numpy(std),'report':best_report},tmp); commit(tmp,best_path)
        else:
            stale+=1
        scheduler.step(val_loss)
        record={'epoch':epoch+1,'train_loss':total/len(train_y),'val_loss':val_loss,
                'val_accuracy':score[1],'val_macro_f1':score[0],'lr':optimizer.param_groups[0]['lr']}; history.append(record)
        temp=temporary_for(ckpt); torch.save({'identity':identity,'epoch':epoch+1,'model':model.state_dict(),
            'optimizer':optimizer.state_dict(),'scheduler':scheduler.state_dict(),'best_score':best_score,
            'best_weights':best_weights,'best_report':best_report,'best_loss':best_loss,'stale':stale,
            'history':history,'rng':torch.get_rng_state()},temp); commit(temp,ckpt)
        atomic_json(target/f'{name}.state.json',{'state':'training','name':name,'pid':os.getpid(),**record},critical=False)
        if epoch == start or (epoch+1)%5==0:
            print(json.dumps({'probe':name,**record},ensure_ascii=False),flush=True)
        if stale>=10: break
    model.load_state_dict(best_weights); model.eval()
    with torch.no_grad(): probs=model(vx).softmax(1).numpy()
    pred=probs.argmax(1); report,matrix=classification(vy,pred,labels)
    result=gate_metrics(probs,vy,labels,report,matrix,partition='val',test_read=False,
        validation_threshold_selection=True,identity=identity,best_epoch=best_report['epoch'],
        train_images_original=int(len(y)),train_images_with_flip=int(len(train_y)-len(y)))
    result['model_selection']={'macro_f1':result['macro_f1'],'accuracy':result['accuracy'],
                               'coverage':result['coverage'],'val_loss':best_loss}
    atomic_json(target/f'{name}.metrics.json',result)
    atomic_json(target/f'{name}.state.json',{'state':'complete','updated':datetime.now().astimezone().isoformat(),
        'pid':os.getpid(),'best_epoch':best_report['epoch'],'metrics':str(target/f'{name}.metrics.json')})
    return result, mean, std, best_weights, identity


def main():
    if len(sys.argv) < 2:
        raise SystemExit('Uso: dino_probe_mision.py MISION.json')
    config_path=Path(sys.argv[1]).resolve(); cfg=json.loads(config_path.read_bytes())
    repo=Path(__file__).resolve().parents[2]; root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    state=Path(cfg.get('estado_informe') or root/'dataset-mision-10-20261207'); state.mkdir(parents=True,exist_ok=True)
    out=state/'dinov2-small-v8'; features=out/'features'; out.mkdir(parents=True,exist_ok=True); features.mkdir(parents=True,exist_ok=True)
    dataset=repo/'docs/cotizador-dataset/prioritario-10-20261207-v8b'
    status=out/'worker.json'; val_summary=out/'validation-summary.json'; test_metrics=out/'test-metrics.json'
    if test_metrics.exists():
        print(f'Prueba DINO ya evaluada; no se repite: {test_metrics}',flush=True); return 0
    splits,split_hash=audit_splits(dataset); labels=splits['labels']
    if datetime.now().astimezone().timestamp()>=datetime.fromisoformat(cfg['fin']).timestamp(): return 0
    root_lock=root/'ciclo.lock'
    with root_lock.open('a+b') as guard:
        guard.seek(0)
        try: msvcrt.locking(guard.fileno(),msvcrt.LK_NBLCK,1)
        except OSError: return 75
        try:
            available=psutil.virtual_memory().available
            # DINO-S is 22M parameters; memmaps + one source image at a time
            # keep a 1.5 GiB system reserve without starving Kilo/OpenCode.
            if available < int(1.5 * 1024**3):
                atomic_json(status,{'state':'retryable_memory_wait','pid':os.getpid(),
                    'ram_available_bytes':available,'retry_after':datetime.now().astimezone().timestamp()+300,
                    'ram_safety_floor_bytes':int(1.5*1024**3),
                    'reason':'DINO-S usa caché mmap y lotes de una imagen; se conserva reserva de 1.5 GiB para sistema/Kilo/OpenCode.',
                    'updated':datetime.now().astimezone().isoformat()},critical=False)
                return 75
            torch.set_num_threads(2)
            atomic_json(status,{'state':'loading_dinov2','pid':os.getpid(),'model':MODEL_ID,'revision':REVISION,
                'split_sha256':split_hash,'gpu':'RTX 3050','ram_available_bytes':available,
                'updated':datetime.now().astimezone().isoformat()},critical=False)
            processor,model=load_model(root)
            train_raw,train_flip=extract_part(splits['train'],'train',features,processor,model,split_hash,augment_flip=True)
            val_raw,_=extract_part(splits['val'],'val',features,processor,model,split_hash,augment_flip=False)
            y=np.asarray([labels.index(r['modelo']) for r in splits['train']],dtype=np.int64)
            vy=np.asarray([labels.index(r['modelo']) for r in splits['val']],dtype=np.int64)
            specs=[('cls_weights','cls',False,'class_weights'),('cls_sampler','cls',False,'sampler'),
                   ('cls_patch_weights','cls+patchmean',False,'class_weights'),('cls_patch_sampler','cls+patchmean',False,'sampler'),
                   ('cls_patch_flip_weights','cls+patchmean',True,'class_weights'),('cls_patch_flip_sampler','cls+patchmean',True,'sampler')]
            candidates=[]
            for name,mode,flip,strategy in specs:
                metrics,mean,std,weights,identity=train_probe(name,mode,flip,strategy,train_raw,train_flip,
                    val_raw,y,vy,labels,out,split_hash)
                candidates.append((metrics['macro_f1'],metrics['accuracy'],metrics['coverage'],name,metrics,mean,std,weights,identity))
            best=max(candidates,key=lambda x:(x[0],x[1],x[2]))
            _,_,_,name,metrics,mean,std,weights,identity=best
            frozen={'name':name,'feature_mode':identity['mode'],'train_flip_augmentation':identity['train_flip_augmentation'],
                'strategy':identity['strategy'],'identity':identity,'threshold':metrics['threshold'],'margin':metrics['margin'],
                'validation_metrics':metrics,'validation_metrics_sha256':sha256_file(out/f'{name}.metrics.json'),
                'head_sha256':sha256_file(out/f'{name}.best.pt'),'split_sha256':split_hash,
                'frozen_at':datetime.now().astimezone().isoformat(),'test_used_for_selection':False}
            atomic_json(out/'candidate-frozen.json',frozen)
            atomic_json(val_summary,{'model':MODEL_ID,'revision':REVISION,'split_sha256':split_hash,
                'candidates':[{'name':x[3],'accuracy':x[4]['accuracy'],'macro_f1':x[4]['macro_f1'],
                    'coverage':x[4]['coverage'],'accepted_accuracy':x[4]['accepted_accuracy'],
                    'threshold':x[4]['threshold'],'margin':x[4]['margin']} for x in candidates],
                'selected_by':'validation macro-F1, then accuracy, then coverage','selected':name,
                'test_read':False,'updated':datetime.now().astimezone().isoformat()})
            # Candidate and acceptance gate are now fixed by validation; test is read only once below.
            del model; torch.cuda.empty_cache()
            atomic_json(status,{'state':'extracting_test_after_candidate_frozen','pid':os.getpid(),'candidate':name,
                'updated':datetime.now().astimezone().isoformat()},critical=False)
            processor,model=load_model(root)
            test_raw,_=extract_part(splits['test'],'test',features,processor,model,split_hash,augment_flip=False)
            test_y=np.asarray([labels.index(r['modelo']) for r in splits['test']],dtype=np.int64)
            width=384 if identity['mode']=='cls' else FEATURE_WIDTH
            test_x=np.ascontiguousarray((np.asarray(test_raw[:,:width],dtype=np.float32)-mean)/std)
            head=nn.Linear(width,len(labels)); head.load_state_dict(weights); head.eval()
            with torch.no_grad(): probs=head(torch.from_numpy(test_x)).softmax(1).numpy()
            pred=probs.argmax(1); report,matrix=classification(test_y,pred,labels)
            frozen_gate=gate_metrics(probs,test_y,labels,report,matrix,calibrate=False,
                fixed_threshold=metrics['threshold'],fixed_margin=metrics['margin'],
                partition='test',test_read=True,training_or_tuning_on_test=False,
                threshold_source='validation',candidate=name,split_sha256=split_hash,
                unique_sha=len({r['sha256'] for r in splits['test']}),test_selection=False)
            atomic_json(test_metrics,{'model':MODEL_ID,'revision':REVISION,'candidate':name,
                'candidate_frozen_sha256':sha256_file(out/'candidate-frozen.json'),**frozen_gate,
                'updated':datetime.now().astimezone().isoformat()})
            atomic_json(status,{'state':'complete','pid':os.getpid(),'candidate':name,
                'test_metrics':str(test_metrics),'test_read':True,'published':False,
                'updated':datetime.now().astimezone().isoformat()})
            print(json.dumps({'dino_candidate':name,'val_accuracy':metrics['accuracy'],'val_macro_f1':metrics['macro_f1'],
                'val_coverage':metrics['coverage'],'test_accuracy':frozen_gate['accuracy'],
                'test_macro_f1':frozen_gate['macro_f1'],'test_coverage':frozen_gate['coverage'],
                'gpu':torch.cuda.get_device_name(0),'checkpoint':str(out)},ensure_ascii=False),flush=True)
            return 0
        except BaseException:
            atomic_json(status,{'state':'retryable_error','pid':os.getpid(),'error':traceback.format_exc(),
                'retry_after':datetime.now().astimezone().timestamp()+900,
                'updated':datetime.now().astimezone().isoformat()},critical=False)
            raise
        finally:
            guard.seek(0)
            try: msvcrt.locking(guard.fileno(),msvcrt.LK_UNLCK,1)
            except OSError: pass


if __name__=='__main__':
    raise SystemExit(main())
