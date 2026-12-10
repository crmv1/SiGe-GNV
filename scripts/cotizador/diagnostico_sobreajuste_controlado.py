"""Control CPU: verifica mapeo etiqueta/caché y posibilidad de sobreajustar train."""
import hashlib,json,os,time
from pathlib import Path
import torch
from torch import nn


def main():
    repo=Path(__file__).resolve().parents[2]; dataset=repo/'docs/cotizador-dataset/prioritario-10-20261206-v5'
    source=dataset/'comparacion-v2/efficientnetb0'; split_raw=(dataset/'splits.json').read_bytes(); split=json.loads(split_raw)
    identity=json.loads((source/'cache-identidad.json').read_bytes())
    digest=hashlib.sha256(split_raw).hexdigest()
    if identity.get('particiones')!=digest or identity.get('arquitectura')!='efficientnetb0': raise SystemExit('Caché/split no coinciden.')
    labels=split['labels']; width=1280; chosen=[]; counts={m:0 for m in labels}
    for i,row in enumerate(split['train']):
        if counts[row['modelo']]>=6: continue
        path=source/'cache'/f'train_original_{i}.pt'
        if not path.is_file(): raise FileNotFoundError(path)
        tensor=torch.load(path,map_location='cpu',weights_only=True)
        if tuple(tensor.shape)!=(1,width): raise ValueError(f'Forma inválida {path}')
        chosen.append((tensor[0].float(),labels.index(row['modelo']),row['sha256'],row.get('estado_etiqueta')))
        counts[row['modelo']]+=1
        if all(n>=6 for n in counts.values()): break
    if any(n<6 for n in counts.values()): raise ValueError(f'Faltan muestras train por clase: {counts}')
    torch.manual_seed(17); torch.set_num_threads(1)
    x=torch.stack([v[0] for v in chosen]); y=torch.tensor([v[1] for v in chosen],dtype=torch.long)
    model=nn.Sequential(nn.LayerNorm(width),nn.Linear(width,128),nn.ReLU(),nn.Linear(128,len(labels)))
    opt=torch.optim.Adam(model.parameters(),lr=.01); loss_fn=nn.CrossEntropyLoss(); history=[]; start=time.perf_counter()
    for epoch in range(300):
        model.train(); opt.zero_grad(set_to_none=True); logits=model(x); loss=loss_fn(logits,y); loss.backward(); opt.step()
        with torch.no_grad(): acc=float((model(x).argmax(1)==y).float().mean())
        if epoch in (0,9,24,49,99,199,299): history.append({'epoch':epoch+1,'loss':float(loss.detach()),'train_accuracy':acc})
        if acc>=.99: break
    report={'date':time.time(),'dataset_sha256':digest,'architecture_features':'EfficientNetB0 torchvision DEFAULT frozen train_original cache',
      'device':'cpu','per_class':counts,'n':len(chosen),'final_train_accuracy':acc,'epochs':epoch+1,'final_loss':float(loss.detach()),
      'history':history,'selected_train_sha256':[v[2] for v in chosen],'selected_label_states':[v[3] for v in chosen],
      'val_read':False,'test_read':False,'purpose':'sanity check only; no quality/generalization claim'}
    out=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'/'dataset-mision-10-20261207'/'sobreajuste-controlado.json'
    tmp=out.with_suffix('.tmp');tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(tmp,out)
    print(json.dumps({k:report[k] for k in ('device','n','final_train_accuracy','epochs','final_loss','val_read','test_read')}))


if __name__=='__main__': main()
