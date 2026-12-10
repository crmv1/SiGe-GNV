"""Crea un piloto experimental con pseudoetiquetas limitadas a entrenamiento."""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote, urlsplit

from decisiones_ia import exclusions, grouping_constraints, records, evaluation_holds, individual_acceptances, identity_votes, visual_identity_reviews, ai_identity_acceptances
from openverse_flickr import license_matches
from grupos_pares import read, resolve
from dataset import LABELS
from importar_opencode import canonical_license
from calibrar_aceptacion import RULES, measure, passes, scores_for, signals
from scipy.stats import fisher_exact
import sqlite3
from contextlib import closing

PRIORITY=('Hyundai Accent','Toyota Starlet','Suzuki Swift','Nissan Bluebird')
REFERENCES=Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/referencias-experimentales.csv'
EXPERIMENTAL_RULE=(0.5,0.5)


def hold_ambiguous_unknowns(splits,labels):
    """Reserva alias documentados antes de entrenar, sin reinterpretar prueba por resultados."""
    held=[]
    if not {'Toyota Vitz','Toyota Yaris'} & set(labels):
        return held
    for part in ('train','val','test'):
        retained=[]
        for row in splits[part]:
            text=unquote(row.get('titulo','')+' '+row.get('fuente','')).replace('_',' ')
            if row.get('modelo')=='__desconocido__' and re.search(r'\b(?:yaris|vitz)\b',text,re.I):
                held.append(dict(sha256=row['sha256'],particion_anterior=part,
                    motivo='Denominación Yaris/Vitz ambigua como negativo de clase conocida; conservar fuera del experimento',
                    fuente=row.get('fuente',''),referencia_taxonomica='https://global.toyota/en/newsroom/toyota/24129866.html'))
            else:
                retained.append(row)
        splits[part]=retained
    return held


def original_folder_matches(label, folder):
    """Admite nombre exacto, año y el sufijo documentado Japan para Alto."""
    tokens=re.findall(r'[a-z0-9]+',folder.casefold())
    expected=label.casefold().split()
    if tokens[:len(expected)]!=expected:
        return False
    suffix=tokens[len(expected):]
    if label=='Suzuki Alto' and suffix[:1]==['japan']:
        suffix=suffix[1:]
    return not suffix or (len(suffix)==1 and suffix[0].isdigit())


def prepare(root, dest=None):
    dest=dest or root/'experimentos-semisupervisados'
    dest.mkdir(exist_ok=True)
    historical=json.loads((root/'particiones.json').read_bytes())
    visual_references=[]
    reserved=[]
    if REFERENCES.is_file():
        with REFERENCES.open(encoding='utf-8-sig',newline='') as stream:
            reserved=list(csv.DictReader(stream))
            documented_references=set()
            document_db=root/'documentacion.sqlite'
            if document_db.is_file():
                with closing(sqlite3.connect(document_db.as_uri()+'?mode=ro',uri=True)) as db:
                    for row in reserved:
                        if row.get('fuente_documental_verificada')!='True':
                            continue
                        item=db.execute('SELECT evidence FROM expedientes WHERE sha=?',(row['sha256'],)).fetchone()
                        evidence=json.loads(item[0]) if item else {}
                        if evidence.get('documentos_confirmados') and evidence.get('sha_local_coincide'):
                            documented_references.add(row['sha256'])
            visual_references=[row for row in reserved
                               if row.get('distancia_fuente_phash') or row.get('sha1_igual_original')=='True'
                               or row['sha256'] in documented_references]
    queue=json.loads((root/'cola-revision.json').read_bytes())['senales']
    reviewed=exclusions()
    flagged={r['sha256'] for r in records() if r['resultado']=='objecion_visual'} | evaluation_holds()
    flagged.update(r['sha256'] for r in records(root/'identidad-visual-codex.csv')
                   if r.get('decision') in ('incorrecto','dudoso'))
    flagged.update(sha for sha,r in visual_identity_reviews(root).items()
                   if r.get('decision') in ('incorrecto','dudoso'))
    votes=[]
    identity=identity_votes(root,calibration_only=True)
    reviewed_identity=identity_votes(root)
    decisions=root/'decisiones.sqlite'
    if decisions.is_file():
        with closing(sqlite3.connect(decisions.as_uri()+'?mode=ro',uri=True)) as db:
            pairs=read(db)
            votes=list(db.execute('SELECT sha,decision FROM decisiones'))
    else:
        pairs=[]
    groups,duplicates,_=resolve([*pairs,*grouping_constraints()])
    human={sha for sha,_ in votes}
    reference=[row for part in ('train','val','test') for row in historical[part]]
    sources={unquote(row['fuente']).rstrip('/') for row in reference+reserved}
    mendeley_evaluation_classes = {row['modelo']
        for row in [*historical['val'], *historical['test'], *reserved]
        if 'data.mendeley.com/' in row['fuente'] and 'cc5h2j9w68' in row['fuente']}
    def author_key(row):
        if 'data.mendeley.com/' in row.get('fuente','') and 'cc5h2j9w68' in row.get('fuente',''):
            # Estos autores son curadores del dataset, no identificadores del fotógrafo/vehículo.
            # Toda la clase de esa colección queda en una sola partición; no son grupos físicos.
            return 'coleccion:mendeley:cc5h2j9w68:'+row['modelo']
        return row.get('autor','').strip().casefold().split(' from ',1)[0]
    val_test_authors={author_key(row) for row in [*historical['val'],*historical['test'],*reserved]}
    hashes={int(row['phash'],16) for row in reference if row.get('phash')}
    ref_sha={row.get('sha256') for row in reference+reserved}
    reserved_shas=root/'reservadas.txt'
    if reserved_shas.is_file():
        ref_sha.update(reserved_shas.read_text(encoding='utf-8-sig').split())
    ref_sha.update(evaluation_holds())
    kilo_sample = root/'muestras-calibracion.json'
    if kilo_sample.is_file():
        ref_sha.update(sha for sample in json.loads(kilo_sample.read_bytes())['samples'].values()
                       for sha in sample)
    identity_shas={sha for _,sha in identity}
    ref_sha.update(identity_shas)
    targeted=dest/'muestra-dirigida.json'
    target_groups=set()
    if targeted.is_file():
        sample=json.loads(targeted.read_bytes())
        ref_sha.update(row['sha256'] for row in sample)
        target_groups.update(row['grupo'] for row in sample)
    ref_groups={groups.get(sha) for sha in ref_sha}-{None}
    with closing(sqlite3.connect((root/'deteccion.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        single={sha for sha, in db.execute('SELECT sha FROM deteccion WHERE vehiculos=1')}
    candidates=[]
    published_path = root/'opencode-staging/mendeley-cc5h2j9w68-indice.json'
    published = {}
    if published_path.is_file():
        index = json.loads(published_path.read_bytes())
        if canonical_license('CC-BY-4.0', index.get('license', {}).get('url', '')):
            published = {item['download_url']: item for item in index['files']}
    engines, detector = signals(root)
    kilo_path=root/'candidatas-alta-confianza.json'
    kilo_rows=json.loads(kilo_path.read_bytes())['candidates'] if kilo_path.is_file() else []
    kilo={row['sha256']:row for row in kilo_rows}
    kilo_review={}
    funnel=Counter()
    pending_by_label=Counter()
    strict_by_source=Counter()
    positive={sha for sha,decision in votes if decision.split(':',1)[0]=='aprobada'}
    with (root/'consolidado.csv').open(encoding='utf-8-sig',newline='') as stream:
        inventory={}
        conflicting=set()
        for row in csv.DictReader(stream):
            sha=row['sha256']
            if sha in inventory and inventory[sha]['modelo']!=row['modelo']:
                conflicting.add(sha)
            inventory[sha]=row
        positive.update(individual_acceptances(inventory.values(),root))
        visual_positive=set(ai_identity_acceptances(inventory.values(),root)[0])
        for sha in ref_sha:
            row=inventory.get(sha)
            if row and row.get('phash'):
                hashes.add(int(row['phash'],16))
        for row in inventory.values():
            label,sha=row['modelo'],row['sha256']
            if reviewed_identity.get((label,sha)) in ('incorrecto','dudoso'):
                continue
            if row.get('revisada')=='si' or (label,sha) in reviewed or sha in duplicates or sha in positive:
                kilo_review[sha]='ya_resuelta'
                continue
            funnel['candidatas_inventario']+=1
            if sha in conflicting:
                funnel['sha_con_etiquetas_en_conflicto']+=1
                kilo_review[sha]='sha_con_etiquetas_en_conflicto'
                continue
            pending_by_label[label]+=1
            signal=queue.get(label,{}).get(sha,[])
            author=author_key(row)
            source=urlsplit(row['fuente'])
            original = published.get(row['fuente'], {})
            structured = (label not in mendeley_evaluation_classes and original.get('sha256') == sha
                          and row['licencia'] == 'CC-BY-4.0'
                          and original_folder_matches(label,original.get('folder','')))
            score=scores_for(row, engines, detector)
            structured_consensus = structured and score is not None
            strict=passes(score,RULES[-1])
            ordinary_consensus = (signal and signal[0]=='alta' and len(signal)>=3
                                  and all(value is not None and value>0 for value in signal[2]))
            delivered=kilo.get(sha)
            kilo_consensus=(delivered and all(delivered.get(k)==row.get(k)
                             for k in ('modelo','fuente','licencia','archivo','phash'))
                            and passes(score,EXPERIMENTAL_RULE))
            if strict:
                funnel['consenso_estricto_y_detector']+=1
            licensed=license_matches(row['licencia'],row['licencia_url'])
            origin=(source.scheme=='https' and (structured or
                    source.hostname in ('commons.wikimedia.org','www.flickr.com','flickr.com'))
                    and bool(source.path.strip('/') and author and (row.get('titulo') or structured)))
            if strict and licensed:
                funnel['ademas_licencia']+=1
                if origin:
                    funnel['ademas_procedencia']+=1
            blocked=next((reason for fails,reason in (
                (sha in flagged or sha in human,'revision_previa_o_retencion'),
                (sha in ref_sha or groups.get(sha) in ref_groups,'sha_o_grupo_reservado'),
                (author in val_test_authors,'autor_en_evaluacion'),
                (unquote(row['fuente']).rstrip('/') in sources,'publicacion_reservada'),
                (groups.get(sha,f'fuente:{author}') in target_groups,'grupo_muestra_dirigida'),
                (not licensed,'licencia'),
                (not origin,'procedencia_o_atribucion'),
                (sha not in detector,'deteccion_pendiente'),
                (sha in detector and sha not in single,'deteccion_cero_o_varios_vehiculos'),
                (not (strict or ordinary_consensus or structured_consensus or kilo_consensus
                      or reviewed_identity.get((label,sha))=='correcto' or sha in visual_positive),'consenso_o_margen'),
                (not row['phash'],'sin_phash'),
                (row['phash'] and any((int(row['phash'],16)^h).bit_count()<=8 for h in hashes),
                 'phash_proximo_a_reserva'),
                (not Path(row['archivo']).is_file(),'archivo_no_disponible'),
            ) if fails),None)
            if blocked:
                kilo_review[sha]=blocked
                continue
            if strict:
                funnel['ademas_sin_conflicto_con_reservas']+=1
                strict_by_source[label,source.hostname]+=1
            row.update(estado_etiqueta='alta_confianza_ia' if strict else 'provisional_ia',
                       grupo=groups.get(sha,f'fuente:{author}'),
                       evidencia_provisional='Dos motores, preauditoria visual y metadatos de origen; solo train')
            if sha in visual_positive:
                row.update(estado_etiqueta='identidad_ia_documentada',
                           evidencia_provisional='Inspección individual IA y documentación admitidas por publicador; solo train, barreras de autor/fuente/pHash conservadas')
            if structured:
                row.update(grupo='fuente:mendeley:cc5h2j9w68:'+label,
                           evidencia_provisional='Carpeta original y SHA del índice Mendeley, consenso visual; solo train')
            candidates.append(row)
    candidates.sort(key=lambda row:(row['estado_etiqueta']!='alta_confianza_ia',
                                    -pending_by_label[row['modelo']],row['sha256']))
    if not targeted.exists():
        previous=dest/'provisionales.csv'
        used=set()
        if previous.is_file():
            with previous.open(encoding='utf8',newline='') as stream:
                used={row['grupo'] for row in csv.DictReader(stream)}
        # Historical experiments may contain photos dropped by the current pilot.
        for path in dest.glob('*/*/splits.json'):
            used.update(row.get('grupo') for row in json.loads(path.read_bytes())['train'])
        cohort=[]
        cohorts=Counter()
        top={key for key,_ in strict_by_source.most_common(6)}
        for row in candidates:
            key=(row['modelo'],urlsplit(row['fuente']).hostname)
            if (key in top and cohorts[key]<4 and row['grupo'] not in used
                    and row['grupo']!='fuente:mendeley:cc5h2j9w68'):
                cohort.append({k:row[k] for k in ('sha256','modelo','fuente','autor','grupo')})
                used.add(row['grupo'])
                cohorts[key]+=1
        if cohort:
            write_json(targeted,cohort)
            target_groups.update(row['grupo'] for row in cohort)
    # La diversidad se controla al muestrear entrenamiento, no al catalogar.
    diversified=[]
    selected_hashes={int(inventory[row['sha256']]['phash'],16)
                     for row in json.loads(targeted.read_bytes()) if row['sha256'] in inventory
                     and inventory[row['sha256']].get('phash')} if targeted.is_file() else set()
    for row in candidates:
        if row['grupo'] in target_groups:
            kilo_review[row['sha256']]='grupo_muestra_dirigida'
            continue
        fingerprint = int(row['phash'], 16)
        if any((fingerprint ^ known).bit_count() <= 4 for known in selected_hashes):
            kilo_review[row['sha256']]='phash_cercano_en_seleccion'
            continue
        diversified.append(row)
        selected_hashes.add(fingerprint)
        kilo_review[row['sha256']]=row['estado_etiqueta']
    candidates=diversified
    report=dict(inventario_sha=len(inventory), embudo=dict(funnel),
                niveles=dict(Counter(r['estado_etiqueta'] for r in candidates)),
                por_clase={label:dict(Counter(r['estado_etiqueta'] for r in candidates
                                             if r['modelo']==label)) for label in LABELS},
                votos_identidad_reservados=dict(Counter(identity.values())),
                diagnostico_identidad=identity_diagnostics(identity,inventory,engines,detector),
                estratos=[dict(modelo=k[0],fuente=k[1],candidatas=n)
                          for k,n in strict_by_source.most_common()])
    if kilo_rows:
        split_path=root/'conjuntos-entrenamiento-alta-confianza.json'
        kilo_splits=json.loads(split_path.read_bytes())['sets'] if split_path.is_file() else {}
        kilo_groups=defaultdict(set)
        for row in kilo_rows:
            if row.get('grupo'):
                kilo_groups[row['grupo']].add(row.get('autor'))
        report['reconciliacion_kilo']=dict(
            filas=len(kilo_rows),sha_unicos=len(kilo),sin_grupo=sum(not row.get('grupo') for row in kilo_rows),
            grupos_declarados=len(kilo_groups),
            grupos_con_un_solo_autor=sum(len(authors)==1 for authors in kilo_groups.values()),
            particiones_kilo={part:sum(len(row[f'{part}_shas']) for row in kilo_splits.values())
                             for part in ('train','val','test')},
            motivo_principal=dict(Counter(kilo_review.get(sha,'fuera_del_inventario') for sha in kilo)),
            por_sha={sha:kilo_review.get(sha,'fuera_del_inventario') for sha in sorted(kilo)})
    write_json(dest/'alta-confianza-resumen.json',report)
    path=dest/'provisionales.csv'
    staged=path.with_suffix('.tmp')
    with staged.open('w',encoding='utf8',newline='') as stream:
        fields=list(candidates[0]) if candidates else ['modelo','sha256','estado_etiqueta']
        writer=csv.DictWriter(stream,fields)
        writer.writeheader()
        writer.writerows(candidates)
    if path.is_file() and staged.read_bytes()==path.read_bytes():
        staged.unlink()
    else:
        staged.replace(path)
    print('Provisionales por clase:',dict(Counter(row['modelo'] for row in candidates)),flush=True)
    identity_groups={groups.get(sha) for sha in identity_shas}-{None}
    for part in ('train','val','test'):
        historical[part]=[row for row in historical[part]
                          if row['sha256'] not in identity_shas
                          and groups.get(row['sha256']) not in identity_groups]
    return dest,historical,candidates,visual_references,inventory


def write_json(path, value):
    staged=path.with_suffix('.tmp')
    staged.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
    staged.replace(path)


def identity_diagnostics(votes, inventory, engines, detector):
    samples=defaultdict(list)
    for (label,sha),decision in votes.items():
        row=inventory.get(sha)
        if row and row['modelo']==label:
            value=(scores_for(row,engines,detector),decision)
            samples['total','todos'].append(value)
            samples['modelo',label].append(value)
            samples['fuente',urlsplit(row['fuente']).hostname].append(value)
    results={}
    for (kind,key),rows in samples.items():
        result=measure([(score,d=='correcto') for score,d in rows],RULES[-1])
        result['dudosas_aceptadas']=sum(d=='dudoso' and passes(s,RULES[-1]) for s,d in rows)
        results.setdefault(kind,{})[key]=result
    rows=samples['total','todos']
    results['barrido_experimental']=[
        dict(margenes=rule,**measure([(score,d=='correcto') for score,d in rows],rule))
        for rule in RULES]
    # Los dudosos cuentan como no confirmados. El contraste es exploratorio:
    # seleccionar el umbral con estos votos impide usarlos como prueba final.
    by_source=results.get('fuente',{})
    domains=sorted(by_source,key=lambda key:by_source[key]['aceptadas'],reverse=True)[:2]
    if len(domains)==2 and all(by_source[d]['aceptadas'] for d in domains):
        table=[[by_source[d][field] for field in ('correctas','falsas')] for d in domains]
        results['comparacion_fuentes']=dict(fuentes=domains,tabla=table,
                                             p_exploratoria=float(fisher_exact(table).pvalue))
    return results


def run(root, train, selected=None, minimum=32, epochs=8, backbone=0):
    dest,splits,candidates,references,inventory=prepare(root)
    if not train:
        return
    labels=splits['labels']
    extra_refs={'val':[],'test':[]}
    added_labels=[]
    requested=sorted({row['modelo'] for row in references},key=lambda label:(label not in PRIORITY,label))
    if selected:
        requested=[label for label in requested if label in selected]
    for label in requested:
        refs=[row for row in references if row['modelo']==label and row['sha256'] in inventory]
        if (label not in labels and all(len({row['grupo'] for row in refs if row['particion']==part})>=4
                                        for part in extra_refs)
                and len({row['grupo'] for row in refs})==len(refs)
                and sum(row['modelo']==label for row in candidates)>=minimum):
            added_labels.append(label)
            for row in refs:
                extra_refs[row['particion']].append(dict(inventory[row['sha256']],**row))
    if REFERENCES.is_file() and not added_labels:
        print('Ampliación pendiente: faltan cuatro grupos comprobados por clase en validación y prueba.',flush=True)
        return
    alias_holds=hold_ambiguous_unknowns(splits,[*labels,*added_labels])
    by_label=defaultdict(list)
    for row in candidates:
        by_label[row['modelo']].append(row)
    additions=[]
    for label in [*labels,*added_labels]:
        per_group=Counter()
        eligible=by_label[label]
        ranks={}
        for row in eligible:
            ranks[row['sha256']]=per_group[row['grupo']]
            per_group[row['grupo']]+=1
        eligible.sort(key=lambda row:(ranks[row['sha256']],row['estado_etiqueta']!='alta_confianza_ia'))
        additions.extend(eligible[:128 if label in added_labels else 64])
    if not additions:
        return
    evaluation={row['sha256'] for part in ('val','test') for row in [*splits[part],*extra_refs[part]]}
    proposed={row['sha256'] for row in additions}
    for path in dest.glob('*/seleccion-validacion.json'):
        if (path.parent/'invalidacion-metodologica.json').is_file():
            continue
        config_path=path.parent/'configuracion.json'
        previous_config=json.loads(config_path.read_bytes()) if config_path.is_file() else {}
        if backbone and previous_config.get('ajustar_backbone')!=backbone:
            continue
        for split_path in path.parent.glob('validacion-*/splits.json'):
            previous=json.loads(split_path.read_bytes())
            if (set(previous['labels'])==set(labels+added_labels)
                    and evaluation=={row['sha256'] for part in ('val','test') for row in previous[part]}
                    and len(proposed-{row['sha256'] for row in previous['train']})<32):
                print('Piloto comparable existente: menos de 32 nuevas fotos de entrenamiento.',flush=True)
                return
    configuration=dict(epochs=epochs,ajustar_backbone=backbone,clases=selected)
    payload=[splits,[r['sha256'] for r in additions],extra_refs]
    if backbone:
        payload.append(configuration)
    identity=hashlib.sha256(json.dumps(payload,
                                       sort_keys=True).encode()).hexdigest()[:16]
    pilot=dest/identity
    pilot.mkdir(exist_ok=True)
    write_json(pilot/'configuracion.json',configuration)
    write_json(pilot/'desconocidos-ambiguos-retenidos.json',alias_holds)
    archive=Path(os.environ['TEMP'])/'opencode/piloto-dataset-v1'
    modes=tuple((f'validacion-{architecture}',additions) for architecture in
                ('mobilenetv2','mobilenetv3','efficientnetb0')) if added_labels else ()
    for mode,extra in modes:
        folder=pilot/mode
        folder.mkdir(parents=True,exist_ok=True)
        prepared={**splits,'train':[*splits['train'],*extra]}
        if added_labels:
            prepared.update(labels=[*labels,*added_labels],
                            val=[*splits['val'],*extra_refs['val']],test=[*splits['test'],*extra_refs['test']])
        for part in ('train','val','test'):
            prepared[part]=[dict(row,path=str((Path(row['archivo']) if Path(row['archivo']).is_file()
                                else archive/row['path']).resolve())) for row in prepared[part]]
            if not all(Path(row['path']).is_file() for row in prepared[part]):
                raise ValueError('No se encontró una imagen del corpus de prueba independiente.')
        for key in ('sha256','grupo'):
            seen=set()
            for part in ('train','val','test'):
                keys={row[key] for row in prepared[part] if row.get(key)}
                if seen & keys:
                    raise ValueError(f'Cruce de {key} entre particiones experimentales.')
                seen.update(keys)
        staged=folder/'splits.tmp'
        staged.write_text(json.dumps(prepared,ensure_ascii=False),encoding='utf8')
        staged.replace(folder/'splits.json')
        output=folder/'run'
        if (output/'metrics.json').is_file():
            continue
        resume=['--reanudar'] if (output/'entrenamiento.pt').is_file() else []
        if output.exists() and not resume:
            output=folder/f'run-{time.time_ns()}'
        subprocess.run([sys.executable,str(Path(__file__).with_name('entrenar_cuda.py')),
                        str(folder),str(output),'--arquitectura',mode.removeprefix('validacion-'),
                        '--epochs',str(epochs),'--solo-validacion',
                        '--ajustar-backbone',str(backbone),'--memoria-reducida',
                        *resume],check=True)
        if output.name!='run':
            (folder/'run').mkdir(exist_ok=True)
            for file in output.iterdir():
                shutil.copy2(file,folder/'run'/file.name)
    if modes:
        comparisons=[]
        for mode,_ in modes:
            report=pilot/mode/'run/metrics.json'
            metric=json.loads(report.read_bytes())
            macro=sum(metric['classification'][label]['f1-score'] for label in added_labels)/len(added_labels)
            comparisons.append(dict(arquitectura=metric['architecture'],f1_macro_clases_nuevas=macro,
                                    cobertura=metric['coverage'],precision_sugerencias=metric['accepted_accuracy'],
                                    metricas=str(report.relative_to(pilot))))
        comparisons.sort(key=lambda item:(item['f1_macro_clases_nuevas'],item['cobertura']),reverse=True)
        target=pilot/'seleccion-validacion.json'
        temporary=target.with_suffix('.tmp')
        temporary.write_text(json.dumps(comparisons,ensure_ascii=False,indent=2),encoding='utf8')
        temporary.replace(target)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('--entrenar',action='store_true')
    parser.add_argument('--clases',nargs='+',choices=LABELS)
    parser.add_argument('--min-provisionales',type=int,default=32)
    parser.add_argument('--epochs',type=int,default=8,choices=range(1,51))
    parser.add_argument('--ajustar-backbone',type=int,default=0,choices=range(0,11))
    args=parser.parse_args()
    run(args.datos.resolve(),args.entrenar,args.clases,args.min_provisionales,args.epochs,args.ajustar_backbone)
