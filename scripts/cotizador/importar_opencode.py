"""Prevalida entregas de OpenCode antes de pasarlas al importador local."""
import argparse
import csv
import hashlib
import io
import json
import re
import tempfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

from commons import FIELDS
from dataset import LICENSES
from importar_local import importar


def digest(content):
    return hashlib.sha256(content).hexdigest()


def canonical_license(label, url):
    parsed = urlsplit(url)
    if label not in LICENSES or label == 'PERMISO-ESCRITO' or parsed.scheme not in ('http', 'https') or parsed.netloc != 'creativecommons.org':
        return None
    if label == 'CC0-1.0':
        expected = '/publicdomain/zero/1.0'
    else:
        kind, version = label.removeprefix('CC-').rsplit('-', 1)
        expected = f'/licenses/{kind.lower()}/{version}'
    base = re.sub(r'/deed(?:\.[a-zA-Z-]+)?$', '', parsed.path.rstrip('/'))
    return f'https://creativecommons.org{expected}/' if base == expected else None


def validate(lot, target, known, published, origin=None):
    marker = lot/('LISTOS_PARA_IMPORTAR.marker' if origin else 'LISTOS_PARA_IMPORTAR')
    snapshot = marker.read_bytes()
    manifest = (lot/'para_revision.csv').read_bytes()
    evidence_path = (origin or lot)/'metadatos_completos.jsonl'
    metadata = evidence_path.read_bytes()
    expected = {lot/'para_revision.csv': digest(manifest), evidence_path: digest(metadata)}
    rows = list(csv.DictReader(io.StringIO(manifest.decode('utf-8-sig'))))
    if origin:
        control_path = lot/'ENTREGA.json'
        control = control_path.read_bytes()
        info = json.loads(control)
        if (snapshot.decode('utf-8-sig').strip() != 'LISTOS_PARA_IMPORTAR'
                or info.get('estado') != 'LISTOS_PARA_IMPORTAR' or info.get('lote') != lot.name
                or Path(info['origen_staging']).resolve() != origin
                or len(rows) != info['n_fotos'] or any(row['modelo'] != info['clase'] for row in rows)):
            raise ValueError('Marca, procedencia, clase o cantidad del sublote inválida')
        expected[control_path] = digest(control)
    elif json.loads(snapshot) != {path.name: sha for path, sha in expected.items()}:
        raise ValueError('La huella de los manifiestos no coincide con la entrega')
    details = {}
    for line in metadata.splitlines():
        evidence = json.loads(line)
        name = (evidence['sha256'],evidence['fuente'].strip(),evidence['modelo']) if origin else evidence['archivo']
        if name in details:
            if origin:
                continue
            raise ValueError(f'Metadatos repetidos para {name}')
        details[name] = evidence

    with tempfile.TemporaryDirectory(prefix='entrega-', dir=target.parent) as temp:
        work = Path(temp)
        prepared = work/'prevalidado.csv'
        rejects = []
        retained = []
        seen = set(known)
        with prepared.open('w', encoding='utf8', newline='') as stream:
            writer = csv.DictWriter(stream, FIELDS, extrasaction='ignore')
            writer.writeheader()
            for row in rows:
                name = row['archivo']
                try:
                    key = (row['sha256'],row['fuente'].strip(),row['modelo']) if origin else name
                    evidence = details.get(key)
                    if evidence is None:
                        raise ValueError('Sin fila equivalente en los metadatos originales')
                    for field in ('modelo', 'autor', 'fuente'):
                        if row[field].strip() != evidence[field].strip():
                            raise ValueError(f'Metadatos inconsistentes: {field}')
                    author = row['autor'].strip()
                    if not author or 'ver dataset' in author.lower():
                        raise ValueError('Atribución pendiente')
                    source = urlsplit(row['fuente'])
                    commons = source.netloc == 'commons.wikimedia.org' and unquote(source.path).startswith('/wiki/File:')
                    mendeley = (source.netloc == 'data.mendeley.com'
                                and source.path.rstrip('/') == '/datasets/cc5h2j9w68/2'
                                and bool(evidence.get('file_id')))
                    if source.scheme != 'https' or not (commons or mendeley):
                        raise ValueError('Procedencia no admitida para esta entrega')
                    if mendeley:
                        file_id = evidence['file_id']
                        record = published.get(file_id)
                        if not record or record['sha256'] != evidence['sha256'] or record['size'] != evidence['size']:
                            raise ValueError('La evidencia no coincide con el índice del proveedor')
                        asset = urlsplit(record['download_url'])
                        if (asset.scheme, asset.netloc, asset.path) != (
                                'https', 'data.mendeley.com',
                                f'/public-files/datasets/cc5h2j9w68/files/{file_id}/file_downloaded'):
                            raise ValueError('URL individual Mendeley inesperada')
                        row['fuente'] = asset._replace(query='', fragment='').geturl()
                        if row['licencia'] in ('cc-by', 'CC-BY-4.0'):
                            row['licencia'] = 'CC-BY-4.0'
                        else:
                            raise ValueError('Licencia inconsistente con la publicada para Mendeley')
                    license_url = canonical_license(row['licencia'], row['licencia_url'])
                    if not license_url:
                        raise ValueError('Licencia o enlace sin correspondencia')
                    evidence_license = 'CC-BY-4.0' if mendeley and evidence['licencia'] == 'cc-by' else evidence['licencia']
                    if canonical_license(evidence_license, evidence['licencia_url']) != license_url:
                        raise ValueError('La licencia difiere de la evidencia original')
                    row['licencia_url'] = license_url
                    path = (lot/name).resolve(strict=True)
                    if not path.is_relative_to(lot) or path.stat().st_size > 20_000_000:
                        raise ValueError('Archivo fuera del lote o excede 20 MB')
                    data = path.read_bytes()
                    sha = digest(data)
                    if sha != evidence['sha256'] or len(data) != evidence['size']:
                        raise ValueError('Tamaño o SHA-256 difiere del publicado en el lote')
                    if sha in seen:
                        raise ValueError('SHA-256 repetido en el inventario o la entrega')
                    # Importar exactamente los bytes validados, incluso si cambia el staging.
                    staged = work/f'{sha}{path.suffix}'
                    staged.write_bytes(data)
                    row['archivo'] = staged.name
                    writer.writerow(row)
                    seen.add(sha)
                    retained.append(evidence)
                except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
                    rejects.append((name, str(error)))
        output = work/'salida'
        importar(SimpleNamespace(origen=work, csv=prepared, destino=output))
        if marker.read_bytes() != snapshot or any(digest(path.read_bytes()) != sha for path, sha in expected.items()):
            raise ValueError('La entrega cambió durante la importación')
        with (output/'prevalidacion-rechazadas.csv').open('w', encoding='utf8', newline='') as stream:
            csv.writer(stream).writerows([('archivo', 'motivo'), *rejects])
        (output/'metadatos_completos.jsonl').write_text(
            ''.join(json.dumps(item, ensure_ascii=False)+'\n' for item in retained), encoding='utf8')
        (output/'LISTOS_PARA_IMPORTAR').write_text(json.dumps({path.name: sha for path,sha in expected.items()}), encoding='utf8')
        with (output/'para_revision.csv').open(encoding='utf-8-sig', newline='') as stream:
            new = {row['sha256'] for row in csv.DictReader(stream)}
        output.rename(target)
        known.update(new)
        print(f'{lot.name}: {len(new)} candidatas pendientes; prevalidación: {dict(Counter(reason for _, reason in rejects))}.', flush=True)


def run(root):
    staging = root/'opencode-staging/lotes'
    if not staging.is_dir():
        return
    inbox = root/'entrada'
    index_path = staging.parent/'mendeley-cc5h2j9w68-indice.json'
    published = {}
    if index_path.is_file():
        try:
            index = json.loads(index_path.read_bytes())
            if canonical_license('CC-BY-4.0', index.get('license', {}).get('url', '')):
                published = {item['id']: item for item in index['files']}
        except (KeyError, OSError, ValueError, AttributeError, TypeError) as error:
            print(f'Índice Mendeley pendiente: {error}', flush=True)
    known = set()
    inventory = root/'consolidado.csv'
    if inventory.is_file():
        with inventory.open(encoding='utf-8-sig', newline='') as stream:
            known.update(row['sha256'] for row in csv.DictReader(stream))
    awaiting = []
    for lot in sorted(staging.iterdir()):
        if not lot.is_dir() or lot.resolve().parent != staging.resolve():
            continue
        if not (lot/'LISTOS_PARA_IMPORTAR').is_file():
            marker = lot/'LISTOS_PARA_IMPORTAR.marker'
            if not marker.is_file():
                awaiting.append(lot.name)
                continue
            try:
                summary = json.loads((lot/'ENTREGA.json').read_bytes())
                if (summary.get('estado') != 'LISTOS_PARA_IMPORTAR' or summary.get('lote') != lot.name
                        or marker.read_text(encoding='utf-8-sig').strip() != 'LISTOS_PARA_IMPORTAR'):
                    raise ValueError('Marca de la colección inválida')
                for name in summary['entregas']:
                    if not isinstance(name,str):
                        continue
                    source = inbox/name
                    if not name.startswith('opencode-') or Path(name).name != name or source.resolve().parent != inbox.resolve():
                        continue
                    target = root/'entregas-validadas'/name
                    target.parent.mkdir(exist_ok=True)
                    try:
                        if target.is_dir() and (source/'LISTOS_PARA_IMPORTAR.marker').is_file():
                            active_hash = digest((source/'para_revision.csv').read_bytes())
                            prior = json.loads((target/'LISTOS_PARA_IMPORTAR').read_bytes())
                            rejects = target/'prevalidacion-rechazadas.csv'
                            if prior.get('para_revision.csv') != active_hash:
                                target = target.with_name(f'{name}-{active_hash[:12]}')
                            elif 'Licencia o enlace sin correspondencia' in rejects.read_text(encoding='utf8'):
                                target = target.with_name(f'{name}-licencias')
                        if not target.exists():
                            validate(source.resolve(), target, known, published, origin=lot.resolve())
                    except (KeyError, TypeError, ValueError, OSError) as error:
                        print(f'{name}: entrega aplazada: {error}', flush=True)
            except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
                print(f'{lot.name}: entrega aplazada: {error}', flush=True)
            continue
        target = inbox/f'opencode-{lot.name}'
        if target.exists():
            continue
        try:
            validate(lot.resolve(), target, known, published)
        except (KeyError, TypeError, ValueError, OSError) as error:
            print(f'{lot.name}: entrega aplazada: {error}', flush=True)
    if awaiting:
        print(f'En espera de marca LISTOS_PARA_IMPORTAR: {", ".join(awaiting)}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos', type=Path)
    run(parser.parse_args().datos.resolve())
