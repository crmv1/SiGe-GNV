"""Entrega fotos completas del checkpoint Commons sin escribir en el lote activo."""
import argparse
import csv
import hashlib
import json
import tempfile
from pathlib import Path

from commons import FIELDS
from importar_opencode import canonical_license


def seal(root):
    staging=root/'opencode-staging'
    checkpoint=staging/'checkpoint-commons-deep.json'
    if not checkpoint.is_file():
        return
    raw=checkpoint.read_bytes()
    identity=hashlib.sha256(raw).hexdigest()[:16]
    staging_lots=staging/'lotes'
    target=staging_lots/f'codex-commons-deep-{identity}'
    if target.exists():
        return
    source=(staging_lots/'2026-11-25-commons-deep').resolve()
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as stream:
        known={row['sha256'] for row in csv.DictReader(stream)}
    for previous in staging_lots.glob('codex-commons-deep-*/para_revision.csv'):
        if (previous.parent/'LISTOS_PARA_IMPORTAR').is_file():
            with previous.open(encoding='utf8',newline='') as stream:
                known.update(row['sha256'] for row in csv.DictReader(stream))
    with tempfile.TemporaryDirectory(prefix='commons-entrega-',dir=root) as temp:
        prepared=Path(temp)/'entrega'
        prepared.mkdir()
        count=0
        for row in json.loads(raw)['done'].values():
            sha=row['sha256']
            if sha in known or row.get('autor','').strip().lower() in ('','desconocido'):
                continue
            if not canonical_license(row['licencia'],row.get('licencia_url','')):
                continue
            asset=(source/row['archivo']).resolve()
            if not asset.is_relative_to(source) or not asset.is_file() or asset.stat().st_size>20_000_000:
                continue
            data=asset.read_bytes()
            if hashlib.sha256(data).hexdigest()!=sha:
                continue
            path=prepared/f'{sha}{asset.suffix}'
            path.write_bytes(data)
            row.update(archivo=path.name,size=len(data),revisada='no')
            if not count:
                manifest=prepared/'para_revision.csv'
                metadata=prepared/'metadatos_completos.jsonl'
                with manifest.open('w',encoding='utf8',newline='') as stream:
                    csv.DictWriter(stream,FIELDS).writeheader()
            with manifest.open('a',encoding='utf8',newline='') as stream:
                csv.DictWriter(stream,FIELDS,extrasaction='ignore').writerow(row)
            with metadata.open('a',encoding='utf8') as stream:
                stream.write(json.dumps(row,ensure_ascii=False)+'\n')
            known.add(sha)
            count+=1
        if count:
            (prepared/'LISTOS_PARA_IMPORTAR').write_text(json.dumps({
                path.name:hashlib.sha256(path.read_bytes()).hexdigest() for path in (manifest,metadata)}),encoding='utf8')
            prepared.rename(target)
    print(f'Commons Deep: {count} archivos completos ofrecidos al importador.',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    seal(parser.parse_args().datos.resolve())
