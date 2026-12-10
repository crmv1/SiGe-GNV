"""Consume el índice público versionado, sin consultas por nombre de vehículo."""
import argparse
import csv
import json
import time
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

from commons import FIELDS, download
from dataset import LABELS
from importar_hf import retry_time
from openverse_flickr import license_matches


def run(args):
    root=args.salida
    root.mkdir(parents=True,exist_ok=True)
    state=root/'estado.json'
    state_data=json.loads(state.read_text(encoding='utf8')) if state.is_file() else {}
    if time.time()<state_data.get('retry_at',0):
        print('CarImages: espera hasta',time.ctime(state_data['retry_at']),flush=True)
        return
    output=root/'para_revision.csv'
    seen=set()
    hashes=set()
    for path in [*args.conocidos,output]:
        if path.is_file():
            with path.open(encoding='utf-8-sig',newline='') as source:
                for row in csv.DictReader(source):
                    if row.get('archivo'):
                        seen.add(row['fuente'].rstrip('/'))
                        hashes.add(row.get('sha256'))
    with args.indice.open(encoding='utf-8-sig',newline='') as source:
        candidates=list(csv.DictReader(source))
    progress=json.loads(args.avance.read_text(encoding='utf8')) if args.avance.is_file() else []
    priority={row['modelo']:(row['verificadas'],row['pendientes']) for row in progress}
    candidates.sort(key=lambda row:priority.get(row['modelo'],(0,0)))
    rejected=set(state_data.get('rechazadas',[]))
    downloaded=Counter()
    attempts=0
    with output.open('a',encoding='utf8',newline='') as dest:
        writer=csv.DictWriter(dest,FIELDS,extrasaction='ignore')
        if dest.tell()==0:
            writer.writeheader()
        for row in candidates:
            if attempts>=args.limite:
                break
            expected=row['sha256']
            origin=row['fuente'].rstrip('/')
            if expected in hashes or expected in rejected or origin in seen or downloaded[row['modelo']]>=5:
                continue
            if (row['modelo'] not in LABELS or not row['autor'] or not license_matches(row['licencia'],row['licencia_url'])
                or urlsplit(origin).netloc!='commons.wikimedia.org' or not origin.startswith('https://')
                or urlsplit(row['descarga']).netloc!='upload.wikimedia.org' or not row['descarga'].startswith('https://')):
                continue
            attempts+=1
            row,raw,error=download(row)
            if isinstance(error,HTTPError) and error.code in (429,503):
                state_data['retry_at']=retry_time(error)
                print(f'HTTP {error.code}; CarImages espera hasta {time.ctime(state_data["retry_at"])}',flush=True)
                break
            if error or row['sha256']!=expected:
                print(f'{expected}: {error or "SHA distinto del índice"}',flush=True)
                if not isinstance(error,HTTPError) or error.code in (403,404):
                    rejected.add(expected)
                time.sleep(1)
                continue
            path=Path('fotos')/row['modelo']/f'{expected}.{row["extension"]}'
            (root/path).parent.mkdir(parents=True,exist_ok=True)
            staged=(root/path).with_suffix('.tmp')
            staged.write_bytes(raw)
            staged.replace(root/path)
            row['archivo']=path.as_posix()
            writer.writerow(row)
            dest.flush()
            hashes.add(expected)
            seen.add(origin)
            downloaded[row['modelo']]+=1
            time.sleep(1)
    state_data['rechazadas']=sorted(rejected)
    staged=state.with_suffix('.tmp')
    staged.write_text(json.dumps(state_data),encoding='utf8')
    staged.replace(state)
    print(f'CarImages: {attempts} solicitudes, {sum(downloaded.values())} candidatas nuevas.',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('indice',type=Path)
    parser.add_argument('salida',type=Path)
    parser.add_argument('avance',type=Path)
    parser.add_argument('--limite',type=int,default=20)
    parser.add_argument('--conocidos',type=Path,nargs='*',default=[])
    run(parser.parse_args())
