"""Inferencia local del cotizador; servicio loopback, modelo congelado y sin DB."""
import argparse, io, json, os, threading, time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import joblib
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from sklearn.preprocessing import normalize

SIGLIP = ('google/siglip-base-patch16-224','7fd15f0689c79d79e38b1c2e2e2370a7bf2761ed')
CLIP = ('laion/CLIP-ViT-B-32-laion2B-s34B-b79K','1a25a446712ba5ee05982a381eed697ef9b435cf')
MAX_BYTES=8*1024*1024
lock=threading.Lock()

def load_encoder(model_id, revision):
    import torch
    from transformers import AutoModel, AutoProcessor
    processor=AutoProcessor.from_pretrained(model_id,revision=revision,local_files_only=True)
    model=AutoModel.from_pretrained(model_id,revision=revision,local_files_only=True,use_safetensors=True).eval().to('cpu')
    return processor,model

class Predictor:
    def __init__(self, artifact_path):
        os.environ.setdefault('USE_TF','0')
        import torch
        torch.set_num_threads(2); torch.set_grad_enabled(False)
        self.torch=torch; self.artifact_path=Path(artifact_path).resolve()
        self.bundle=joblib.load(self.artifact_path); self.labels=self.bundle['labels']
        identity=self.bundle.get('identity',{})
        if not identity.get('dataset_split_sha256') or not self.labels or '__desconocido__' not in self.labels:
            raise RuntimeError('Artefacto sin identidad auditable o sin clase desconocido')
        self.siglip_proc,self.siglip=load_encoder(*SIGLIP)
        self.clip_proc=self.clip=None
        if self.bundle.get('feature_order')==['siglip','clip']:
            self.clip_proc,self.clip=load_encoder(*CLIP)
        self.loaded=time.time()

    def predict(self, raw):
        if len(raw)>MAX_BYTES: raise ValueError('La imagen supera 8 MB')
        started=time.perf_counter()
        Image.MAX_IMAGE_PIXELS=20_000_000
        try:
            with Image.open(io.BytesIO(raw)) as source:
                image=ImageOps.exif_transpose(source).convert('RGB')
                image.thumbnail((4096,4096))
        except (UnidentifiedImageError,OSError,Image.DecompressionBombError) as exc:
            raise ValueError('No se pudo leer la imagen; prueba JPEG, PNG o WebP') from exc
        with lock, self.torch.inference_mode():
            x=self.siglip_proc(images=image,return_tensors='pt')['pixel_values']
            sig=self.torch.nn.functional.normalize(self.siglip.get_image_features(pixel_values=x).float(),dim=1).cpu().numpy()
            bundle=self.bundle
            if bundle['kind']=='cosine_prototype':
                proto=bundle['prototypes']; counts=bundle['class_counts']; temp=bundle['temperature']; bias=bundle['prior_bias']
                logits=(normalize(sig)@proto.T)/temp-bias*np.log(counts/counts.sum())[None,:]
                logits-=logits.max(axis=1,keepdims=True); exp=np.exp(logits); probs=exp/exp.sum(axis=1,keepdims=True)
            else:
                feats=sig
                if bundle.get('feature_order')==['siglip','clip']:
                    cx=self.clip_proc(images=image,return_tensors='pt')['pixel_values']
                    cli=self.torch.nn.functional.normalize(self.clip.get_image_features(pixel_values=cx).float(),dim=1).cpu().numpy()
                    feats=np.concatenate([sig,cli],axis=1).astype(np.float32)
                estimator=bundle['model']; local=np.asarray(estimator.predict_proba(feats))[0]
                probs=np.zeros((1,len(self.labels)),dtype=np.float64)
                for i,class_id in enumerate(estimator.classes_): probs[0,int(class_id)]=local[i]
            order=np.argsort(probs[0])[::-1]; best=int(order[0]); second=int(order[1]); label=self.labels[best]
            label=self.labels[best]
            class_gate=(bundle.get('thresholds_by_class') or {}).get(label, {})
            threshold=class_gate.get('threshold',bundle.get('threshold'))
            margin=class_gate.get('margin',bundle.get('margin'))
            accepted=(label!='__desconocido__' and threshold is not None and margin is not None
                      and probs[0,best]>=threshold and probs[0,best]-probs[0,second]>=margin)
            top=[{'label':self.labels[int(i)],'score':float(probs[0,int(i)])} for i in order if self.labels[int(i)]!='__desconocido__'][:3]
            elapsed=round((time.perf_counter()-started)*1000,1)
            return {'top':top,'accepted':bool(accepted),'unknown_score':float(probs[0,self.labels.index('__desconocido__')]),
                    'confidence':float(probs[0,best]),'acceptance_threshold':threshold,'acceptance_margin':margin,
                    'ms':elapsed,'model':'SigLIP '+self.bundle.get('kind',''),
                    'requires_human_confirmation':True,'technical_compatibility_assessed':False}

class Handler(BaseHTTPRequestHandler):
    predictor=None
    def log_message(self, *_): pass
    def respond(self, status, payload):
        data=json.dumps(payload,ensure_ascii=False).encode('utf-8')
        self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        if self.path!='/health': return self.respond(404,{'ready':False})
        self.respond(200,{'ready':True,'labels':self.predictor.labels,'model_sha256':__import__('hashlib').sha256(self.predictor.artifact_path.read_bytes()).hexdigest()})
    def do_POST(self):
        if self.path!='/predict': return self.respond(404,{'success':False})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if size<=0 or size>MAX_BYTES: return self.respond(413,{'success':False,'message':'Imagen vacía o mayor a 8 MB'})
            mime=self.headers.get('Content-Type','').split(';',1)[0].lower()
            if mime not in ('image/jpeg','image/png','image/webp'): return self.respond(415,{'success':False,'message':'Formato no permitido'})
            result=self.predictor.predict(self.rfile.read(size)); self.respond(200,{'success':True,'data':result})
        except ValueError as exc: self.respond(400,{'success':False,'message':str(exc)})
        except Exception as exc: self.respond(500,{'success':False,'message':'Fallo de inferencia local','detail':str(exc)[:300]})

def main():
    p=argparse.ArgumentParser(); p.add_argument('--artifact',required=True); p.add_argument('--port',type=int,default=3188); p.add_argument('--until'); a=p.parse_args()
    predictor=Predictor(a.artifact); Handler.predictor=predictor
    server=ThreadingHTTPServer(('127.0.0.1',a.port),Handler); server.daemon_threads=True
    server.timeout=.5
    deadline=datetime.fromisoformat(a.until).timestamp() if a.until else None
    state=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'/'dataset-mision-10-20261207'/'siglip-inference-worker.json'
    ready={'event':'ready','pid':os.getpid(),'port':a.port,'artifact':str(predictor.artifact_path),'classes':len(predictor.labels),'device':'cpu','deadline':a.until}
    state.write_text(json.dumps(ready,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(ready),flush=True)
    try:
        while deadline is None or time.time()<deadline:
            server.handle_request()
    finally:
        server.server_close()
        state.write_text(json.dumps({'event':'stopped','pid':os.getpid(),'stopped':datetime.now().astimezone().isoformat()},ensure_ascii=False,indent=2),encoding='utf-8')

if __name__=='__main__': main()
