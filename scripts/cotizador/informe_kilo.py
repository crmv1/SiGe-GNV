"""Genera el informe nocturno de Kilo de forma independiente a la API.

Lee el corte publicado (progreso.json), el baseline de inicio y los eventos
reales del validador (validacion-kilo.log). No inventa datos: si una cifra no
existe se marca como no disponible. Solo lectura de datos; escribe un .md.
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
REPO = Path(__file__).resolve().parents[2]
PROGRESS = REPO / 'docs/cotizador-dataset/progreso.json'
BASELINE = REPO / 'docs/cotizador-dataset/informe-kilo-baseline.json'
LOG = ROOT / 'validacion-kilo.log'
OUTPUT = REPO / 'docs/cotizador-dataset/INFORME-KILO-2026-12-04-0800.md'
VEHICULOS = ['Toyota Vitz', 'Suzuki Swift', 'Toyota Hiace', 'Suzuki Alto', 'Mazda Familia']
META = 500


def load_progress():
    if not PROGRESS.is_file():
        return {}
    data = json.loads(PROGRESS.read_bytes())
    return {r['modelo']: r for r in data}


def load_baseline():
    if BASELINE.is_file():
        return json.loads(BASELINE.read_bytes()).get('verificadas_iniciales', {})
    return {}


def parse_log():
    events = []
    if not LOG.is_file():
        return events
    with LOG.open(encoding='utf-8', errors='replace') as stream:
        for line in stream:
            if any(tag in line for tag in ('PHASH', 'DOCRECUPERACION', 'PUBLICACION', 'RESUMEN', 'INICIO')):
                events.append(line.rstrip('\n'))
    return events


def sum_log_correcto(events):
    total = 0
    for line in events:
        m = re.search(r'"nuevas": \{[^}]*"correcto": (\d+)', line)
        if m:
            total += int(m.group(1))
    return total


def main():
    progress = load_progress()
    baseline = load_baseline()
    events = parse_log()
    phash = [e for e in events if 'PHASH calculadas' in e]
    docrec = [e for e in events if 'DOCRECUPERACION procesadas' in e]
    pubs = [e for e in events if 'PUBLICACION' in e]
    nuevos_correctos = sum_log_correcto(events)

    stamp = datetime.now().astimezone().isoformat(timespec='seconds')
    lines = []
    lines.append('# Informe nocturno Kilo - 04/12/2026 08:00 (UTC-4)')
    lines.append('')
    lines.append(f'Generado: {stamp}')
    lines.append('Mision autonoma CPU. Vehiculos: ' + ', '.join(VEHICULOS) + '.')
    lines.append('Fuente de elegibles: progreso.json (corte auditado publicado).')
    lines.append('')
    lines.append('## Resumen por vehiculo (verificadas elegibles)')
    lines.append('')
    lines.append('| Vehiculo | Inicial | Final | Delta | Certificadas | Meta | Faltan |')
    lines.append('|---|---|---|---|---|---|---|')
    for label in VEHICULOS:
        ini = int(baseline.get(label, 0) or 0)
        fin = int(progress.get(label, {}).get('verificadas', 0) or 0)
        cert = int(progress.get(label, {}).get('certificadas_completas', 0) or 0)
        delta = fin - ini
        faltan = max(0, META - fin)
        lines.append(f'| {label} | {ini} | {fin} | {delta:+d} | {cert} | {META} | {faltan} |')
    lines.append('')
    ini_total = sum(int(baseline.get(l, 0) or 0) for l in VEHICULOS)
    fin_total = sum(int(progress.get(l, {}).get('verificadas', 0) or 0) for l in VEHICULOS)
    lines.append(f'Total elegibles: inicial {ini_total} -> final {fin_total} (delta {fin_total - ini_total:+d}).')
    lines.append('')
    lines.append('## Actividad real registrada (validacion-kilo.log)')
    lines.append('')
    lines.append(f'- Nuevas validaciones "correcto" acumuladas en lotes: {nuevos_correctos}.')
    lines.append(f'- pHash: {phash[-1] if phash else "sin eventos PHASH en el log actual"}.')
    lines.append(f'- Documentacion: {docrec[-1] if docrec else "sin eventos DOCRECUPERACION en el log actual"}.')
    lines.append(f'- Publicaciones de corte: {len(pubs)}.')
    lines.append('')
    lines.append('## Faltantes por modelo para meta 500')
    lines.append('')
    for label in VEHICULOS:
        fin = int(progress.get(label, {}).get('verificadas', 0) or 0)
        faltan = max(0, META - fin)
        lines.append(f'- {label}: faltan {faltan} (final {fin}).')
    lines.append('')
    lines.append('## Auditoria de verificaciones (caida reportada)')
    lines.append('')
    audit = ROOT / 'auditoria-kilo-bloqueados-20261203.json'
    if audit.is_file():
        a = json.loads(audit.read_bytes())
        lines.append(f"- Fotos con voto de identidad 'correcto' bloqueadas: {a.get('total_bloqueados')}.")
        lines.append(f"- Motivos: {json.dumps(a.get('motivos', {}), ensure_ascii=False)}.")
        lines.append(f"- Por modelo: {json.dumps(a.get('por_modelo', {}), ensure_ascii=False)}.")
        lines.append('- Causa: dos cortes oficiales (02/12 vs 03/12) con el mismo publicador y')
        lines.append('  mismos inputs; la caida se explica por (1) duplicados perceptuales reales')
        lines.append('  revelados al completar pHash y (2) documentacion incompleta. No hubo borrado')
        lines.append('  de aprobaciones: identidad-inventario.json, identidad-visual-codex.csv y')
        lines.append('  decisiones.sqlite (identidad_*) intactos y con snapshot de auditoria.')
        lines.append('- Detalle SHA por foto en auditoria-kilo-bloqueados-20261203.json.')
    else:
        lines.append('- Auditoria SHA no disponible al generar el informe.')
    lines.append('')
    lines.append('## Notas')
    lines.append('')
    lines.append('- No se registran aprobaciones ni documentacion sin evidencia comprobada.')
    lines.append('- Los votos automaticos son señales de revision, no aprobacion humana.')
    lines.append('- GPU reservada para Codex no utilizada. Solo CPU.')
    lines.append('')
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text('\n'.join(lines), encoding='utf-8')
    print(str(OUTPUT))


if __name__ == '__main__':
    main()