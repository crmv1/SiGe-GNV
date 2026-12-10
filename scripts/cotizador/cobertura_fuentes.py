"""Cuenta etiquetas y evidencia de licencia en dos índices masivos versionados."""
import argparse
import csv
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from commons import EXCLUDE, FIELDS
from dataset import LABELS
from openverse_flickr import license_matches

SLUGS={tuple(label.lower().split(' ',1)):label for label in LABELS}
# Tabla 2.2 del autor, con las etiquetas que también figuran en Car-196.
STANFORD={'Hyundai Accent':48,'Toyota Corolla':87}


def rights_rows(path):
    with path.open(encoding='utf-8-sig',newline='') as source:
        for row in csv.DictReader(source):
            parts=urlsplit(row['carimages_url']).path.strip('/').split('/')
            label=SLUGS.get(tuple(parts[1:3])) if len(parts)>=3 and parts[0]=='cars' else None
            if parts[:3]==['cars','hyundai','porter'] and re.search(r'\bH[- _]?100\b',row['source_filename'],re.I):
                label='Hyundai H100'
            if not label:
                continue
            license_id=row['license_code'].upper()
            title=row['source_filename']
            url=row['source_url']
            origin=row['source_page_url']
            ok=(urlsplit(url).hostname=='upload.wikimedia.org' and urlsplit(url).scheme=='https'
                and urlsplit(origin).hostname=='commons.wikimedia.org' and urlsplit(origin).scheme=='https'
                and row['creator_name'].strip() and license_matches(license_id,row['license_url'])
                and re.fullmatch('[0-9a-f]{64}',row['sha256'])
                and row['width'].isdigit() and row['height'].isdigit()
                and min(int(row['width']),int(row['height']))>=224
                and int(row['width'])*int(row['height'])<=45_000_000
                and not EXCLUDE.search(title.replace('_',' ')))
            yield label, bool(ok), dict(modelo=label,generacion=parts[3] if len(parts)>3 else '',
                fuente=origin,autor=row['creator_name'],licencia=license_id,licencia_url=row['license_url'],
                titulo=title,sha256=row['sha256'],descarga=url,revisada='no')


def main(args):
    hits, eligible=Counter(),Counter()
    known_urls=set()
    known_hashes=set()
    if args.consolidado:
        with args.consolidado.open(encoding='utf-8-sig',newline='') as source:
            for row in csv.DictReader(source):
                known_urls.add(row['fuente'].rstrip('/'))
                known_hashes.add(row['sha256'])
    from importar_hf import eligible_row
    with args.us.open(encoding='utf-8-sig',newline='') as source:
        for row in csv.DictReader(source):
            label=f"{row['make']} {row['model']}"
            if label in LABELS:
                hits[label]+=1
                eligible[label]+=int(eligible_row(row))
    rights_hits, rights_ok, rights_new=Counter(),Counter(),Counter()
    candidates={}
    if args.rights:
        for label,ok,row in rights_rows(args.rights):
            rights_hits[label]+=1
            if ok and row['sha256'] not in candidates:
                rights_ok[label]+=1
                candidates[row['sha256']]=row
                if row['fuente'].rstrip('/') not in known_urls and row['sha256'] not in known_hashes:
                    rights_new[label]+=1
    if args.candidatas:
        with args.candidatas.open('w',encoding='utf8',newline='') as dest:
            writer=csv.DictWriter(dest,FIELDS)
            writer.writeheader()
            writer.writerows(candidates.values())
    with args.salida.open('w',encoding='utf-8-sig',newline='') as dest:
        writer=csv.writer(dest)
        writer.writerow(['modelo','us_etiquetadas','us_elegibles_metadatos','carimages_etiquetadas',
                         'carimages_elegibles_metadatos','carimages_no_en_consolidado','vmmrdb_cobertura','compcars_cobertura',
                         'stanford_cars_cobertura','boxcars116k_cobertura','vmmrdb_admitidas',
                         'compcars_admitidas','stanford_cars_admitidas','boxcars116k_admitidas'])
        for label in sorted(LABELS):
            writer.writerow([label,hits[label],eligible[label],rights_hits[label] if args.rights else 'ND',
                             rights_ok[label] if args.rights else 'ND',rights_new[label] if args.rights and args.consolidado else 'ND',
                             'ND','ND',STANFORD.get(label,0),'ND',0,0,0,0])
    print(f'Índice US: {sum(eligible.values())} filas elegibles por metadatos; CarImages: {len(candidates)} SHA distintos.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('us',type=Path)
    parser.add_argument('salida',type=Path)
    parser.add_argument('--rights',type=Path)
    parser.add_argument('--candidatas',type=Path)
    parser.add_argument('--consolidado',type=Path)
    main(parser.parse_args())
