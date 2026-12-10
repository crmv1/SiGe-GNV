"""Compara por validación un MLP con una sola estrategia de balanceo."""
import argparse, hashlib, json, msvcrt, os, time
from pathlib import Path
import numpy as np
import torch
from torch import nn
from io_entrenamiento import atomic_json, commit, single_writer, temporary_for
from metricas_ligeras import classification, UNKNOWN
from recursos import inference_device, local_resources


def run(args):
    started=time.perf_counter(); torch.manual_seed(41); torch.set_num_threads(2)
    raw=(args.dataset/'splits.json').read_bytes(); splits=json.loads(raw); labels=splits['labels']; unknown=labels.index(UNKNOWN)
    digest=hashlib.sha256(raw).hexdigest()
    ident=json.loads((args.source/'cache-identidad.json').read_bytes())
    if ident.get('particiones')!=digest or ident.get('arquitectura')!=args.architecture:
        raise ValueError('Caché y particiones/arquitectura no coinciden.')
    width={'efficientnetb0':1280,'mobilenetv2':1280,'mobilenetv3':1024}[args.architecture]
    output=args.output; output.mkdir(parents=True,exist_ok=True)
    identity={'particiones':digest,'arquitectura':args.architecture,'cabeza':'layernorm-256-relu-dropout03-v2',
              'balanceo':args.strategy,'muestreo_reemplazo':args.strategy=='sampler',
              'pesos_clase_raiz_inversa':args.strategy=='class_weights','lr':args.lr,
              'scheduler':'ReduceLROnPlateau-factor0.5-patience3','augment':'espejo+brillo08pct-train-only',
              'mixed_precision':'cuda-fp16' if args.precision_mixta else 'off'}
    device=inference_device(torch,requested='cuda')
    def pack(part, use_aug=False):
        prefix=f'{part}_original'; blocks=[args.source/'cache'/f'{prefix}_{i}.pt' for i in range(len(splits[part]))]
        if use_aug: blocks += [args.source/'cache'/f'train_aug_{i}.pt' for i in range(len(splits['train']))]
        target=output/('train.npy' if part=='train' else 'val.npy')
        count=len(blocks)
        if target.is_file():
            mat=np.load(target,mmap_mode='r')
            if mat.shape!=(count,width): raise ValueError(f'Memmap incompatible: {target}')
            return mat
        temp=temporary_for(target); mat=np.lib.format.open_memmap(temp,mode='w+',dtype=np.float32,shape=(count,width))
        for i,path in enumerate(blocks):
            if local_resources(args.dataset)['ram_libre'] < 512*1024**2: raise RuntimeError('RAM libre <512 MiB; checkpoint preservado.')
            if not path.is_file(): raise FileNotFoundError(f'Caché incompleta: {path}')
            tensor=torch.load(path,map_location='cpu',weights_only=True)
            if tuple(tensor.shape)!=(1,width): raise ValueError(f'Forma incompatible: {path}')
            mat[i]=tensor[0].numpy(); del tensor
        mat.flush(); del mat; commit(temp,target)
        return np.load(target,mmap_mode='r')
    x=pack('train',True); v=pack('val')
    y=torch.tensor([labels.index(r['modelo']) for r in splits['train']]*2,dtype=torch.long)
    vy=np.asarray([labels.index(r['modelo']) for r in splits['val']],dtype=np.int64)
    class Features(torch.utils.data.Dataset):
        def __len__(self): return len(y)
        def __getitem__(self,i): return torch.from_numpy(np.array(x[i],copy=True)),y[i]
    counts=y.bincount(minlength=len(labels)).float()
    if args.strategy=='sampler':
        sampler=torch.utils.data.WeightedRandomSampler((1/counts)[y],len(y),replacement=True)
        loader=torch.utils.data.DataLoader(Features(),batch_size=16,sampler=sampler,num_workers=0)
        weights=None
    else:
        loader=torch.utils.data.DataLoader(Features(),batch_size=16,shuffle=True,num_workers=0)
        weights=counts.rsqrt().to(device)
    model=nn.Sequential(nn.LayerNorm(width),nn.Linear(width,256),nn.ReLU(),nn.Dropout(.3),nn.Linear(256,len(labels))).to(device)
    optimizer=torch.optim.AdamW(model.parameters(),lr=args.lr,weight_decay=.01)
    scaler=torch.amp.GradScaler('cuda',enabled=(device=='cuda' and args.precision_mixta))
    criterion=nn.CrossEntropyLoss(weight=weights,label_smoothing=.05)
    scheduler=torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer,mode='min',factor=.5,patience=3,min_lr=1e-5)
    checkpoint=output/'entrenamiento.pt'; best=float('inf'); best_weights=None; stale=0; begin=0
    if checkpoint.is_file():
        state=torch.load(checkpoint,map_location='cpu',weights_only=True)
        if state['identity']!=identity: raise ValueError('Checkpoint de estrategia/configuración distinta.')
        model.load_state_dict(state['model']); optimizer.load_state_dict(state['optimizer']); scheduler.load_state_dict(state['scheduler'])
        if 'scaler' in state: scaler.load_state_dict(state['scaler'])
        best,best_weights,stale,begin=state['best'],state['best_weights'],state['stale'],state['epoch']; torch.set_rng_state(state['rng'])
    def validate():
        model.eval(); probs=[]; total=0.
        with torch.no_grad():
            for off in range(0,len(v),16):
                vec=torch.from_numpy(np.array(v[off:off+16],copy=True)).to(device); truth=torch.tensor(vy[off:off+16],device=device)
                with torch.autocast('cuda',dtype=torch.float16,enabled=(device=='cuda' and args.precision_mixta)):
                    logits=model(vec)
                logits=logits.float(); total+=float(criterion(logits,truth))*len(truth); probs.extend(logits.softmax(1).cpu().numpy())
        return total/len(vy),np.asarray(probs)
    history=[]
    for epoch in range(begin,args.epochs):
        model.train(); train_loss=0.
        for vec,truth in loader:
            if local_resources(args.dataset)['ram_libre']<512*1024**2: raise RuntimeError('RAM libre <512 MiB; checkpoint preservado.')
            optimizer.zero_grad(set_to_none=True)
            with torch.autocast('cuda',dtype=torch.float16,enabled=(device=='cuda' and args.precision_mixta)):
                logits=model(vec.to(device))
            loss=criterion(logits.float(),truth.to(device)); scaler.scale(loss).backward(); scaler.step(optimizer); scaler.update()
            train_loss+=float(loss.detach())*len(truth)
        val_loss,probs=validate(); scheduler.step(val_loss); pred=probs.argmax(1); acc=float((pred==vy).mean())
        if val_loss<best:
            best=val_loss; stale=0; best_weights={k:v.detach().cpu().clone() for k,v in model.state_dict().items()}
        else: stale+=1
        state={'identity':identity,'epoch':epoch+1,'model':model.state_dict(),'optimizer':optimizer.state_dict(),
               'scheduler':scheduler.state_dict(),'scaler':scaler.state_dict(),'best':best,'best_weights':best_weights,'stale':stale,'rng':torch.get_rng_state()}
        tmp=temporary_for(checkpoint); torch.save(state,tmp); commit(tmp,checkpoint)
        record={'epoch':epoch+1,'train_loss':train_loss/len(y),'val_loss':val_loss,'val_accuracy':acc,'lr':optimizer.param_groups[0]['lr']}
        history.append(record); atomic_json(output/'estado.json',{'pid':os.getpid(),'stage':'training',**record},critical=False)
        print(json.dumps(record),flush=True)
        if stale>=8: break
    model.load_state_dict(best_weights); _,probs=validate(); pred=probs.argmax(1); report,matrix=classification(vy,pred,labels)
    best_gate=[]
    for threshold in np.arange(.5,1,.01):
        for margin in (.05,.1,.15,.25,.35,.45,.55):
            rank=np.sort(probs,axis=1); accept=(rank[:,-1]>=threshold)&((rank[:,-1]-rank[:,-2])>=margin)&(pred!=unknown)
            if accept.any() and accept[vy==unknown].mean()<=.05 and (pred[accept]==vy[accept]).mean()>=.95:
                best_gate.append((int(accept.sum()),float(threshold),float(margin)))
    accepted,threshold,margin=max(best_gate) if best_gate else (0,None,None)
    rank=np.sort(probs,axis=1); mask=(rank[:,-1]>=threshold)&((rank[:,-1]-rank[:,-2])>=margin)&(pred!=unknown) if best_gate else np.zeros(len(vy),bool)
    metrics={'architecture':args.architecture,'strategy':args.strategy,'partition':'val','samples':len(vy),'accuracy':report['accuracy'],
      'macro_f1':report['macro avg']['f1-score'],'classification':report,'confusion_matrix':{'labels':labels,'counts':matrix},
      'coverage':float(mask.mean()),'accepted_count':int(mask.sum()),'accepted_accuracy':float((pred[mask]==vy[mask]).mean()) if mask.any() else None,
      'unknown_samples':int((vy==unknown).sum()),'unknown_false_accept_rate':float(mask[vy==unknown].mean()),
      'threshold':threshold,'margin':margin,'training_seconds':time.perf_counter()-started,'history':history,'mixed_precision':identity['mixed_precision'],
      'n_train_original':len(splits['train']),'augmentation_train_only':True,'test_read':False,'publicable':False,'identity':identity}
    atomic_json(output/'metrics.json',metrics); atomic_json(output/'estado.json',{'pid':os.getpid(),'stage':'complete','accuracy':report['accuracy']})
    print(json.dumps({k:metrics[k] for k in ('architecture','strategy','accuracy','macro_f1','coverage','accepted_accuracy')},ensure_ascii=False),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('dataset',type=Path); p.add_argument('source',type=Path); p.add_argument('output',type=Path)
    p.add_argument('--architecture',choices=('mobilenetv2','mobilenetv3','efficientnetb0'),required=True)
    p.add_argument('--strategy',choices=('sampler','class_weights'),required=True); p.add_argument('--epochs',type=int,default=40); p.add_argument('--lr',type=float,default=.0003)
    p.add_argument('--precision-mixta',action='store_true')
    a=p.parse_args()
    with ((Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'/'ciclo.lock')).open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:
            print(json.dumps({'stage':'lock_busy','lock':str(Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'/'ciclo.lock'),'error':str(exc)}),flush=True)
            raise SystemExit(75)
        try:
            with single_writer(a.output): run(a)
        finally:
            lock.seek(0); msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
