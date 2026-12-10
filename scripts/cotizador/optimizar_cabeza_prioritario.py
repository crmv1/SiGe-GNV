"""Cabeza MLP balanceada sobre features congeladas existentes; solo validación."""
import argparse
import hashlib
import json
import msvcrt
import os
import time
from pathlib import Path
import numpy as np
import torch
from torch import nn
from io_entrenamiento import atomic_json,commit,single_writer,temporary_for
from metricas_ligeras import classification,UNKNOWN
from recursos import local_resources,inference_device


def run(root,dataset,source,output):
    started=time.perf_counter()
    torch.manual_seed(42)
    torch.set_num_threads(2)
    split_raw=(dataset/'splits.json').read_bytes()
    splits=json.loads(split_raw)
    labels=splits['labels']
    unknown=labels.index(UNKNOWN)
    identity=dict(particiones=hashlib.sha256(split_raw).hexdigest(),arquitectura='efficientnetb0',
        cabeza='layernorm-256-relu-dropout03-v1',muestreo='balanceado',lr=.0003)
    device=inference_device(torch,requested='cuda')
    width=1280
    def pack(parts):
        blocks=[(source/'cache'/f'{prefix}_{i}.pt',1) for prefix,count in parts for i in range(count)]
        signature=hashlib.sha256(json.dumps([(str(p),n) for p,n in blocks]).encode()).hexdigest()[:16]
        original=source/'cache'/f'features-{signature}.npy'
        target=output/f'{parts[0][0]}.npy'
        if original.is_file():
            return np.load(original,mmap_mode='r')
        if target.is_file():
            return np.load(target,mmap_mode='r')
        temporary=temporary_for(target)
        matrix=np.lib.format.open_memmap(temporary,mode='w+',dtype=np.float32,shape=(len(blocks),width))
        for i,(path,_) in enumerate(blocks):
            if local_resources(dataset)['ram_libre']<512*1024**2:
                raise RuntimeError('Empaquetado aplazado para conservar 512 MiB.')
            tensor=torch.load(path,map_location='cpu',weights_only=True)
            if tensor.shape!=(1,width):
                raise ValueError(f'Bloque incompatible {path}')
            matrix[i]=tensor[0].numpy()
            del tensor
        matrix.flush()
        del matrix
        commit(temporary,target)
        return np.load(target,mmap_mode='r')
    x=pack([('train_original',len(splits['train'])),('train_aug',len(splits['train']))])
    v=pack([('val_original',len(splits['val']))])
    y=torch.tensor([labels.index(r['modelo']) for r in splits['train']]*2)
    vy=np.asarray([labels.index(r['modelo']) for r in splits['val']])
    class Features(torch.utils.data.Dataset):
        def __len__(self): return len(y)
        def __getitem__(self,i): return torch.from_numpy(np.array(x[i],copy=True)),y[i]
    counts=y.bincount(minlength=len(labels)).float()
    sampler=torch.utils.data.WeightedRandomSampler((1/counts)[y],len(y),replacement=True)
    loader=torch.utils.data.DataLoader(Features(),batch_size=16,sampler=sampler,num_workers=0)
    model=nn.Sequential(nn.LayerNorm(width),nn.Linear(width,256),nn.ReLU(),nn.Dropout(.3),nn.Linear(256,len(labels))).to(device)
    optimizer=torch.optim.AdamW(model.parameters(),lr=.0003,weight_decay=.01)
    criterion=nn.CrossEntropyLoss(label_smoothing=.05)
    best=float('inf'); best_weights=None; stale=0; begin=0
    checkpoint=output/'entrenamiento.pt'
    if checkpoint.is_file():
        state=torch.load(checkpoint,map_location='cpu',weights_only=True)
        if state['identidad']!=identity: raise ValueError('Checkpoint incompatible.')
        model.load_state_dict(state['model']); optimizer.load_state_dict(state['optimizer'])
        best,best_weights,stale,begin=state['best'],state['weights'],state['stale'],state['epoch']
        torch.set_rng_state(state['rng'])
    history=[]
    def validate():
        model.eval()
        probabilities=[]; loss=0.
        with torch.no_grad():
            for offset in range(0,len(v),16):
                vectors=torch.from_numpy(np.array(v[offset:offset+16],copy=True)).to(device)
                truth=torch.tensor(vy[offset:offset+16],device=device)
                logits=model(vectors)
                loss+=float(criterion(logits,truth))*len(truth)
                probabilities.extend(logits.softmax(1).cpu().numpy())
        return loss/len(v),np.asarray(probabilities)
    for epoch in range(begin,40):
        model.train()
        train_loss=0.
        for vectors,truth in loader:
            if local_resources(dataset)['ram_libre']<512*1024**2:
                raise RuntimeError('Entrenamiento aplazado para conservar 512 MiB.')
            optimizer.zero_grad(set_to_none=True)
            loss=criterion(model(vectors.to(device)),truth.to(device))
            loss.backward(); optimizer.step()
            train_loss+=float(loss.detach())*len(truth)
        validation,values=validate()
        accuracy=float((values.argmax(1)==vy).mean())
        if validation<best:
            best=validation; stale=0
            best_weights={k:value.detach().cpu().clone() for k,value in model.state_dict().items()}
        else: stale+=1
        state=dict(identidad=identity,epoch=epoch+1,model=model.state_dict(),optimizer=optimizer.state_dict(),
                   best=best,weights=best_weights,stale=stale,rng=torch.get_rng_state())
        temporary=temporary_for(checkpoint); torch.save(state,temporary); commit(temporary,checkpoint)
        row=dict(epoca=epoch+1,perdida_train=train_loss/len(y),perdida_val=validation,exactitud_val=accuracy)
        history.append(row)
        atomic_json(output/'estado.json',dict(pid=os.getpid(),dispositivo=device,fase='entrenando',**row),critical=False)
        print(json.dumps(row),flush=True)
        if stale>=8: break
    model.load_state_dict(best_weights)
    _,values=validate()
    predicted=values.argmax(1)
    report,matrix=classification(vy,predicted,labels)
    candidates=[]
    for threshold in np.arange(.5,1,.01):
        for margin in (.05,.1,.15,.25,.35,.45,.55):
            ranked=np.sort(values,axis=1)
            accepted=(ranked[:,-1]>=threshold)&(ranked[:,-1]-ranked[:,-2]>=margin)&(predicted!=unknown)
            if accepted.any() and accepted[vy==unknown].mean()<=.05 and (predicted[accepted]==vy[accepted]).mean()>=.95:
                candidates.append((int(accepted.sum()),float(threshold),margin))
    _,threshold,margin=max(candidates) if candidates else (0,None,None)
    ranked=np.sort(values,axis=1)
    accepted=(ranked[:,-1]>=threshold)&(ranked[:,-1]-ranked[:,-2]>=margin)&(predicted!=unknown) if candidates else np.zeros(len(vy),dtype=bool)
    metrics=dict(architecture='efficientnetb0-mlp-balanceado',device=device,particion='val',samples=len(vy),
        accuracy=report['accuracy'],classification=report,confusion_matrix=dict(labels=labels,counts=matrix),
        coverage=float(accepted.mean()),accepted_count=int(accepted.sum()),
        accepted_accuracy=float((predicted[accepted]==vy[accepted]).mean()) if accepted.any() else None,
        unknown_samples=int((vy==unknown).sum()),unknown_false_accept_rate=float(accepted[vy==unknown].mean()),
        threshold=threshold,margin=margin,training_seconds=time.perf_counter()-started,publicable=False,
        identidad=identity,historial=history,originales_train=len(splits['train']),aumentos=len(splits['train']),
        nota='Características ImageNet congeladas reutilizadas. No se leyó ni evaluó test. Validación exploratoria.')
    atomic_json(output/'metrics.json',metrics)
    atomic_json(output/'estado.json',dict(pid=os.getpid(),fase='completado',accuracy=report['accuracy']))
    print(json.dumps({k:metrics[k] for k in ('accuracy','coverage','accepted_count','accepted_accuracy')}),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('datos','dataset','fuente','salida'): parser.add_argument(name,type=Path)
    args=parser.parse_args()
    with (args.datos/'ciclo.lock').open('a+b') as lock:
        lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        with single_writer(args.salida):
            run(args.datos,args.dataset,args.fuente,args.salida)
