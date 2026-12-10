"""Descarga reproducible de la rueda oficial CUDA por rangos persistentes."""
import argparse
import hashlib
import html
import msvcrt
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

INDEX='https://download.pytorch.org/whl/cu126/torch/'
NAME='torch-2.8.0+cu126-cp312-cp312-win_amd64.whl'
BLOCK=32*1024**2


def open_range(url,start,end):
    return urlopen(Request(url,headers={'Range':f'bytes={start}-{end}','Accept-Encoding':'identity'}),timeout=90)


def download(root):
    with urlopen(INDEX,timeout=30) as response:
        index=response.read(2_000_000).decode()
    links=[urljoin(INDEX,html.unescape(link)) for link in re.findall(r'href="([^"]+)"',index)]
    url,digest=next((link.split('#sha256=',1) for link in links
                     if unquote(urlsplit(link).path).endswith('/'+NAME) and '#sha256=' in link))
    if not re.fullmatch('[0-9a-f]{64}',digest) or urlsplit(url).hostname not in ('download.pytorch.org','download-r2.pytorch.org'):
        raise ValueError('Referencia inesperada en el índice oficial.')
    with open_range(url,0,0) as response:
        match=re.fullmatch(r'bytes 0-0/(\d+)',response.headers.get('Content-Range',''))
        if response.status!=206 or not match:
            raise ValueError('El servidor no confirmó descargas por rango.')
        size=int(match[1])
    count=(size+BLOCK-1)//BLOCK
    print(f'Rueda oficial {size:,} bytes, SHA256 {digest}, {count} rangos.',flush=True)
    final=root/NAME
    blocks=root/digest
    blocks.mkdir(exist_ok=True)

    def section(index):
        start=index*BLOCK
        end=min(size-1,start+BLOCK-1)
        chunk=blocks/f'{index:03d}.bin'
        if chunk.is_file() and chunk.stat().st_size==end-start+1:
            return chunk
        staged=chunk.with_suffix('.part')
        with open_range(url,start,end) as response:
            if response.status!=206 or response.headers.get('Content-Range')!=f'bytes {start}-{end}/{size}':
                raise ValueError(f'Rango inválido para el bloque {index}.')
            with staged.open('wb') as output:
                shutil.copyfileobj(response,output,1024**2)
        if staged.stat().st_size!=end-start+1:
            raise ValueError(f'Bloque {index} incompleto; se podrá reintentar.')
        staged.replace(chunk)
        print(f'Bloque {index+1}/{count} guardado.',flush=True)
        return chunk

    if final.is_file():
        with final.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()==digest:
                return final
        raise ValueError('La rueda existente no coincide con el SHA oficial.')
    with ThreadPoolExecutor(max_workers=3) as pool:
        chunks=list(pool.map(section,range(count)))
    assembling=final.with_suffix('.ensamblando')
    hasher=hashlib.sha256()
    with assembling.open('wb') as output:
        for chunk in chunks:
            with chunk.open('rb') as stream:
                while data:=stream.read(1024**2):
                    output.write(data)
                    hasher.update(data)
    if hasher.hexdigest()!=digest:
        raise ValueError('La rueda reunida no coincide con el SHA oficial.')
    assembling.replace(final)
    return final


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destino',type=Path)
    args=parser.parse_args()
    args.destino.mkdir(parents=True,exist_ok=True)
    with (args.destino/'descarga.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        print(download(args.destino),flush=True)
