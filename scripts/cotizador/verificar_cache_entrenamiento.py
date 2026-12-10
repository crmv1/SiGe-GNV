"""Comprueba CRC de bloques y checkpoints en CPU, sin inicializar CUDA."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path
from io_entrenamiento import atomic_json


def run(directory):
    results={}
    invalid=[]
    for kind in ('train_original','val_original','train_aug','val_fine'):
        paths=list((directory/'cache').glob(f'{kind}_*.pt'))
        for path in paths:
            try:
                with zipfile.ZipFile(path) as archive:
                    if archive.testzip() is not None:
                        invalid.append(path.name)
            except (OSError,zipfile.BadZipFile):
                invalid.append(path.name)
        results[kind]=len(paths)
    import torch
    checkpoints={}
    for name in ('entrenamiento.pt','ajuste-backbone.pt'):
        path=directory/name
        if not path.is_file():
            checkpoints[name]={'existe':False}
            continue
        value=torch.load(path,map_location='cpu',weights_only=True)
        with path.open('rb') as stream:
            sha=hashlib.file_digest(stream,'sha256').hexdigest()
        checkpoints[name]=dict(existe=True,epocas=value.get('epoca',value.get('epoch')),
            perdida=value.get('perdida',value.get('loss')),sha256=sha)
        del value
    report=dict(bloques=results,bloques_crc_invalidos=invalid,checkpoints=checkpoints,cuda_inicializada=torch.cuda.is_initialized())
    atomic_json(directory/'auditoria-cache.json',report)
    print(json.dumps(report,ensure_ascii=True),flush=True)
    if invalid:
        raise SystemExit(1)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',type=Path)
    run(parser.parse_args().run)
