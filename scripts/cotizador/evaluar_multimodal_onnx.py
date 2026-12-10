"""Compara SmolVLM ONNX con señales archivadas sobre grupos de prueba."""
import argparse
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

from recursos import local_resources


def sample(root, limit):
    splits=json.loads((root/'particiones.json').read_bytes())
    excluded={row['grupo'] for part in ('train','val') for row in splits[part]}
    selected={}
    for row in sorted(splits['test'],key=lambda row:row.get('sha256','')):
        if row.get('revisada')=='si' and row['grupo'] not in excluded and Path(row['archivo']).is_file():
            selected.setdefault(row['grupo'],row)
    by_label={}
    for row in selected.values():
        by_label.setdefault(row['modelo'],[]).append(row)
    return [items[i] for i in range(limit) for _,items in sorted(by_label.items()) if i<len(items)]


def saved_signals(root, rows):
    keys={row['sha256'] for row in rows}
    signals={sha:{} for sha in keys}
    for name in ('clip','siglip','deteccion'):
        with closing(sqlite3.connect((root/f'{name}.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
            query='SELECT sha,vehiculos FROM deteccion' if name=='deteccion' else 'SELECT key,sugerencia FROM triage ORDER BY rowid'
            for key,value in db.execute(query):
                sha=key if name=='deteccion' else key.split(':')[1]
                if sha in signals:
                    signals[sha][name]=value
    return signals


def benchmark(root, model_name, limit, new_limit):
    base=root/'multimodal-onnx'
    model_path=Path((base/f'{model_name}.txt').read_text(encoding='utf8'))
    if (local_resources(root)['ram_libre'] or 0)<2*1024**3:
        print('Aplazado: menos de 2 GiB de RAM libre.',flush=True)
        return 75
    sys.path.insert(0,str(base/'runtime'))
    import numpy as np
    import psutil
    from PIL import Image, ImageOps
    import onnxruntime as ort
    from transformers import AutoConfig, AutoProcessor

    def vram():
        try:
            return int(subprocess.check_output(
                ['nvidia-smi','--query-gpu=memory.used','--format=csv,noheader,nounits'],
                text=True,timeout=3,creationflags=subprocess.CREATE_NO_WINDOW).splitlines()[0])
        except (OSError,ValueError,subprocess.SubprocessError):
            return None

    stop=threading.Event()
    proc=psutil.Process()
    ram=[]
    gpu=[]
    initial=vram()
    target=base/f'{model_name}-evaluacion.json'
    checkpoint=base/f'{model_name}-observaciones.jsonl'
    def monitor():
        while not stop.is_set():
            ram.append(proc.memory_info().rss)
            observed=vram()
            if observed is not None:
                gpu.append(observed)
            stop.wait(.25)
    monitor_thread=threading.Thread(target=monitor,daemon=True)
    monitor_thread.start()
    try:
        ort.preload_dlls()
        options=ort.SessionOptions()
        options.intra_op_num_threads=2
        options.inter_op_num_threads=1
        options.log_severity_level=3
        providers=[('CUDAExecutionProvider',{'gpu_mem_limit':str(2*1024**3),'arena_extend_strategy':'kSameAsRequested'})]
        sessions=[]
        for model in ('vision_encoder','embed_tokens','decoder_model_merged'):
            session=ort.InferenceSession(str(model_path/'onnx'/f'{model}_q4f16.onnx'),options,providers=providers)
            if session.get_providers()[0]!='CUDAExecutionProvider':
                raise RuntimeError(f'{model}: CUDA no se activó')
            sessions.append(session)
        vision,embed,decoder=sessions
        processor=AutoProcessor.from_pretrained(model_path,local_files_only=True)
        cfg=AutoConfig.from_pretrained(model_path,local_files_only=True)
        text=cfg.text_config
        labels=['Toyota Corolla','Toyota RAV4','__desconocido__']
        tokenizer=processor.tokenizer
        tokens=[tokenizer.encode(letter,add_special_tokens=False) for letter in ('A','B','C')]
        if any(len(item)!=1 for item in tokens):
            raise ValueError('Se requieren opciones de un solo token.')

        def run(session, values):
            types={'tensor(float16)':np.float16,'tensor(float)':np.float32,
                   'tensor(int64)':np.int64,'tensor(bool)':np.bool_}
            feeds={item.name:values[item.name].astype(types[item.type],copy=False) for item in session.get_inputs()}
            return session.run([session.get_outputs()[0].name],feeds)[0]

        rows=sample(root,limit)
        signals=saved_signals(root,rows)
        previous={}
        if checkpoint.is_file():
            for line in checkpoint.read_text(encoding='utf8').splitlines():
                try:
                    item=json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get('revision')==model_path.name:
                    previous[item['sha']]=item
        results=[]
        computed=0
        for row in rows:
            if row['sha256'] in previous:
                results.append(previous[row['sha256']])
                continue
            if new_limit and computed>=new_limit:
                continue
            start=time.perf_counter()
            with Image.open(row['archivo']) as image:
                photo=ImageOps.exif_transpose(image).convert('RGB')
                photo.thumbnail((512,512))
            prompt='Identify the main vehicle from the image. A: Toyota Corolla. B: Toyota RAV4. C: a different model or uncertain. Answer one letter:'
            message=[dict(role='user',content=[dict(type='image'),dict(type='text',text=prompt)])]
            formatted=processor.apply_chat_template(message,add_generation_prompt=True,tokenize=False)
            inputs=processor(text=formatted,images=[photo],return_tensors='np')
            ids=inputs['input_ids']
            features=run(vision,inputs)
            vectors=run(embed,inputs).copy()
            mask=ids==cfg.image_token_id
            vectors[mask]=features.reshape(-1,vectors.shape[-1])
            values=dict(inputs_embeds=vectors,attention_mask=inputs['attention_mask'],
                        position_ids=np.arange(ids.shape[-1],dtype=np.int64)[None,:],
                        use_cache_branch=np.array([False]),cache_position=np.arange(ids.shape[-1],dtype=np.int64))
            shape=(1,text.num_key_value_heads,0,text.hidden_size//text.num_attention_heads)
            for item in decoder.get_inputs():
                if item.name.startswith('past_key_values.'):
                    values[item.name]=np.empty(shape,dtype=np.float16)
            logits=run(decoder,values)[0,-1]
            chosen=int(np.argmax([logits[token[0]] for token in tokens]))
            results.append(dict(sha=row['sha256'],grupo=row['grupo'],verdad=row['modelo'],prediccion=labels[chosen],
                                segundos=round(time.perf_counter()-start,3),motores=signals[row['sha256']]))
            with checkpoint.open('a',encoding='utf8') as stream:
                stream.write(json.dumps(dict(revision=model_path.name,
                    rss_pico_mib=round(max(ram,default=proc.memory_info().rss)/1024**2,1),
                    vram_pico_global_mib=max(gpu) if gpu else None,**results[-1]),ensure_ascii=False)+'\n')
            computed+=1
            print(model_name,len(results),results[-1]['segundos'],flush=True)
    finally:
        stop.set()
        monitor_thread.join()
    if not results:
        raise ValueError('La muestra local no contiene archivos de prueba.')
    baseline={}
    for name in ('clip','siglip','deteccion'):
        measured=[item for item in results if name in item['motores']]
        if name=='deteccion':
            baseline[name]=dict(cobertura=len(measured),al_menos_un_vehiculo=sum(item['motores'][name]>0 for item in measured))
        else:
            baseline[name]=dict(cobertura=len(measured),aciertos=sum(
                (item['motores'][name] if item['motores'][name] in labels else labels[-1])==item['verdad']
                for item in measured))
    report=dict(modelo=model_name,revision=model_path.name,proveedor='CUDAExecutionProvider',
                n=len(results),aciertos=sum(item['verdad']==item['prediccion'] for item in results),
                muestra_completa=len(results)==len(rows),muestra_prevista=len(rows),
                comparacion=baseline,
                inferencias_de_esta_ejecucion=computed,
                matriz_confusion={label:{guess:sum(item['verdad']==label and item['prediccion']==guess
                    for item in results) for guess in labels} for label in labels},
                mediana_segundos=statistics.median(item['segundos'] for item in results),
                pico_rss_mib=round(max(ram)/1024**2,1),vram_global_inicial_mib=initial,
                pico_vram_global_mib=max(gpu) if gpu else None,resultados=results)
    staged=target.with_suffix('.tmp')
    staged.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    staged.replace(target)
    print({k:v for k,v in report.items() if k!='resultados'},flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('modelo',choices=('SmolVLM-256M-Instruct','SmolVLM2-256M-Video-Instruct'))
    parser.add_argument('--grupos-por-clase',type=int,choices=range(1,16),default=3)
    parser.add_argument('--nuevas-max',type=int,choices=range(1,46))
    args=parser.parse_args()
    os.environ.setdefault('USE_TF','0')
    raise SystemExit(benchmark(args.datos.resolve(),args.modelo,args.grupos_por_clase,args.nuevas_max))
