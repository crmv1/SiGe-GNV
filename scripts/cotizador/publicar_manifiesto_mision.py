"""Publish the deduplicated, grouped and documentary-aware training snapshot."""
import argparse
import csv
import hashlib
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

MODELS = ['Toyota Corolla', 'Hyundai Accent', 'Toyota Hiace', 'Suzuki Alto', 'Toyota RAV4',
          'Mazda Familia', 'Suzuki Swift', 'Toyota Vitz', 'Nissan Sunny', 'Suzuki Carry']
UNKNOWN = '__desconocido__'
REPO = Path(__file__).resolve().parents[2]


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def publish(root, audit_dir):
    raw = (root / 'consolidado.csv').read_bytes()
    audit = json.loads((audit_dir / 'auditoria.json').read_bytes())
    if audit['consolidado_sha256'] != hashlib.sha256(raw).hexdigest():
        raise ValueError('El consolidado cambió después de esta auditoría; se necesita un nuevo corte SHA.')
    splits = json.loads((audit_dir / 'splits.json').read_bytes())
    rows = {part: splits[part] for part in ('train', 'val', 'test')}
    seen = {}
    group_part = {}
    for part, entries in rows.items():
        for row in entries:
            sha = row['sha256']
            if sha in seen:
                raise ValueError(f'SHA repetido entre particiones: {sha} ({seen[sha]}/{part})')
            seen[sha] = part
            group = row.get('grupo')
            if group:
                if group in group_part and group_part[group] != part:
                    raise ValueError(f'Grupo filtrado entre particiones: {group}')
                group_part[group] = part
            if row.get('origen_revision') == 'ia_solo_train' and part != 'train':
                raise ValueError(f'Etiqueta IA en particion de evaluacion: {sha}')
            if not Path(row['path']).is_file():
                raise ValueError(f'Archivo ausente tras auditoria SHA: {sha}')

    counts = {}
    target_rows = Counter()
    for label in MODELS:
        by_part = {part: [r for r in rows[part] if r['modelo'] == label]
                   for part in ('train', 'val', 'test')}
        total = sum(map(len, by_part.values()))
        counts[label] = dict(train=len(by_part['train']), val=len(by_part['val']),
            test=len(by_part['test']), total=total, meta=500, faltan=max(0, 500-total),
            sobre_meta=max(0, total-500), certificacion_pendiente=sum(not r.get('certificacion_completa', False)
                for part in by_part.values() for r in part),
            proporcion={part: round(len(items)/total, 4) if total else 0
                        for part, items in by_part.items()})
        target_rows[label] = total
    unknown_counts = {part: sum(r['modelo'] == UNKNOWN for r in rows[part])
                      for part in ('train', 'val', 'test')}
    all_rows = [r for part in ('train', 'val', 'test') for r in rows[part]]
    manifest = dict(generado=datetime.now().astimezone().isoformat(),
        estado='completo' if all(target_rows[m] >= 500 for m in MODELS) else 'parcial_con_deficits',
        meta_originales_por_modelo=500, modelos=MODELS, desconocido=UNKNOWN,
        consolidado_sha256=audit['consolidado_sha256'], auditoria_sha256=audit['consolidado_sha256'],
        consolidado_size=(root / 'consolidado.csv').stat().st_size,
        consolidado_mtime_ns=(root / 'consolidado.csv').stat().st_mtime_ns,
        total_sha_unicos=len(seen), originales_sin_augmentation=True,
        elegibles_entrenamiento_total=sum(target_rows.values()),
        deficit_total=sum(max(0, 500-target_rows[m]) for m in MODELS),
        requisito_entrenamiento='Identidad humana, referencia historica individual o validacion IA documentada por SHA; archivo original SHA/integridad, autor, fuente HTTPS, licencia verificable, pHash y deduplicacion. IA solo train.',
        requisito_certificacion_adicional='Expediente confirmado y ficha temporal/tecnica completa; se informa por fila y no bloquea entrenamiento cuando existe fuente y licencia verificables.',
        grupos='Particiones sin SHA/grupo/path compartidos. grupo y grupo_fisico se preservan; grupos conservadores no equivalen a identidad fisica confirmada.',
        por_modelo=counts, desconocido_por_particion=unknown_counts,
        auditable={k:audit.get(k) for k in ('filas','sha_unicos','archivos_comprobados','archivos_con_error',
            'elegibles_opencode_unicas','elegibles_panel_sha_unicas','decisiones_individuales_ia_validas_sha',
            'grupos_con_pines_val_test_conflictivos_resueltos','filtraciones')},
        particiones=rows)
    primary = root / 'manifiesto-entrenamiento-10.json'
    copy = audit_dir / 'manifiesto-entrenamiento-10.json'
    write_json(primary, manifest)
    write_json(copy, manifest)
    print(json.dumps(dict(manifiesto=str(primary), estado=manifest['estado'],
        elegibles=manifest['elegibles_entrenamiento_total'], deficit=manifest['deficit_total'],
        por_modelo={m:counts[m] for m in MODELS}, desconocido=unknown_counts), ensure_ascii=False))
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--datos', type=Path, default=Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset')
    parser.add_argument('--auditoria', type=Path, default=REPO / 'docs/cotizador-dataset/prioritario-10-20261206-v3')
    args = parser.parse_args()
    publish(args.datos, args.auditoria)
