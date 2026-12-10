"""Read-only SHA audit of human approvals against the official cut and train splits."""
import csv
import json
import os
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from dataset import perceptual_bands
from decisiones_ia import AGENT_DECISIONS, identity_votes, individual_acceptances, records, visual_identity_reviews
from openverse_flickr import license_matches

MODELS = ['Toyota Corolla', 'Hyundai Accent', 'Toyota Hiace', 'Suzuki Alto', 'Toyota RAV4',
          'Mazda Familia', 'Suzuki Swift', 'Toyota Vitz', 'Nissan Sunny', 'Suzuki Carry']
REPO = Path(__file__).resolve().parents[2]


def read_json(path, default):
    return json.loads(path.read_bytes()) if path.is_file() else default


def run(root, audit_dir, output):
    inventory = {}
    labels = defaultdict(set)
    with (root / 'consolidado.csv').open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            sha = row.get('sha256', '')
            if sha:
                inventory.setdefault(sha, row)
                labels[sha].add(row.get('modelo', ''))
    votes = identity_votes(root)
    raw_votes = {}
    decision_db = root / 'decisiones.sqlite'
    if decision_db.is_file():
        with sqlite3.connect(decision_db.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
            for table in ('identidad_revision', 'identidad_calibracion'):
                raw_votes[table] = db.execute(f'SELECT modelo,sha,decision FROM {table}').fetchall()
    table_counts = {table: {m: dict(Counter(d for label, _, d in entries if label == m))
                            for m in MODELS}
                    for table, entries in raw_votes.items()}
    all_manual = defaultdict(set)
    vote_by_sha = defaultdict(set)
    for entries in raw_votes.values():
        for label, sha, decision in entries:
            all_manual[(label, decision)].add(sha)
            vote_by_sha[sha].add((label, decision))
    human = {m: {s for (label, s), d in votes.items() if label == m and d == 'correcto'} for m in MODELS}
    split = read_json(audit_dir / 'splits.json', {'train': [], 'val': [], 'test': []})
    assigned = {(row['modelo'], row['sha256']): part
                for part in ('train', 'val', 'test') for row in split[part]}
    by_sha = defaultdict(list)
    for part in ('train', 'val', 'test'):
        for row in split[part]:
            by_sha[row['sha256']].append((part, row))
    rejected = read_json(audit_dir / 'rechazos.json', {})
    integrity = read_json(audit_dir / 'integridad.json', {})
    certification = {r['sha256']: r['motivos'] for r in read_json(audit_dir / 'certificacion-pendiente.json', [])}
    held = read_json(audit_dir / 'reservadas.json', [])
    held_by_sha = {r['sha256']: r for r in held}
    p_hash = {}
    bands = defaultdict(list)
    for sha, row in inventory.items():
        value = row.get('phash', '')
        try:
            number = int(value, 16) if len(value) == 16 else None
        except ValueError:
            number = None
        if number is not None:
            p_hash[sha] = number
            for band in perceptual_bands(number):
                bands[band].append((sha, number))

    publication_db = REPO / 'docs/cotizador-dataset/publicaciones.sqlite'
    published = set()
    if publication_db.is_file():
        with sqlite3.connect(publication_db.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
            latest = db.execute('SELECT id FROM cortes ORDER BY fecha DESC LIMIT 1').fetchone()
            if latest:
                published = set(db.execute('SELECT modelo,sha FROM verificadas WHERE corte=?', (latest[0],)))

    panel = read_json(root / 'elegibles-panel.json', {'elegibles': []}).get('elegibles', [])
    opencode = read_json(root / 'elegibles-ia-opencode.json', {'elegibles': []}).get('elegibles', [])
    panel_set = {(r.get('modelo'), r.get('sha256')) for r in panel}
    opencode_set = {(r.get('modelo'), r.get('sha256')) for r in opencode}
    visual = visual_identity_reviews(root)
    individual = individual_acceptances(list(inventory.values()), root)
    agent_raw = {name: records(root / name) for name in AGENT_DECISIONS}

    summary = []
    for model in MODELS:
        approved = human[model]
        members = {sha for sha in approved if (model, sha) in assigned}
        pending = []
        reasons = Counter()
        for sha in sorted(approved - members):
            row = inventory.get(sha)
            why = list(rejected.get(sha, []))
            if row is None:
                why.append('sha_sin_inventario')
            else:
                if labels[sha] != {model}:
                    why.append('sha_con_etiquetas_multiples')
                if sha not in p_hash:
                    why.append('pHash_pendiente')
                near = set()
                if sha in p_hash:
                    for band in perceptual_bands(p_hash[sha]):
                        near.update(other for other, value in bands[band]
                                    if other != sha and (value ^ p_hash[sha]).bit_count() <= 4)
                if near:
                    why.append('vecino_pHash_le_4')
                if not row.get('autor') or not row.get('fuente', '').startswith('https://') or not license_matches(
                        row.get('licencia', ''), row.get('licencia_url', '')):
                    why.append('atribucion_o_licencia_no_verificable')
                if sha not in integrity:
                    why.append('integridad_no_auditada')
                elif integrity[sha].get('errores'):
                    why.extend(integrity[sha]['errores'])
            if sha in held_by_sha:
                why.append('retenida_por_reserva_de_particion')
            # A pHash neighbor already included under this class explains a deliberate dedup.
            equivalent = []
            for other in sorted(near if row is not None and sha in p_hash else []):
                if (model, other) in assigned:
                    equivalent.append(other)
            if equivalent:
                why.append('duplicada_con_representante_entrenable')
            if not why:
                why.append('sin_bloqueo_demostrado_revisar_traza')
            reasons.update(set(why))
            pending.append(dict(sha256=sha, motivos=sorted(set(why)),
                                representante_sha256=equivalent[0] if equivalent else None,
                                certificacion_adicional=certification.get(sha, []),
                                oficial_reflejada=(model, sha) in published))
        summary.append(dict(modelo=model, aprobaciones_humanas_sha=len(approved),
            identidad_revision_correctas_sha=len({s for label,s,d in raw_votes.get('identidad_revision',[]) if label==model and d=='correcto'}),
            identidad_calibracion_correctas_sha=len({s for label,s,d in raw_votes.get('identidad_calibracion',[]) if label==model and d=='correcto'}),
            oficiales_reflejadas_sha=sum((model, sha) in published for sha in approved),
            integradas_en_particion_sha=len(members),
            train=sum(assigned.get((model, sha)) == 'train' for sha in approved),
            val=sum(assigned.get((model, sha)) == 'val' for sha in approved),
            test=sum(assigned.get((model, sha)) == 'test' for sha in approved),
            retenidas_fuera_de_particion=len(pending), bloqueos=dict(reasons),
            panel_sha=sum((model, sha) in panel_set for sha in approved),
            opencode_sha=sum((model, sha) in opencode_set for sha in approved),
            IA_individual_sha=sum(visual.get(sha, {}).get('decision') == 'correcto'
                                  and visual.get(sha, {}).get('sha_integridad') == sha for sha in approved),
            IA_individual_con_evidencia_sha=sum(sha in individual for sha in approved),
            certificacion_pendiente_sin_bloquear=sum(sha in certification for sha in members),
            retenidas=pending))

    result = dict(fecha=datetime.now().astimezone().isoformat(),
        metodo='SHA exacto; lectura solamente; no modifica decisiones humanas ni votos de IA.',
        tablas_humanas={table:{m:counts[m] for m in MODELS} for table,counts in table_counts.items()},
        aprobaciones_humanas_positivas_unicas=sum(len(values) for (label,decision),values in all_manual.items()
            if decision=='correcto'),
        shas_con_votos_humanos_en_conflicto=sum(len(v)>1 for v in vote_by_sha.values()),
        ultima_publicacion_sha=len(published),
        fuentes_IA={'panel_sha_modelo': len(panel_set), 'opencode_sha_modelo': len(opencode_set),
                    'certificacion_ia_kilo_csv': len(agent_raw[AGENT_DECISIONS[0]]),
                    'certificacion_ia_opencode_csv': len(agent_raw[AGENT_DECISIONS[1]]),
                    'IA_individual_integridad_sha': len(individual)},
        por_modelo=summary)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix('.tmp')
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(output)
    print(json.dumps({m['modelo']: {k: m[k] for k in ('aprobaciones_humanas_sha','oficiales_reflejadas_sha',
        'integradas_en_particion_sha','retenidas_fuera_de_particion','bloqueos')} for m in summary}, ensure_ascii=False))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--datos', type=Path, default=Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset')
    parser.add_argument('--auditoria', type=Path, default=REPO / 'docs/cotizador-dataset/prioritario-10-20261206-v2')
    parser.add_argument('--salida', type=Path, default=Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset/dataset-mision-10-20261206/auditoria-aprobaciones-humanas-10.json')
    args = parser.parse_args()
    run(args.datos, args.auditoria, args.salida)
