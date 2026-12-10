"""Evalúa candidatos torchvision en CUDA sobre particiones ya auditadas."""
import argparse
import hashlib
import json
import os
import time
import zipfile
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from metricas_ligeras import UNKNOWN, classification
from recursos import inference_batch, inference_device, local_resources
from io_entrenamiento import atomic_json,commit,single_writer,temporary_for


def record_status(args,phase,**values):
    target=args.salida/'estado-entrenamiento.json'
    atomic_json(target,dict(pid=os.getpid(),arquitectura=args.arquitectura,
        dispositivo='cuda',fase=phase,actualizado=time.time(),**values),critical=False)


def adjust_backbone(args,extractor,head,prep,splits,labels,device,batch,loss):
    """Afina los últimos bloques; validación selecciona el checkpoint."""
    import torch
    from PIL import ImageEnhance,ImageOps
    checkpoint=args.salida/'ajuste-backbone.pt'
    for block in list(extractor.features.children())[-2:]:
        block.requires_grad_(True)
    parameters=[p for p in [*extractor.parameters(),*head.parameters()] if p.requires_grad]
    optimizer=torch.optim.Adam(parameters,lr=getattr(args,'lr_backbone',1e-5))
    start,best,best_state=0,float('inf'),None
    split_digest=hashlib.sha256((args.dataset/'splits.json').read_bytes()).hexdigest()
    if checkpoint.is_file():
        state=torch.load(checkpoint,map_location='cpu',weights_only=True)
        if state.get('particiones')!=split_digest or state.get('arquitectura')!=args.arquitectura:
            raise ValueError('El ajuste de backbone pertenece a otro conjunto o arquitectura.')
        extractor.load_state_dict(state['extractor'])
        head.load_state_dict(state['head'])
        optimizer.load_state_dict(state['optimizer'])
        start,best,best_state=state['epoch'],state['loss'],state['best']
        torch.set_rng_state(state['rng'])
    def inputs(rows,augment):
        photos=[]
        for row in rows:
            with Image.open(args.dataset/row['path']) as image:
                photo=image.convert('RGB')
                if augment:
                    if torch.rand(1).item()<.5:
                        photo=ImageOps.mirror(photo)
                    photo=ImageEnhance.Brightness(photo).enhance(.85+.3*torch.rand(1).item())
                photos.append(prep(photo))
        return torch.stack(photos).to(device)
    if start==0:
        # Keep the frozen baseline when fine-tuning makes validation worse.
        extractor.eval()
        head.eval()
        total=0.
        with torch.no_grad():
            for offset in range(0,len(splits['val']),batch):
                rows=splits['val'][offset:offset+batch]
                truth=torch.tensor([labels.index(row['modelo']) for row in rows],device=device)
                total+=float(loss(head(extractor(inputs(rows,False))),truth))*len(rows)
        best=total/len(splits['val'])
        best_state=dict(extractor={k:v.detach().cpu().clone() for k,v in extractor.state_dict().items()},
                        head={k:v.detach().cpu().clone() for k,v in head.state_dict().items()})
        print(f'Base antes de ajuste; pérdida validación {best:.4f}',flush=True)
    for epoch in range(start,args.ajustar_backbone):
        extractor.eval()
        head.train()
        order=torch.randperm(len(splits['train'])).tolist()
        for offset in range(0,len(order),batch):
            available=local_resources(args.dataset)['ram_libre']
            if available is not None and available<512*1024**2:
                raise RuntimeError('Ajuste aplazado para conservar 512 MiB de RAM libre.')
            rows=[splits['train'][i] for i in order[offset:offset+batch]]
            truth=torch.tensor([labels.index(row['modelo']) for row in rows],device=device)
            optimizer.zero_grad(set_to_none=True)
            loss(head(extractor(inputs(rows,True))),truth).backward()
            optimizer.step()
        head.eval()
        total=0
        with torch.no_grad():
            for offset in range(0,len(splits['val']),batch):
                rows=splits['val'][offset:offset+batch]
                truth=torch.tensor([labels.index(row['modelo']) for row in rows],device=device)
                total+=float(loss(head(extractor(inputs(rows,False))),truth))*len(rows)
        validation=total/len(splits['val'])
        if validation<best:
            best=validation
            best_state=dict(extractor={k:v.detach().cpu().clone() for k,v in extractor.state_dict().items()},
                            head={k:v.detach().cpu().clone() for k,v in head.state_dict().items()})
        temporary=temporary_for(checkpoint)
        torch.save(dict(epoch=epoch+1,loss=best,best=best_state,particiones=split_digest,arquitectura=args.arquitectura,
                        extractor=extractor.state_dict(),head=head.state_dict(),
                        optimizer=optimizer.state_dict(),rng=torch.get_rng_state()),temporary)
        commit(temporary,checkpoint)
        print(f'Ajuste backbone {epoch+1}/{args.ajustar_backbone}; pérdida validación {validation:.4f}',flush=True)
        record_status(args,'ajuste_fino',epoca=epoch+1,epocas=args.ajustar_backbone,perdida_validacion=validation)
    extractor.load_state_dict(best_state['extractor'])
    head.load_state_dict(best_state['head'])
    extractor.requires_grad_(False).eval()
    head.eval()


def run(args):
    args.ajustar_backbone=getattr(args,'ajustar_backbone',0)
    available=local_resources(args.dataset)['ram_libre']
    memory_min=768 if getattr(args,'memoria_reducida',False) else 1536
    if available is not None and available<memory_min*1024**2:
        raise RuntimeError(f'Entrenamiento aplazado: quedan menos de {memory_min} MiB de RAM libre.')
    import torch
    from torch import nn
    from torchvision import models

    started=time.perf_counter()
    torch.set_num_threads(2)
    torch.manual_seed(42)
    device=inference_device(torch,requested='cuda')
    split_bytes=(args.dataset/'splits.json').read_bytes()
    splits=json.loads(split_bytes.decode('utf8'))
    labels=splits['labels']
    unknown=labels.index(UNKNOWN)
    parts=('train','val','test')
    if any(row.get('estado_etiqueta') in ('provisional_ia','alta_confianza_ia') for part in ('val','test') for row in splits[part]):
        raise ValueError('Las pseudoetiquetas solo se permiten en entrenamiento.')
    hashes=[{row['sha256'] for row in splits[part] if row.get('sha256')} for part in parts]
    if any(group & previous for i,group in enumerate(hashes) for previous in hashes[:i]):
        raise ValueError('Filtración de SHA-256 entre particiones.')
    for key in ('grupo','path'):
        groups=[{row[key] for row in splits[part]} for part in parts]
        if any(group & previous for i,group in enumerate(groups) for previous in groups[:i]):
            raise ValueError(f'Filtración en las particiones: {key}')
    if {row['modelo'] for row in splits['train']}!=set(labels) or not splits['val']:
        raise ValueError('Entrenamiento requiere todas las clases y una validación no vacía.')
    checkpoint=args.salida/'entrenamiento.pt'
    experimental=getattr(args,'solo_validacion',False)
    identity=dict(particiones=hashlib.sha256(split_bytes).hexdigest(),arquitectura=args.arquitectura,
                  version_entrenador='cache-separada-ajuste-v2',lr=getattr(args,'lr',.001),
                  lr_backbone=getattr(args,'lr_backbone',1e-5))
    if args.ajustar_backbone:
        identity['ajuste_backbone']=args.ajustar_backbone
    if experimental:
        identity['protocolo']='validacion-balanceada-v1'
    if getattr(args,'precision_mixta',False):
        identity['precision_mixta']='cuda-fp16'
    state=None
    if args.reanudar:
        state=torch.load(checkpoint,map_location='cpu',weights_only=True)
        if state['identidad']!=identity or state['epoca']>args.epochs:
            raise ValueError('El checkpoint no corresponde a la arquitectura, las particiones o el máximo de épocas.')
    else:
        args.salida.mkdir(parents=True,exist_ok=True)
        if checkpoint.is_file():
            raise ValueError('Existe checkpoint: utilizar --reanudar para conservar el entrenamiento.')
    cache_identity=args.salida/'cache-identidad.json'
    if cache_identity.is_file() and json.loads(cache_identity.read_bytes())!=identity:
        raise ValueError('La caché pertenece a otra configuración.')
    atomic_json(cache_identity,identity)
    constructors={
        'mobilenetv2':(models.mobilenet_v2,models.MobileNet_V2_Weights.DEFAULT),
        'mobilenetv3':(models.mobilenet_v3_small,models.MobileNet_V3_Small_Weights.DEFAULT),
        'efficientnetb0':(models.efficientnet_b0,models.EfficientNet_B0_Weights.DEFAULT)}
    constructor,weights=constructors[args.arquitectura]
    extractor=constructor(weights=weights)
    # Conserva las etapas no supervisadas por el corpus local.
    width=extractor.classifier[-1].in_features
    extractor.classifier[-1]=nn.Identity()
    extractor.eval().to(device).requires_grad_(False)
    prep=weights.transforms()
    batch=inference_batch(torch,device,4,16)
    if getattr(args,'memoria_reducida',False):
        batch=1
    print(f'Entrenamiento candidato {args.arquitectura}, CUDA, lote de extracción {batch}.',flush=True)
    record_status(args,'extraccion',epocas_cabeza=args.epochs,epocas_ajuste=args.ajustar_backbone,
        fotografias={part:{label:sum(r['modelo']==label for r in splits[part]) for label in labels} for part in parts})

    cache_dir=args.salida/'cache'
    cache_dir.mkdir(exist_ok=True)

    def features(part, augment=False, adjusted=False):
        rows=splits[part]
        blocks=[]
        block_idx=0
        with torch.inference_mode():
            for offset in range(0,len(rows),batch):
                if offset%100==0:
                    record_status(args,'extraccion',particion=part,aumentada=augment,ajustada=adjusted,
                        procesadas=offset,total=len(rows),lote=batch)
                available=local_resources(args.dataset)['ram_libre']
                if available is not None and available<512*1024**2:
                    raise RuntimeError('Extracción aplazada para conservar 512 MiB de RAM libre; no se publica ningún modelo.')
                block_path=cache_dir/f'{part}_{"fine" if adjusted else "aug" if augment else "original"}_{block_idx}.pt'
                if block_path.is_file() and zipfile.is_zipfile(block_path):
                    blocks.append((block_path,len(rows[offset:offset+batch])))
                    block_idx+=1
                    continue
                inputs=[]
                for row in rows[offset:offset+batch]:
                    with Image.open(args.dataset/row['path']) as image:
                        photo=image.convert('RGB')
                        if augment:
                            from PIL import ImageEnhance, ImageOps
                            photo=ImageEnhance.Brightness(ImageOps.mirror(photo)).enhance(1.08)
                        inputs.append(prep(photo))
                batch_tensor=torch.stack(inputs).to(device)
                if getattr(args,'precision_mixta',False) and device=='cuda':
                    with torch.autocast('cuda',dtype=torch.float16): block=extractor(batch_tensor)
                else:
                    block=extractor(batch_tensor)
                block=block.float().cpu()
                block_temporary=temporary_for(block_path)
                torch.save(block,block_temporary)
                commit(block_temporary,block_path)
                blocks.append((block_path,len(rows[offset:offset+batch])))
                block_idx+=1
        if 'block' in locals():
            del block
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        labels_list=[labels.index(row['modelo']) for row in rows]
        return blocks,torch.tensor(labels_list)

    def load_blocks(block_list):
        signature=hashlib.sha256(json.dumps([(str(p),n) for p,n in block_list]).encode()).hexdigest()[:16]
        target=cache_dir/f'features-{signature}.npy'
        count_total=sum(n for _,n in block_list)
        if target.is_file():
            matrix=np.load(target,mmap_mode='r')
            if matrix.shape!=(count_total,width):
                raise ValueError('Matriz de características incompatible.')
            return matrix
        temporary=temporary_for(target)
        matrix=np.lib.format.open_memmap(temporary,mode='w+',dtype=np.float32,shape=(count_total,width))
        offset=0
        for path,count in block_list:
            available=local_resources(args.dataset)['ram_libre']
            if available is not None and available<512*1024**2:
                raise RuntimeError('Empaquetado aplazado para conservar 512 MiB de RAM libre.')
            chunk=torch.load(path,weights_only=True)
            if chunk.shape!=(count,width):
                raise ValueError(f'Caché incompatible: {path}')
            matrix[offset:offset+count]=chunk.numpy()
            offset+=count
            del chunk
        matrix.flush()
        del matrix
        commit(temporary,target)
        return np.load(target,mmap_mode='r')

    class DiskFeatures(torch.utils.data.Dataset):
        def __init__(self,matrix,truth):
            self.matrix,self.truth=matrix,truth
        def __len__(self):
            return len(self.truth)
        def __getitem__(self,index):
            return torch.from_numpy(np.array(self.matrix[index],copy=True)),self.truth[index]

    train_blocks,train_y=features('train')
    val_blocks,val_y=features('val')
    evaluate_test=not experimental or getattr(args,'evaluar_prueba',False)
    if evaluate_test:
        test_blocks,test_y=features('test')
    if experimental:
        aug_blocks,_=features('train',augment=True)
        train_blocks=train_blocks+aug_blocks
        train_y=torch.cat((train_y,train_y))
    # Liberar el extractor y la cache de CUDA antes de entrenar la cabeza.
    if not args.ajustar_backbone:
        del extractor
    else:
        extractor.to('cpu')
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    train_x=load_blocks(train_blocks)
    val_x=load_blocks(val_blocks)
    test_x=load_blocks(test_blocks) if evaluate_test else None
    train=(train_x,train_y)
    val=(val_x,val_y)
    test=(test_x,test_y) if evaluate_test else None
    head=nn.Linear(width,len(labels)).to(device)
    weights=None
    if experimental:
        weights=train[1].bincount(minlength=len(labels)).float().rsqrt().to(device)
    loss=nn.CrossEntropyLoss(weight=weights)
    optimizer=torch.optim.Adam(head.parameters(),lr=getattr(args,'lr',.001),weight_decay=1e-4)
    batches=torch.utils.data.DataLoader(DiskFeatures(*train),batch_size=getattr(args,'lote_cabeza',16),shuffle=True,num_workers=0)

    def scores(features):
        values=[]
        with torch.no_grad():
            for index in range(len(features)):
                vector=torch.from_numpy(np.array(features[index:index+1],copy=True)).to(device)
                values.append(head(vector).softmax(1).cpu().numpy()[0])
        return np.asarray(values)

    def validation_loss():
        total=0.
        with torch.no_grad():
            for vector,truth in torch.utils.data.DataLoader(DiskFeatures(*val),batch_size=1,num_workers=0):
                total+=float(loss(head(vector.to(device)),truth.to(device)))
        return total/len(val[1])

    best=float('inf')
    best_head=None
    start_epoch=0
    stale=0
    if state:
        head.load_state_dict(state['cabeza'])
        optimizer.load_state_dict(state['optimizador'])
        torch.set_rng_state(state['rng'])
        best,best_head,start_epoch=state['perdida'],state['mejor_cabeza'],state['epoca']
        del state
    for epoch in range(start_epoch,args.epochs):
        for vectors,truth in batches:
            available=local_resources(args.dataset)['ram_libre']
            if available is not None and available<512*1024**2:
                raise RuntimeError('Cabeza aplazada para conservar 512 MiB de RAM libre.')
            optimizer.zero_grad(set_to_none=True)
            loss(head(vectors.to(device)),truth.to(device)).backward()
            optimizer.step()
        evaluation=validation_loss()
        validation_accuracy=float((scores(val[0]).argmax(1)==val[1].numpy()).mean())
        if evaluation<best:
            best=evaluation
            best_head={key:value.detach().cpu().clone() for key,value in head.state_dict().items()}
            stale=0
        else:
            stale+=1
        staged=temporary_for(checkpoint)
        torch.save(dict(identidad=identity,epoca=epoch+1,cabeza=head.state_dict(),
                   optimizador=optimizer.state_dict(),rng=torch.get_rng_state(),
                   perdida=best,mejor_cabeza=best_head),staged)
        commit(staged,checkpoint)
        print(f'Cabeza {epoch+1}/{args.epochs}; pérdida validación {evaluation:.4f}; exactitud validación {validation_accuracy:.4f}',flush=True)
        record_status(args,'cabeza',epoca=epoch+1,epocas=args.epochs,perdida_validacion=evaluation,exactitud_validacion=validation_accuracy)
        if stale>=getattr(args,'paciencia',7):
            break
    best_target=args.salida/'best-head.pt'
    best_temporary=temporary_for(best_target)
    torch.save(best_head,best_temporary)
    commit(best_temporary,best_target)
    head.load_state_dict(best_head)
    if args.ajustar_backbone:
        del batches,train,train_x
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        extractor.to(device)
        adjust_backbone(args,extractor,head,prep,splits,labels,device,getattr(args,'lote_ajuste',2),loss)
        best_temporary=temporary_for(best_target)
        torch.save(head.state_dict(),best_temporary)
        commit(best_temporary,best_target)
        val_blocks,val_y=features('val',adjusted=True)
        val=(load_blocks(val_blocks),val_y)
        if evaluate_test:
            test_blocks,test_y=features('test',adjusted=True)
            test=(load_blocks(test_blocks),test_y)

    def gate(values, threshold, margin):
        ranked=np.sort(values,axis=1)
        return (ranked[:,-1]>=threshold)&(ranked[:,-1]-ranked[:,-2]>=margin)&(values.argmax(axis=1)!=unknown)

    validation=scores(val[0])
    truth=val[1].numpy()
    predicted=validation.argmax(axis=1)
    candidates=[]
    previous_grid_coverage=0
    for percent in range(50 if experimental else 65,100):
        threshold=percent/100
        margins=(.05,.10,.15,.25,.35,.45,.55) if experimental else (.15,.25,.35,.45,.55)
        for margin in margins:
            take=gate(validation,threshold,margin)
            if (truth==unknown).any() and take.any() and take[truth==unknown].mean()<=getattr(args,'far_max',.05) and (predicted[take]==truth[take]).mean()>=getattr(args,'precision_minima',.95):
                candidates.append((int(take.sum()),float(threshold),margin))
                if percent>=65 and margin>=.15:
                    previous_grid_coverage=max(previous_grid_coverage,int(take.sum()))
    validation_ok=bool(candidates)
    _,threshold,margin=max(candidates) if validation_ok else (0,None,None)
    test_requested=getattr(args,'evaluar_prueba',False)
    evaluated=val if experimental and not test_requested else test
    values=scores(evaluated[0])
    predicted=values.argmax(axis=1)
    truth=evaluated[1].numpy()
    take=gate(values,threshold,margin) if validation_ok else np.zeros(len(truth),dtype=bool)
    class_metrics,confusion=classification(truth,predicted,labels)
    report=dict(architecture=args.arquitectura,framework='torchvision',device=device,
        ajuste_backbone_epocas=args.ajustar_backbone,
        checkpoint_backbone='ajuste-backbone.pt' if args.ajustar_backbone else None,
        configuracion=dict(lr=getattr(args,'lr',.001),lr_backbone=getattr(args,'lr_backbone',1e-5),
            precision_minima=getattr(args,'precision_minima',.95),far_max=getattr(args,'far_max',.05),
            size=list(prep.crop_size),num_workers=0,memoria_seguridad_mib=512),
        almacenamiento='memmap_disco',batch_cabeza=getattr(args,'lote_cabeza',16),batch_ajuste=getattr(args,'lote_ajuste',2),
        precision_mixta=bool(getattr(args,'precision_mixta',False)),
        particion='val' if experimental and not test_requested else 'test',
        validation_eligible=validation_ok,
        sugerencias_validacion_malla_anterior=previous_grid_coverage,
        sugerencias_validacion_malla_ampliada=max(candidates)[0] if validation_ok else 0,
        training_seconds=time.perf_counter()-started,accuracy=float((predicted==truth).mean()),samples=len(truth),
        accepted_count=int(take.sum()),accepted_accuracy=float((predicted[take]==truth[take]).mean()) if take.any() else None,
        coverage=float(take.mean()),abstention_rate=float((~take).mean()),threshold=threshold,margin=margin,
        known_samples=int((truth!=unknown).sum()),
        known_coverage=float(take[truth!=unknown].mean()) if (truth!=unknown).any() else None,
        unknown_false_accept_count=int(take[truth==unknown].sum()),
        unknown_samples=int((truth==unknown).sum()),unknown_false_accept_rate=float(take[truth==unknown].mean()) if (truth==unknown).any() else None,
        clases_sin_evaluacion=[labels[i] for i in range(len(labels)) if not (truth==i).any()],
        classification=class_metrics,
        confusion_matrix=dict(labels=labels,counts=confusion))
    target=args.salida/('test-metrics.json' if test_requested else 'metrics.json')
    atomic_json(target,report)
    record_status(args,'completado',metricas=str(target),particion=report['particion'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset',type=Path)
    parser.add_argument('salida',type=Path)
    parser.add_argument('--arquitectura',choices=('mobilenetv2','mobilenetv3','efficientnetb0'),required=True)
    parser.add_argument('--epochs',type=int,default=25,choices=range(1,51))
    parser.add_argument('--reanudar',action='store_true')
    parser.add_argument('--solo-validacion',action='store_true')
    parser.add_argument('--evaluar-prueba',action='store_true')
    parser.add_argument('--memoria-reducida',action='store_true')
    parser.add_argument('--lr',type=float,default=.001)
    parser.add_argument('--lr-backbone',type=float,default=1e-5)
    parser.add_argument('--paciencia',type=int,default=7)
    parser.add_argument('--precision-minima',type=float,default=.95)
    parser.add_argument('--far-max',type=float,default=.05)
    parser.add_argument('--lote-cabeza',type=int,default=16,choices=(1,2,4,8,16,32))
    parser.add_argument('--lote-ajuste',type=int,default=2,choices=(1,2,4))
    parser.add_argument('--ajustar-backbone',type=int,default=0,choices=range(0,11))
    parser.add_argument('--precision-mixta',action='store_true')
    arguments=parser.parse_args()
    with single_writer(arguments.salida):
        print(f'Inicio PID {os.getpid()}, arquitectura {arguments.arquitectura}, hora {time.time()}',flush=True)
        run(arguments)
