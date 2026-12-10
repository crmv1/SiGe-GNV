"""Lee decisiones individuales de IA con evidencia visual y SHA."""
import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlsplit

EVIDENCE_DIR = Path(__file__).resolve().parents[2] / 'docs/cotizador-dataset'
INDIVIDUAL = EVIDENCE_DIR / 'decisiones-individuales-codex.csv'
REFERENCES = EVIDENCE_DIR / 'referencias-experimentales.csv'
CALIBRATION = EVIDENCE_DIR / 'muestra-calibracion-codex.json'
AGENT_DECISIONS = ('certificacion-ia-kilo.csv', 'certificacion-ia-opencode.csv')


def identity_votes(root, calibration_only=False):
    path = root / 'decisiones.sqlite'
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        tables=['identidad_calibracion'] if calibration_only else ['identidad_revision','identidad_calibracion']
        result={}
        for table in tables:
            if db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():
                result.update({(m,s):d for m,s,d in db.execute(f'SELECT modelo,sha,decision FROM {table}')})
        return result


def human_acceptances(inventory, root):
    """Publica identidad humana documentada conservando las reservas de evaluación."""
    return documented_identity_acceptances(inventory,root,identity_votes(root))


def resource_resolutions(root,inventory):
    """Pruebas digitales de copias; no crean grupos fisicos ni votos humanos."""
    path=root/'duplicados-recurso-resueltos.json'
    if not path.is_file():return {},set()
    from cotejar_recursos_duplicados import key
    rows={r.get('sha256'):r for r in inventory};human=identity_votes(root)
    keepers={};copies=set()
    for proof in json.loads(path.read_bytes()).get('grupos',[]):
        sha=proof['sha'];row=rows.get(sha,{})
        if human.get((row.get('modelo'),sha))!='correcto':continue
        valid=True
        for member in proof['miembros']:
            if member not in rows:continue
            r=rows.get(member,{})
            try:
                p=Path(r['archivo']);st=p.stat();saved=proof['archivos'][member]
                if key(r)!=proof['recurso']:valid=False;break
                if str(p)!=saved['path'] or st.st_size!=saved['size'] or st.st_mtime_ns!=saved['mtime']:
                    with p.open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
                    if actual!=member:valid=False;break
            except (OSError,KeyError):valid=False;break
        if valid:keepers[sha]=set(proof['miembros']);copies.update(proof['copias'])
    return keepers,copies


def ai_identity_acceptances(inventory,root):
    human={sha for _,sha in identity_votes(root)}
    votes={(row['modelo'],sha):row['decision'] for sha,row in visual_identity_reviews(root).items()
           if sha not in human and row.get('sha_integridad')==sha}
    accepted,issues=documented_identity_acceptances(inventory,root,votes)
    reviews=visual_identity_reviews(root)
    for row in accepted.values():
        automated=reviews.get(row['sha256'],{}).get('metodo')=='ia_regla_calibrada'
        row['metodo_revision']='ia_regla_calibrada_documentada' if automated else 'ia_identidad_documentada'
        row['evidencia_revision']='Regla automática CLIP/SigLIP con documentación y SHA; solo entrenamiento.' if automated else 'Inspección individual IA con documentación cotejada por SHA.'
    return accepted,issues


def documented_identity_acceptances(inventory,root,votes):
    from openverse_flickr import license_matches
    from PIL import Image
    rows=list(inventory)
    representatives,resource_copies=resource_resolutions(root,rows)
    path=root/'documentacion.sqlite'
    documentation={}
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='expedientes'").fetchone():
                documentation={sha:json.loads(value) for sha,value in db.execute('SELECT sha,evidence FROM expedientes')}
    hashes={row['sha256']:int(row['phash'],16) for row in rows if row.get('phash') and len(row['phash'])==16}
    blocked={sha for _,sha in exclusions()}
    accepted={}
    issues={}
    from integridad_fotos import PhotoIntegrity
    integrity_cache=PhotoIntegrity(root)
    for row in rows:
        sha,label=row.get('sha256'),row.get('modelo')
        if votes.get((label,sha))!='correcto':
            continue
        doc=documentation.get(sha,{})
        reasons=[]
        if sha in resource_copies:reasons.append('Copia digital del mismo recurso publicado; se conserva un original humano documentado.')
        if sha in blocked: reasons.append('Descarte previo pendiente de resolver.')
        if not doc.get('documentos_confirmados'): reasons.append('Procedencia y licencia sin confirmación documental completa.')
        if not row.get('autor') or not license_matches(row.get('licencia',''),row.get('licencia_url','')):
            reasons.append('Autor o licencia del inventario incompletos.')
        if sha not in hashes:
            reasons.append('Falta huella perceptual.')
        else:
            near={other for other,value in hashes.items() if other!=sha and (value^hashes[sha]).bit_count()<=4}
            if near and not (sha in representatives and near<=representatives[sha]):
                reasons.append('Posible duplicado perceptual; requiere resolver la pareja.')
        try:
            path=Path(row.get('archivo',''))
            actual,width,height,error=integrity_cache.check(path)
            if actual!=sha:
                reasons.append('El SHA del archivo local no coincide.')
            if error:reasons.append('Archivo no disponible o ilegible.')
            elif min(width,height)<224:reasons.append('Resolución menor de 224 píxeles por lado.')
        except (OSError,ValueError,Image.DecompressionBombError):
            reasons.append('Archivo no disponible o ilegible.')
        if reasons:
            issues[sha]=reasons
            continue
        accepted[sha]=dict(row,revisada='si',metodo_revision='humano_identidad_documentada',
                           evidencia_revision='Identidad confirmada por humano y documentación cotejada por SHA.',
                           elegibilidad_entrenamiento='pendiente_grupo_o_reserva',
                           certificacion_completa=False)
    integrity_cache.close()
    return accepted,issues


def records(path=EVIDENCE_DIR / 'inspeccion-ia-400.csv'):
    if not path.is_file():
        return []
    with path.open(encoding='utf-8-sig',newline='') as stream:
        return list(csv.DictReader(stream))


def visual_identity_reviews(root):
    result={r['sha256']:r for r in records(root/'identidad-visual-codex.csv')
            if r.get('metodo')=='IA visual individual' and r.get('evidencia','').strip()}
    path=root/'reservas-revision.sqlite'
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='identidad_ia'").fetchone():
                for sha,owner,model,decision,evidence,integrity,date in db.execute('SELECT * FROM identidad_ia'):
                    if result.get(sha,{}).get('metodo')=='IA visual individual' and owner.startswith('opencode:validacion:'):
                        continue
                    result[sha]=dict(sha256=sha,propietario=owner,modelo=model,decision=decision,
                        evidencia=evidence,sha_integridad=integrity,fecha=date,
                        metodo='ia_regla_calibrada' if owner.startswith('opencode:validacion:') else 'IA visual individual')
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='validacion_automatica'").fetchone():
                humans={sha for _,sha in identity_votes(root)}
                for sha,model,decision,evidence,integrity,date in db.execute(
                        "SELECT sha,modelo,decision,evidencia,integridad,fecha FROM validacion_automatica WHERE decision='correcto' ORDER BY fecha"):
                    if sha in humans or result.get(sha,{}).get('decision')=='incorrecto':continue
                    if result.get(sha,{}).get('metodo')=='IA visual individual':continue
                    if decision!='correcto':continue
                    result[sha]=dict(sha256=sha,propietario='codex:regla-calibrada',modelo=model,decision=decision,
                        evidencia=evidence,sha_integridad=integrity,fecha=date,metodo='ia_regla_calibrada')
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='identidad_ia_revisiones'").fetchone():
                humans={sha for _,sha in identity_votes(root)}
                for sha,owner,model,decision,evidence,integrity,date in db.execute('SELECT * FROM identidad_ia_revisiones ORDER BY fecha'):
                    if sha in humans or integrity!=sha or not evidence.strip():continue
                    previous=result.get(sha,{})
                    if (previous.get('decision') in ('correcto','incorrecto')
                            and previous.get('propietario')!=owner):
                        if previous.get('propietario')!='ia_visual':continue
                        if previous.get('decision')!=decision:
                            result[sha]=dict(previous,decision='dudoso',conflicto_ia=True,
                                evidencia=previous.get('evidencia','')+' | Revision independiente '+owner+': '+evidence)
                            continue
                    result[sha]=dict(sha256=sha,propietario=owner,modelo=model,decision=decision,
                        evidencia=evidence,sha_integridad=integrity,fecha=date,metodo='IA visual individual')
    return result


def individual_decisions(path=INDIVIDUAL):
    rows = records(path)
    counts = {}
    for row in rows:
        sha = row.get('sha256')
        counts[sha] = counts.get(sha, 0) + 1
    return {row['sha256']: row for row in rows if row.get('sha256')
            and counts[row['sha256']] == 1
            and row.get('metodo') == 'IA visual individual'}


def evaluation_holds(path=INDIVIDUAL):
    holds = {sha for sha, row in individual_decisions(path).items()
             if row.get('estado') == 'retenida_evaluacion'}
    if CALIBRATION.is_file():
        sample = json.loads(CALIBRATION.read_text(encoding='utf-8'))
        holds.update(sha for stratum in sample['muestras'] for sha in stratum['sha256'])
    return holds


def source_key(url):
    parsed = urlsplit(url)
    parts = parsed.path.strip('/').split('/')
    if parsed.scheme == 'https' and parsed.hostname in ('www.flickr.com', 'flickr.com'):
        if len(parts) == 3 and parts[0] == 'photos' and parts[2].isdigit():
            return 'flickr:' + parts[2]
    return unquote(url).rstrip('/')


def source_reviewed(row, vote):
    source = source_key(row.get('fuente', ''))
    if source.startswith('flickr:'):
        return (vote.get('id_publicacion') == source.removeprefix('flickr:')
                and bool(row.get('descarga'))
                and vote.get('url_imagen_publicada') == row['descarga'])
    return (source.startswith('https://commons.wikimedia.org/wiki/File:')
            and vote.get('pagina_commons', '').isdigit())


def individual_acceptances(inventory, root, decisions=INDIVIDUAL, references=REFERENCES):
    from dataset import LABELS, LICENSES
    from openverse_flickr import license_matches
    from PIL import Image

    votes = individual_decisions(decisions)
    agent_votes = {}
    conflicts = set()
    for filename in AGENT_DECISIONS:
        path = root / filename
        for sha, vote in individual_decisions(path).items():
            if sha in agent_votes and agent_votes[sha] != vote:
                conflicts.add(sha)
            agent_votes[sha] = vote
    human_identity = identity_votes(root)
    reserved_file = root / 'reservadas.txt'
    if not (votes or agent_votes) or not references.is_file() or not reserved_file.is_file():
        return {}
    refs = records(references)
    reserved = set(reserved_file.read_text(encoding='utf-8-sig').split())
    reserved.update(row['sha256'] for row in refs)
    reserved.update(evaluation_holds(decisions))
    agent_reserved = set()
    if agent_votes and (root/'muestras-calibracion.json').is_file():
        sample = json.loads((root/'muestras-calibracion.json').read_bytes())
        agent_reserved.update(sha for cohort in sample['samples'].values() for sha in cohort)
    sources = {source_key(row['fuente']) for row in refs}
    groups = {row['grupo'] for row in refs if row.get('grupo')}
    blocked = {sha for _, sha in exclusions()}
    inventory = list(inventory)
    hashes = {row['sha256']: int(row['phash'], 16) for row in inventory
              if row.get('sha256') and row.get('phash')
              and len(row['phash']) == 16
              and all(c in '0123456789abcdefABCDEF' for c in row['phash'])}
    accepted = {}
    used_sources = set()
    documentation={}
    if (root/'documentacion.sqlite').is_file():
        with closing(sqlite3.connect((root/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='expedientes'").fetchone():
                documentation={sha:json.loads(evidence) for sha,evidence in db.execute(
                    'SELECT sha,evidence FROM expedientes')}
    for row in inventory:
        sha = row.get('sha256')
        if human_identity.get((row.get('modelo'),sha)) in ('incorrecto','dudoso'):
            continue
        vote = votes.get(sha, {})
        from_agent = vote.get('estado') in (None, '', 'pendiente') and sha in agent_votes
        if from_agent:
            vote = agent_votes[sha]
        documentary=documentation.get(sha,{})
        if (documentary.get('documentos_confirmados') and documentary.get('sha_local_coincide')
                and documentary.get('modelo')==row.get('modelo')
                and not documentary.get('reserva') and not documentary.get('cruces_perceptuales')):
            vote=dict(vote)
            if documentary.get('pagina_commons'):
                vote.update(cotejo_fuente='confirmado',pagina_commons=documentary['pagina_commons'])
        if from_agent and (sha in conflicts or sha in agent_reserved
                           or human_identity.get((row.get('modelo'), sha)) in {'incorrecto', 'dudoso'}
                           or vote.get('sha_integridad') != sha
                           or not vote.get('grupo_confirmado', '').startswith('vehiculo:')):
            continue
        if (vote.get('estado') != 'aceptada_ia' or sha in reserved or sha in blocked
                or sha in accepted or row.get('revisada') == 'descartada'
                or row.get('modelo') not in LABELS or row['modelo'] != vote.get('modelo')
                or any(not vote.get(field, '').strip() for field in
                       ('evidencia', 'grupo_confirmado', 'evidencia_grupo'))
                or vote.get('cotejo_fuente') != 'confirmado'
                or vote.get('cotejo_evaluacion') != 'sin_cruce_identificado'
                or vote.get('coincidencias_phash', '').strip() not in ('', '0')
                or vote['grupo_confirmado'] in groups
                or any(row.get(field) != vote.get(field)
                       for field in ('fuente', 'autor', 'licencia', 'licencia_url'))
                or not row.get('autor') or not row.get('archivo')
                or not source_reviewed(row, vote)
                or row.get('licencia') not in LICENSES
                or not license_matches(row['licencia'], row['licencia_url'])):
            continue
        source = source_key(row['fuente'])
        if (source in sources or source in used_sources or sha not in hashes
                or any(other != sha and (value ^ hashes[sha]).bit_count() <= 4
                       for other, value in hashes.items())):
            continue
        path = root / row['archivo']
        try:
            if path.stat().st_size > 20_000_000 or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                continue
            with Image.open(path) as image:
                if min(image.size) < 224:
                    continue
                image.load()
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
        accepted[sha] = dict(row, revisada='si', generacion=vote.get('generacion', ''),
                             angulo=vote.get('angulo', ''), grupo=vote['grupo_confirmado'],
                             metodo_revision='ia_individual', evidencia_revision=vote['evidencia'])
        used_sources.add(source)
    return accepted


def exclusions():
    legacy = {(row['modelo'],row['sha256']):row['evidencia'] for row in records()
              if row.get('estado_final')=='rechazada_ia' and row['evidencia'].strip()}
    legacy.update({(row['modelo'], sha): row['evidencia']
                   for sha, row in individual_decisions().items()
                   if row.get('estado') in {'rechazada_ia', 'duplicada_ia'}
                   and row.get('evidencia', '').strip()})
    return legacy


def grouping_constraints():
    first={}
    result=[]
    for row in records():
        if row.get('grupo_cotejo_ia'):
            key=(row['modelo'],row['grupo_cotejo_ia'])
            anchor=first.setdefault(key,row['sha256'])
            if anchor!=row['sha256']:
                result.append((row['modelo'],anchor,row['sha256'],'mismo'))
    return result
