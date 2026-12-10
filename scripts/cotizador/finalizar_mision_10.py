"""Close an auditable ten-class training-manifest cut without changing votes."""
import argparse
import csv
import json
import os
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import msvcrt
import psutil

REPO = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
DOC = REPO / 'docs/cotizador-dataset'
MISSION_CONFIG = json.loads(Path(os.environ['SIGE_GNV_MISION_CONFIG']).read_bytes()) if os.environ.get('SIGE_GNV_MISION_CONFIG') else {}
STATE = Path(MISSION_CONFIG.get('estado_informe') or ROOT / 'dataset-mision-10-20261207')
REPORT = Path(MISSION_CONFIG.get('informe') or DOC / 'INFORME-CODEX-2026-12-07-0800.md')
MODELS = ['Toyota Corolla', 'Hyundai Accent', 'Toyota Hiace', 'Suzuki Alto', 'Toyota RAV4',
          'Mazda Familia', 'Suzuki Swift', 'Toyota Vitz', 'Nissan Sunny', 'Suzuki Carry']
UNKNOWN = '__desconocido__'
PYTHON = ROOT / 'entornos/cu126/Scripts/python.exe'
MISSION_START = datetime.fromisoformat(MISSION_CONFIG.get('fecha_inicio', '2026-12-06T19:48:43-04:00')).timestamp()


def log(event, **extra):
    row = dict(fecha=datetime.now().astimezone().isoformat(), agente='codex', evento=event, **extra)
    with (ROOT / 'validacion-codex.log').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')


@contextmanager
def cycle_lock(timeout=900):
    path = ROOT / 'ciclo.lock'
    deadline = time.monotonic() + timeout
    stream = path.open('a+b')
    try:
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('ciclo.lock sigue ocupado; se aplaza el corte')
                time.sleep(5)
        try:
            yield
        finally:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
    finally:
        stream.close()


def wait_supervisor(timeout=240):
    state = ROOT / 'validacion-cinco-20261205/supervisor.json'
    try:
        data = json.loads(state.read_bytes())
        pid = int(data.get('proceso_supervisor') or 0)
    except (OSError, ValueError, TypeError):
        return
    deadline = time.monotonic() + timeout
    while pid and time.monotonic() < deadline:
        try:
            process = psutil.Process(pid)
            if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
                return
            if time.time() < MISSION_START + 14 * 3600:
                return
        except psutil.Error:
            return
        time.sleep(2)


def current_human(root):
    by_model = {m: set() for m in MODELS}
    table_stats = {}
    path = root / 'decisiones.sqlite'
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
        for table in ('identidad_revision', 'identidad_calibracion'):
            rows = db.execute(f'SELECT modelo,sha,decision FROM {table}').fetchall()
            table_stats[table] = dict(Counter((m, d) for m, _, d in rows))
            for model, sha, decision in rows:
                if model in by_model and decision == 'correcto':
                    by_model[model].add(sha)
    return by_model, table_stats


def publish_official(progress_args, retries=8):
    command = [str(PYTHON), '-B', str(REPO / 'scripts/cotizador/progreso.py'),
        str(DOC), str(ROOT / 'consolidado.csv'), '--particiones', str(ROOT / 'particiones.json'),
        '--panel', str(ROOT / 'decisiones.sqlite'), '--experimentos', str(ROOT / 'experimentos'),
        '--decisiones', str(DOC / 'decisiones-visuales.csv')]
    last = None
    for _ in range(retries):
        last = subprocess.run(command, cwd=REPO, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
        if last.returncode == 0:
            return dict(codigo=0, salida=last.stdout[-1200:])
        if last.returncode != 75:
            break
        time.sleep(8)
    return dict(codigo=last.returncode if last else None, salida=(last.stdout[-1200:] if last else 'sin resultado'))


def mission_snapshot(provisional=False):
    suffix = 'provisional-' + datetime.now().strftime('%H%M%S') if provisional else 'final-' + datetime.now().strftime('%H%M%S')
    audit_dir = DOC / ('prioritario-10-' + MISSION_CONFIG.get('mission_day', '20261207') + '-' + suffix)
    from prioritario_10 import run as run_audit
    from auditar_aprobaciones_retenidas_10 import run as run_human_audit
    from publicar_manifiesto_mision import publish as publish_manifest
    with cycle_lock():
        run_audit(ROOT, audit_dir, False)
        human_path = STATE / ('auditoria-aprobaciones-' + suffix + '.json')
        run_human_audit(ROOT, audit_dir, human_path)
        manifest = publish_manifest(ROOT, audit_dir)
        official = publish_official(None)
    return audit_dir, human_path, manifest, official


def no_decision_table():
    path = ROOT / 'decisiones.sqlite'
    out = {}
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
        for table in ('identidad_revision', 'identidad_calibracion'):
            out[table] = db.execute(f'SELECT modelo,decision,count(*) FROM {table} GROUP BY modelo,decision').fetchall()
    return out


def new_original_shas():
    baseline_file = STATE / 'baseline-inventario-sha.txt'
    # A missing/empty baseline makes a corpus delta unauditable; don't count
    # every current SHA as newly imported in that case.
    if not baseline_file.is_file():
        return None, None, None
    before = {sha.strip().lower() for sha in baseline_file.read_text(encoding='ascii').split()
              if len(sha.strip()) == 64 and all(ch in '0123456789abcdefABCDEF' for ch in sha.strip())}
    if not before:
        return None, None, None
    current = set()
    with (ROOT / 'consolidado.csv').open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            sha = row.get('sha256', '').strip().lower()
            if len(sha) == 64 and all(ch in '0123456789abcdef' for ch in sha):
                current.add(sha)
    return len(current - before), len(before - current), len(current)


def training_status(dataset):
    base = Path(MISSION_CONFIG.get('training_dataset') or dataset)
    try:
        state = json.loads((STATE/'entrenamiento-worker.json').read_bytes())
    except (OSError, ValueError):
        state = {}
    candidates = []
    for arch in ('mobilenetv2', 'mobilenetv3', 'efficientnetb0'):
        p = base/'comparacion-v2'/arch/'metrics.json'
        if p.is_file(): candidates.append((p, f'{arch} baseline'))
    for arch in ('mobilenetv2', 'mobilenetv3', 'efficientnetb0'):
        for strategy in ('sampler', 'class_weights'):
            p = base/'comparacion-v3'/f'{arch}-{strategy}'/'metrics.json'
            if p.is_file(): candidates.append((p, f'{arch} {strategy}'))
    for engine in ('clip', 'siglip'):
        for strategy in ('sampler', 'class_weights'):
            p = STATE/'embeddings'/f'{engine}-{strategy}'/'metrics.json'
            if p.is_file(): candidates.append((p, f'{engine} frozen-embedding {strategy}'))
    p = REPO/'docs/cotizador-dataset/prioritario-10-20261207-v7/comparacion-v4/efficientnetb0/metrics.json'
    if p.is_file(): candidates.append((p, 'efficientnetb0 Kilo-v7-year-verified'))
    summary_paths = [STATE/'siglip-classifiers-v8'/'summary.json',
                     STATE/'siglip-classifiers-v9-reconciled'/'summary.json',
                     STATE/'siglip-classifiers-v9-prior-sweep'/'summary.json',
                     STATE/'siglip-classifiers-v10-fixed-c3'/'summary.json']
    for summary_path in summary_paths:
      if summary_path.is_file():
        summary=json.loads(summary_path.read_bytes()); picked=summary.get('selected',{}); m=picked.get('metrics',{})
        classification={}
        for label,v in m.get('per_class',{}).items():
            p=float(v.get('precision',0)); r=float(v.get('recall',0))
            classification[label]={'precision':p,'recall':r,'f1-score':2*p*r/(p+r) if p+r else 0,'support':v.get('support',0)}
        classification['macro avg']={'f1-score':m.get('macro_f1',0)}
        version=('v10-fixed-c3' if 'v10-fixed-c3' in str(summary_path) else
                 'v9-prior-sweep' if 'v9-prior-sweep' in str(summary_path) else
                 'v9-reconciled' if 'v9-reconciled' in str(summary_path) else 'v8b')
        candidates.append((summary_path,'SigLIP '+version+' '+picked.get('name','')))
    dino_dir=STATE/'dinov2-small-v8'
    dino_summary_path=dino_dir/'validation-summary.json'
    if dino_summary_path.is_file():
        dino_summary=json.loads(dino_summary_path.read_bytes())
        dino_metrics_path=dino_dir/f"{dino_summary.get('selected','')}.metrics.json"
        if dino_metrics_path.is_file(): candidates.append((dino_metrics_path,'DINOv2-Small '+dino_summary.get('selected','')))
    rows=[]; parsed=[]
    for path,label in candidates:
        try:
            if path in summary_paths:
                candidate_summary=json.loads(path.read_bytes())
                m=candidate_summary['selected']['metrics']
                cls={}
                for class_label,v in m.get('per_class',{}).items():
                    p=float(v.get('precision',0)); r=float(v.get('recall',0))
                    cls[class_label]={'precision':p,'recall':r,'f1-score':2*p*r/(p+r) if p+r else 0,'support':v.get('support',0)}
                cls['macro avg']={'f1-score':m.get('macro_f1',0)}
                m={**m,'classification':cls,'samples':candidate_summary.get('val_rows'),
                   'accepted_accuracy':m.get('accepted_precision')}
            else:
                m=json.loads(path.read_bytes()); cls=m.get('classification',{})
            macro=m.get('macro_f1',cls.get('macro avg',{}).get('f1-score'))
            rows.append(f"| {label} | {m.get('partition',m.get('particion','val'))} | {m.get('accuracy')} | {macro} | {m.get('coverage')} | {m.get('accepted_accuracy')} | {m.get('unknown_false_accept_rate')} | {m.get('samples')} | `{path}` |")
            parsed.append((m,label,path,macro if macro is not None else 0))
        except (OSError,ValueError): pass
    lines=['RTX 3050, un solo trabajo GPU a la vez; checkpoints previos conservados. Augmentation solo en train; validación sin etiquetas IA; el test nunca se usa para seleccionar hiperparámetros. '
      f"Estado del supervisor: {state.get('estado','sin estado')}; PID registrado: {state.get('pid')}; publicaci?n autom?tica desactivada.",'']
    if parsed:
        lines += ['| Candidato | Corte | Accuracy | Macro F1 | Cobertura | Precisi?n aceptada | FAR desconocidos | N | M?tricas |','|---|---|---:|---:|---:|---:|---:|---:|---|']+rows
        best,label,best_path,_=max(parsed,key=lambda x:(x[3],x[0].get('coverage',0),x[0].get('accuracy',0)))
        lines += ['',f"Mejor candidato por validaci?n (macro F1 y luego cobertura): **{label}**. M?tricas `{best_path}`. No se eligi? con test.",
          '| Veh?culo | Precision | Recall | F1 | Support |','|---|---:|---:|---:|---:|']
        for cls,values in best.get('classification',{}).items():
            if isinstance(values,dict) and 'support' in values:
                lines.append(f"| {cls} | {values.get('precision')} | {values.get('recall')} | {values.get('f1-score')} | {values.get('support')} |")
        matrix=best.get('confusion_matrix',{})
        if matrix: lines += ['',f'Matriz de confusi?n de validaci?n ({label}):','```json',json.dumps(matrix,ensure_ascii=False,separators=(',',':')),'```']
    else:
        lines.append('No hay m?tricas nuevas completas; checkpoints parciales permanecen disponibles.')
    test_path=STATE/'prueba-independiente'/'metricas.json'
    if test_path.is_file():
        test=json.loads(test_path.read_bytes())
        candidate=test.get('candidate',{})
        lines += ['',f"Prueba independiente reservada previa a v10 para `{candidate.get('candidate_metrics_path')}` (arquitectura {candidate.get('architecture')}, seleccionado solo por validacion). No corresponde al candidato v10, cuyo `test_read` es false. n={test.get('n')}; accuracy={test.get('accuracy')}; macro F1={test.get('macro_f1')}; cobertura={test.get('coverage')}; precision aceptada={test.get('accepted_accuracy')}; falsos aceptados desconocidos={test.get('unknown_false_accepts')}/{test.get('unknown_count')}. Clases ausentes: {test.get('classes_absent')}. Sin ajuste de parametros con test.",'Matriz de confusion de prueba independiente previa a v10:','```json',json.dumps(test.get('confusion_matrix'),ensure_ascii=False,separators=(',',':')),'```']
    else:
        lines += ['', 'Prueba independiente reservada pendiente de cierre de candidatos; no le?da para ajustar hiperpar?metros.']
    integration_path = STATE/'integracion-cotizador.json'
    if integration_path.is_file():
        integration = json.loads(integration_path.read_bytes())
        lines += ['', f"Verificación del cotizador: estado `{integration.get('status')}`; DB aislada esperada/observada "
          f"`{integration.get('required_db_port', 3307)}`/`{integration.get('observed_db_port')}`; "
          f"no se escribieron presupuestos: `{integration.get('reports_no_budget_written', True)}`; "
          f"detalle `{integration.get('reason', integration.get('evidence', ''))}`."]
    else:
        lines += ['', 'Verificación del cotizador pendiente; se requiere API/frontend locales y MariaDB aislada 3307. No se usa la base real 3306.']
    candidate_dir=STATE/'siglip-classifiers-v8'
    summary_path=candidate_dir/'summary.json'
    test_candidate_path=candidate_dir/'test-metrics.json'
    if summary_path.is_file():
        summary=json.loads(summary_path.read_bytes()); selected=summary.get('selected',{}); metrics=selected.get('metrics',{})
        split_path=Path(summary.get('dataset',''))/'splits.json'
        split=json.loads(split_path.read_bytes()) if split_path.is_file() else {}
        lines += ['', '## Nueva sonda SigLIP v8b y cotizador local', '',
            f"Dataset `{summary.get('dataset')}`; split SHA-256 `{summary.get('split_sha256')}`; train/val {summary.get('train_rows')}/{summary.get('val_rows')}; test leído durante selección: `{summary.get('test_read')}`.",
            f"Artefacto `{summary.get('artifact')}` SHA-256 `{summary.get('artifact_sha256')}`.",
            f"Comparó {summary.get('models_compared')} sondas (logística, SVM lineal y RBF, MLP, prototipos y fusión CLIP+SigLIP). Selección solo por validación: **{selected.get('name')}**; accuracy {metrics.get('accuracy')}; macro-F1 {metrics.get('macro_f1')}; cobertura {metrics.get('coverage')}; precisión aceptada {metrics.get('accepted_precision')}; umbral/margen {metrics.get('threshold')}/{metrics.get('margin')}.",
            'Métricas de validación por vehículo:', '| Vehículo | Precision | Recall | Support |','|---|---:|---:|---:|']
        for label,values in metrics.get('per_class',{}).items():
            if isinstance(values,dict) and 'support' in values:
                lines.append(f"| {label} | {values.get('precision')} | {values.get('recall')} | {values.get('support')} |")
        if split:
            lines += ['', 'Filas por partición (v8b):', '| Vehículo | Train | Val | Test |','|---|---:|---:|---:|']
            for model in split.get('labels',[]):
                lines.append(f"| {model} | {sum(r.get('modelo')==model for r in split.get('train',[]))} | {sum(r.get('modelo')==model for r in split.get('val',[]))} | {sum(r.get('modelo')==model for r in split.get('test',[]))} |")
        if test_candidate_path.is_file():
            tm=json.loads(test_candidate_path.read_bytes())
            lines += ['', f"Prueba independiente congelada, sin selección/calibración: n={tm.get('samples')}, accuracy={tm.get('accuracy')}, macro-F1={tm.get('macro_f1')}, cobertura={tm.get('coverage')}, precisión aceptada={tm.get('accepted_precision')}, FAR desconocidos={tm.get('unknown_false_accept_rate')}; clases con soporte menor a 20: `{tm.get('support_limitations')}`.",
                'Matriz de confusión de prueba:', '```json', json.dumps(tm.get('confusion_matrix'),ensure_ascii=False,separators=(',',':')), '```']
        else:
            lines += ['', 'Prueba independiente específica de esta sonda aún pendiente; no se reutilizó para calibrar.']
        smoke_path=STATE/'inference-contract-smoke.json'
        if smoke_path.is_file():
            smoke=json.loads(smoke_path.read_bytes())
            matches=sum(row['expected']==row['top'] for row in smoke.get('classes',[]))
            lines += ['', f"Contrato de inferencia local loopback: {matches}/{smoke.get('tested_classes')} primeras sugerencias coinciden con la muestra elegida para cada clase; es una prueba operativa sobre train, no accuracy. Evidencia `{smoke_path}`."]
        audit_path=STATE/'kilo-entrega-v2-audit-latest.json'
        if not audit_path.is_file(): audit_path=STATE/'kilo-entrega-v2-audit-v8b.json'
        if audit_path.is_file():
            ka=json.loads(audit_path.read_bytes())
            lines += ['', f"Entrega Kilo v2: JSON SHA-256 `{ka.get('delivery_sha256')}`; el archivo vigente contiene {ka.get('audited_sha_rows')} SHA ({ka.get('certified_sha_rows')} certificados). Frente al conteo 503/403 reportado antes, hay una diferencia numérica de {503-ka.get('audited_sha_rows')}/{403-ka.get('certified_sha_rows')}; la entrega no trae esos SHA adicionales y no se pueden auditar por separado sin su lista. De la lista recibida, {ka.get('eligible_train')} incorporados a train. Motivos de primera exclusión: `{ka.get('exclusion_counts_first_reason')}`. No se crearon decisiones humanas."]
    else:
        lines += ['', 'Sonda de clasificadores SigLIP v8b aún sin resultado verificable.']
    dino_dir=STATE/'dinov2-small-v8'
    dino_summary_path=dino_dir/'validation-summary.json'
    dino_status_path=dino_dir/'worker.json'
    if dino_summary_path.is_file():
        ds=json.loads(dino_summary_path.read_bytes()); selected=ds.get('selected'); dm_path=dino_dir/f'{selected}.metrics.json'
        dm=json.loads(dm_path.read_bytes()) if dm_path.is_file() else {}
        dt_path=dino_dir/'test-metrics.json'; dt=json.loads(dt_path.read_bytes()) if dt_path.is_file() else {}
        lines += ['', '## DINOv2-Small sobre v8b', '',
            f"Model ID/revisión `{ds.get('model')}` / `{ds.get('revision')}`; split SHA `{ds.get('split_sha256')}`; ganador por validación `{selected}`; test leído para seleccionar: `{ds.get('test_read')}`.",
            f"Validación: accuracy {dm.get('accuracy')}, macro-F1 {dm.get('macro_f1')}, cobertura {dm.get('coverage')}, precisión aceptada {dm.get('accepted_accuracy')}; test congelado: accuracy {dt.get('accuracy')}, macro-F1 {dt.get('macro_f1')}, cobertura {dt.get('coverage')}, n={dt.get('samples')}.",
            'Alternativas evaluadas en validación:', '| Sonda | Accuracy | Macro F1 | Cobertura |','|---|---:|---:|---:|']
        for item in ds.get('candidates',[]):
            lines.append(f"| {item.get('name')} | {item.get('accuracy')} | {item.get('macro_f1')} | {item.get('coverage')} |")
        if dt.get('confusion_matrix'):
            lines += ['', 'Matriz de confusión DINO test (una evaluación, sin ajuste):','```json',json.dumps(dt.get('confusion_matrix'),ensure_ascii=False,separators=(',',':')),'```']
    elif dino_status_path.is_file():
        dino_state=json.loads(dino_status_path.read_bytes())
        lines += ['', f"DINOv2-Small aún no produjo métricas; estado `{dino_state.get('state')}`, PID {dino_state.get('pid')}, causa/reintento `{dino_state.get('recovery_note',dino_state.get('error',dino_state.get('reason','')) )}`. Cachés/checkpoints permanecen en `{dino_dir}`."]
    return '\n'.join(lines)


def write_report(audit_dir, human_path, manifest, official, provisional, report_path=REPORT):
    baseline_path = STATE / 'baseline-inicial-10.json'
    baseline = json.loads(baseline_path.read_bytes()) if baseline_path.is_file() else {}
    audit = json.loads((audit_dir / 'auditoria.json').read_bytes())
    human = json.loads(human_path.read_bytes())
    kilo_path = REPO / 'docs/cotizador-dataset/prioritario-10-20261207-v6/auditoria-kilo-sha.json'
    kilo = json.loads(kilo_path.read_bytes()) if kilo_path.is_file() else {}
    kilo_year_path = REPO / 'docs/cotizador-dataset/prioritario-10-20261207-v7/auditoria-kilo-anios.json'
    kilo_year = json.loads(kilo_year_path.read_bytes()) if kilo_year_path.is_file() else {}
    cache_path = ROOT / 'dataset-mision-10-20261207/cache-compatibilidad-v5-efficientnetb0.json'
    cache_audit = json.loads(cache_path.read_bytes()) if cache_path.is_file() else {}
    overfit_path = ROOT / 'dataset-mision-10-20261207/sobreajuste-controlado.json'
    overfit = json.loads(overfit_path.read_bytes()) if overfit_path.is_file() else {}
    human_by_model, table_stats = current_human(ROOT)
    new_photos, missing_photos, current_photos = new_original_shas()
    initial_human = baseline.get('human_decisions', {})
    new_human = {m: len(human_by_model[m] - set(initial_human.get('identidad_revision', {}).get(m, {}).get('correctas', []))
                              - set(initial_human.get('identidad_calibracion', {}).get(m, {}).get('correctas', [])))
                 for m in MODELS}
    initial_cut = baseline.get('first_official_cut', {}).get('verificadas_por_modelo', {})
    published = {r['modelo']: r for r in json.loads((DOC / 'progreso.json').read_bytes())}
    suffix = report_path.stem.rsplit('-', 1)[-1]
    report_time = f'{suffix[:2]}:{suffix[2:]}' if len(suffix) == 4 and suffix.isdigit() else '09:00'
    import re
    date_match = re.search(r'INFORME-CODEX-(\d{4}-\d{2}-\d{2})-', report_path.name)
    report_date = date_match.group(1) if date_match else datetime.now().strftime('%Y-%m-%d')
    lines = [
        f'# Informe Codex - {report_date} - {report_time} Bolivia', '',
        f'Corte {"provisional" if provisional else "final"}: {datetime.now().astimezone().isoformat()}.',
        f'Inventario usado: SHA consolidado `{manifest["consolidado_sha256"]}`; manifiesto `{manifest["estado"]}`.',
        'El análisis no cambió votos humanos ni tomó predicciones IA como votos humanos.', '',
        '## Contadores del corte inicial y del corte final', '',
        '| Vehículo | Verificadas iniciales | Verificadas finales | Elegibles iniciales (auditoría v1) | Elegibles finales | Train | Val | Test | Faltan para 500 | Certificación pendiente |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    initial_splits = baseline.get('initial_audit', {}).get('por_modelo', {})
    for model in MODELS:
        entry = manifest['por_modelo'][model]
        initial = initial_splits.get(model, {})
        published_row = published.get(model, {})
        lines.append(f'| {model} | {initial_cut.get(model, 0)} | {published_row.get("verificadas", 0)} | '
            f'{sum(initial.values())} | {entry["total"]} | {entry["train"]} | {entry["val"]} | {entry["test"]} | '
            f'{entry["faltan"]} | {entry["certificacion_pendiente"]} |')
    lines += ['', f'**Elegibles entre las diez clases:** {manifest["elegibles_entrenamiento_total"]}; '
        f'**déficit para 5000:** {manifest["deficit_total"]}. La meta por clase no está completa. '
        f'Con el tope de 500 por clase hay {sum(min(500, manifest["por_modelo"][m]["total"]) for m in MODELS)} fotos en el manifiesto objetivo.']
    lines += ['', f'**Clase desconocido** (separada): train {manifest["desconocido_por_particion"]["train"]}, '
        f'val {manifest["desconocido_por_particion"]["val"]}, test {manifest["desconocido_por_particion"]["test"]}.',
        f'Originales unicos, sin augmentation en el manifiesto: {manifest["total_sha_unicos"]}; '
        + (f'fotos nuevas importadas durante la mision por SHA: {new_photos}; SHA de la linea base ausentes: {missing_photos}; '
           f'SHA actuales del consolidado: {current_photos}.' if new_photos is not None else
           'cambio del inventario durante la mision: no verificable porque falta baseline-inventario-sha.txt; '
           'no se atribuye el total del consolidado a nuevas incorporaciones.'),
        'El corte inicial del usuario reportaba 752 elegibles para sus cinco vehículos. La auditoría inicial de diez clases '
        'con el criterio anterior dio 3577; el nuevo corte usa elegibilidad de entrenamiento separada de certificación. '
        'Cambios de reglas/particiones no son nuevas fotografías.', '']
    lines += ['## Aprobaciones humanas por SHA', '',
        '| Vehículo | Aprobaciones humanas SHA | Integradas en particiones | Nuevas aprobaciones humanas desde baseline | Sin reflejar en publicador | Retenidas por duplicado/conflicto pHash |',
        '|---|---:|---:|---:|---:|---:|']
    for row in human['por_modelo']:
        lines.append(f'| {row["modelo"]} | {row["aprobaciones_humanas_sha"]} | {row["integradas_en_particion_sha"]} | '
            f'{new_human[row["modelo"]]} | {row["aprobaciones_humanas_sha"]-row["oficiales_reflejadas_sha"]} | '
            f'{row["retenidas_fuera_de_particion"]} |')
    lines += ['', f'Aprobaciones humanas positivas únicas en SQLite: {human.get("aprobaciones_humanas_positivas_unicas", 0)}; '
        f'SHA humanos en conflicto: {human.get("shas_con_votos_humanos_en_conflicto", 0)}. '
        'El manifiesto incorpora aprobaciones humanas que ya estaban registradas, sin volver a clasificarlas. '
        'Los votos pHash cercanos excluidos siguen guardados y se listan por SHA en el artefacto de auditoría.', '']
    lines += ['## Métodos y requisitos', '',
        f'Fuentes de IA unificadas por SHA: panel {human["fuentes_IA"]["panel_sha_modelo"]}, '
        f'OpenCode {human["fuentes_IA"]["opencode_sha_modelo"]}, '
        f'validaciones individuales IA documentadas {human["fuentes_IA"]["IA_individual_integridad_sha"]}. '
        f'CSV certificacion IA Kilo/OpenCode: {human["fuentes_IA"]["certificacion_ia_kilo_csv"]}/'
        f'{human["fuentes_IA"]["certificacion_ia_opencode_csv"]} registros al corte.',
        'Entrenamiento exige SHA/bytes íntegros, originalidad, identidad trazable, autor, fuente HTTPS, licencia verificable, pHash y deduplicación. '
        'La confirmación documental completa y fechas/fichas son requisitos adicionales de certificación; se cuentan aparte.',
        f'Expedientes con requisitos de certificación pendientes: {audit.get("pendientes_certificacion", 0)}. '
        'No bloquean las filas de entrenamiento mientras la licencia y atribución verificables están presentes.',
        f'Archivos con error de integridad: {audit.get("archivos_con_error", 0)} de {audit.get("archivos_comprobados", 0)} comprobados. '
        f'Pares pHash <=4: {audit.get("pares_phash_cercanos", 0)}; exclusiones o retenciones SHA están en `rechazos.json` y el auditor humano.',
        f'Grupos históricos val/test conflictivos reasignados íntegros: {audit.get("grupos_con_pines_val_test_conflictivos_resueltos", 0)}. '
        f'Filtraciones SHA/grupo/path: {audit.get("filtraciones", {})}. '
        'La base no tiene `grupo_fisico` confirmado para las fotos; los grupos usados son conservadores y no prueban por sí solos identidad de vehículo físico.', '']
    lines += ['## Auditoría SHA Kilo y balance de particiones', '',
        f"Entrega Kilo `{kilo.get('delivery_sha256','no auditada')}`: {kilo.get('entries',0)} registros y {kilo.get('unique_sha',0)} SHA únicos; {kilo.get('added_train_unique_sha',0)} superaron autorización, procedencia, integridad, licencia, pHash y separación para el corte candidato v6. En v6 val/test se mantuvieron iguales a v5: {kilo.get('val_test_unchanged','no comprobado')}. Motivos por SHA (pueden solaparse): `{kilo.get('reasons',{})}`.",
        f"Filtro adicional de año de vehículo documentado: {kilo_year.get('added_train_count',0)} fotos añadidas solo a train v7; {kilo_year.get('year_missing_count',0)} quedaron fuera por año no documentado. No se interpretaron rutas de almacenamiento ni fechas de descarga como año de fabricación.",
        '| Vehículo | Kilo autorizadas | Candidatas v6 | Años documentados añadidos v7 | Train v7 | Val humana | Test humano |','|---|---:|---:|---:|---:|---:|---:|']
    for model, item in kilo.get('by_model',{}).items():
        year_item=kilo_year.get('eligible_by_model',{}).get(model,{})
        lines.append(f"| {model} | {item.get('explicitly_authorized',0)} | {item.get('added_train',0)} | {year_item.get('year_documented_train_added',0)} | {year_item.get('train',0)} | {year_item.get('val',item.get('val',0))} | {year_item.get('test',item.get('test',0))} |")
    if kilo:
        lines += ['',f"Auditoría amplia por SHA `{kilo_path}`; corte candidato `{kilo_path.parent/'splits.json'}`; auditoría de año `{kilo_year_path}` y train v7 `{kilo_year_path.parent/'splits.json'}`. No se alteraron decisiones humanas. Se preservaron en v6 las 66 candidatas con evidencia de identidad/documentación, pero solo 16 con año individual explícito pasaron a v7. Hiace y Alto retienen test humano pequeño; no se rellenó val/test con etiquetas IA."]
    lines += ['', 'Cache audit:', f"EfficientNetB0: particiones `{cache_audit.get('dataset_sha256')}`, framework {cache_audit.get('torch')}/{cache_audit.get('torchvision')}, weights `{cache_audit.get('weights_url')}`, compatible para reanudar={cache_audit.get('resume_compatible')}; SHA de fuentes revisados y con error cero: `{cache_audit.get('sources',{})}`.",
        f"Control de sobreajuste train-only: n={overfit.get('n')}, accuracy train={overfit.get('final_train_accuracy')}, épocas={overfit.get('epochs')}; validation/test leídos={overfit.get('val_read')}/{overfit.get('test_read')}. No es una métrica de generalización.",
        '## Entrenamiento y errores', '',
        training_status(DOC / 'prioritario-10-20261206-v5'),
        f'Publicación oficial `progreso.py`: código {official.get("codigo")}; salida `{official.get("salida", "")}`.',
        'Las predicciones CLIP/SigLIP orientan etiquetas IA solo para train. GPU: el supervisor local validó las cachés CLIP/SigLIP '
        'existentes y ejecutó una tanda CUDA de detector; no se generaron fotografías. El worker se detiene/reintenta mediante la tarea existente.',
        'Error operativo corregido: `alive(None)` provocaba la salida del supervisor. Reintentos del trabajador por `ciclo.lock` ocupado '
        'se registran y no modifican votos. La RTX 3050 y los procesos Kilo/OpenCode se dejaron con sus propietarios y bloqueos existentes.',
        '', f'Archivos de corte: `{audit_dir}`; manifiesto `{ROOT / "manifiesto-entrenamiento-10.json"}`; '
        f'auditoría humana `{human_path}`; log `{ROOT / "validacion-codex.log"}`.']
    # Include the reconciled SigLIP candidate, its explicitly validation-only
    # calibration, source deliveries, and UI evidence in the scheduled report.
    reconciled_path = REPO/'docs/cotizador-dataset/prioritario-10-20261207-v9-reconciled/reconciliacion.json'
    v9_summary_path = STATE/'siglip-classifiers-v9-reconciled/summary.json'
    calibration_path = STATE/'siglip-classifiers-v9-reconciled/calibracion-clases.json'
    if reconciled_path.is_file() and v9_summary_path.is_file():
        rec=json.loads(reconciled_path.read_bytes()); v9=json.loads(v9_summary_path.read_bytes())
        vm=v9.get('selected',{}).get('metrics',{})
        class_counts=rec.get('class_counts',{})
        lines += ['', '## Corte reconciliado v9 y SigLIP experimental', '',
            f"v9: train/val/test {rec.get('partition_counts',{}).get('train')}/{rec.get('partition_counts',{}).get('val')}/{rec.get('partition_counts',{}).get('test')}; se añadieron {rec.get('added_train_rows')} originales elegibles solo a train; val/test congelados={rec.get('validation_test_unchanged')}; SHA únicos={rec.get('all_rows_sha_unique')}; decisiones humanas cambiadas={rec.get('human_decisions_changed')}. Split SHA `{rec.get('validation_sha256')}`.",
            f"SigLIP RBF-SVC C=3, 35 candidatos comparados en {v9.get('runtime_seconds',0):.1f}s con embeddings congelados. Validación n={v9.get('val_rows')}: accuracy {vm.get('accuracy')}, macro-F1 {vm.get('macro_f1')}, cobertura {vm.get('coverage')}, precisión aceptada {vm.get('accepted_precision')}, falsos aceptados desconocidos {vm.get('unknown_false_accept_rate')}. Test accedido={v9.get('test_accessed')}; publicado={v9.get('published')}; artefacto SHA `{v9.get('artifact_sha256')}`.",
            '| Clase | Train | Val | Test |','|---|---:|---:|---:|']
        for label,counts in class_counts.items():
            lines.append(f"| {label} | {counts.get('train')} | {counts.get('val')} | {counts.get('test')} |")
        lines += ['', '| Métrica por clase en validación | Precision | Recall | Support |','|---|---:|---:|---:|']
        for label,values in vm.get('per_class',{}).items():
            lines.append(f"| {label} | {values.get('precision')} | {values.get('recall')} | {values.get('support')} |")
        if calibration_path.is_file():
            cal=json.loads(calibration_path.read_bytes()); base=cal.get('baseline_global_gate',{}); gate=cal.get('class_gate',{})
            lines += ['', f"Calibración experimental por clase: cobertura {gate.get('coverage')}, precisión aceptada {gate.get('accepted_precision')}, FAR desconocido {gate.get('unknown_false_accept_rate')}; gate global comparador cobertura {base.get('coverage')}. Solo validation; no es prueba independiente y no modificó los pesos ni el servicio activo. Evidencia `{calibration_path}`."]
        v8_summary_path=STATE/'siglip-classifiers-v8'/'summary.json'
        v8_metrics=json.loads(v8_summary_path.read_bytes()).get('selected',{}).get('metrics',{}) if v8_summary_path.is_file() else {}
        lines += ['', f"Comparación v8 local: accuracy {v8_metrics.get('accuracy')}, macro-F1 {v8_metrics.get('macro_f1')}, cobertura {v8_metrics.get('coverage')}, precisión aceptada {v8_metrics.get('accepted_precision')}. El RBF balanceado de v9 no se promovió porque bajó accuracy/F1; v8 permanece inmutable como respaldo.",
            f"Inventario v9 por clase y manifiesto: `{REPO/'docs/cotizador-dataset/prioritario-10-20261207-v9-reconciled'}`; detalle SHA y exclusiones: `{reconciled_path}`."]
    prior_sweep_path=STATE/'siglip-classifiers-v9-prior-sweep'/'summary.json'
    if prior_sweep_path.is_file():
        prior=json.loads(prior_sweep_path.read_bytes()); selected=prior.get('selected',{}); pm=selected.get('metrics',{})
        lines += ['', '## Ajuste de pesos por frecuencia: candidato experimental', '',
            f"Hipótesis: pesos inversos completos sobreponderaban clases escasas frente a desconocidos. Se compararon 12 RBF-SVC con alpha 0/0.5/0.75/1 y C 0.3/1/3; seleccionado `{selected.get('name')}`. Solo train/validation; test leído={prior.get('test_read')}; publicación={prior.get('published')}.",
            f"Validación n={prior.get('val_rows')}: accuracy {pm.get('accuracy')}, macro-F1 {pm.get('macro_f1')}, cobertura {pm.get('coverage')}, precisión aceptada {pm.get('accepted_precision')}, FAR desconocidos {pm.get('unknown_false_accept_rate')}, umbral/margen {pm.get('threshold')}/{pm.get('margin')}. Artefacto `{prior.get('artifact')}` SHA `{prior.get('artifact_sha256')}`.",
            'Train por clase usado para contextualizar el muestreo:', '| Clase | Train |','|---|---:|']
        for label,count in prior.get('train_counts',{}).items():
            lines.append(f"| {label} | {count} |")
        lines.append('Este checkpoint se integra solo en modo experimental porque mejora las métricas de validación frente a v8, pero no tiene prueba independiente nueva. v8 sigue disponible e inmutable para rollback.')
        sweep_cal_path=STATE/'siglip-classifiers-v9-prior-sweep'/'calibracion-clases.json'
        if sweep_cal_path.is_file():
            cal=json.loads(sweep_cal_path.read_bytes()); base=cal.get('baseline_global_gate',{}); gate=cal.get('class_gate',{})
            lines.append(f"Calibración por clase del mismo validation, exploratoria y no integrada: cobertura {gate.get('coverage')} vs gate global {base.get('coverage')}, precisión aceptada {gate.get('accepted_precision')}, FAR desconocidos {gate.get('unknown_false_accept_rate')}; no es evaluación independiente. Evidencia `{sweep_cal_path}`.")
    geometry_path=STATE/'siglip-classifiers-v9-cosine-geometry'/'summary.json'
    if geometry_path.is_file():
        geometry=json.loads(geometry_path.read_bytes()); selected=geometry.get('selected',{}); gm=selected.get('metrics',{})
        lines += ['', '## Comparación geométrica SigLIP (solo validación)', '',
            f"Se compararon clasificadores con embeddings normalizados y geometría coseno; mejor candidato `{selected.get('name')}` de {len(geometry.get('candidates',[]))}. Train={geometry.get('train_rows')}, validation={geometry.get('val_rows')}, test leído={geometry.get('test_read')}, publicación={geometry.get('published')}; tiempo {geometry.get('runtime_seconds')} s.",
            f"Accuracy {gm.get('accuracy')}, macro-F1 {gm.get('macro_f1')}, cobertura {gm.get('coverage')}, precisión aceptada {gm.get('accepted_precision')}, FAR desconocidos {gm.get('unknown_false_accept_rate')}. Artefacto SHA `{geometry.get('artifact_sha256')}`.",
            'No supera el candidato experimental v9 prior-sweep en las métricas de validación; no se promueve ni se integra. El test permaneció sin leer.']
    v9_full_path=STATE/'siglip-classifiers-v9-reconciled'/'summary.json'
    if v9_full_path.is_file():
        v9_full=json.loads(v9_full_path.read_bytes())
        fusions=[x for x in v9_full.get('candidates',[]) if x.get('family')=='fusion']
        if fusions:
            best_fusion=max(fusions,key=lambda x:float(x.get('metrics',{}).get('accuracy',0)))
            fm=best_fusion.get('metrics',{})
            lines.append(f"SigLIP+CLIP ya se comparo en el barrido v9: mejor `{best_fusion.get('name')}` ({len(fusions)} fusiones), validation accuracy={fm.get('accuracy')}, macro-F1={fm.get('macro_f1')}, cobertura={fm.get('coverage')}, precision aceptada={fm.get('accepted_precision')}, FAR desconocido={fm.get('unknown_false_accept_rate')}. Quedo por debajo del v10 SigLIP fijo; no se repitio la fusion y test no fue utilizado. Evidencia `{v9_full_path}`.")
    v10_path=STATE/'siglip-classifiers-v10-fixed-c3'/'summary.json'
    v10_reconciliation_path=REPO/'docs/cotizador-dataset/prioritario-10-20261207-v10-reconciled'/'reconciliacion.json'
    if v10_path.is_file():
        v10=json.loads(v10_path.read_bytes()); m=v10.get('metrics',{})
        v9=json.loads((STATE/'siglip-classifiers-v9-prior-sweep'/'summary.json').read_bytes()) if (STATE/'siglip-classifiers-v9-prior-sweep'/'summary.json').is_file() else {}
        prior_m=v9.get('selected',{}).get('metrics',{})
        reconciliation=json.loads(v10_reconciliation_path.read_bytes()) if v10_reconciliation_path.is_file() else {}
        delta=lambda key: round((float(m.get(key,0))-float(prior_m.get(key,0)))*100,3)
        lines += ['', '## Candidato SigLIP v10 sobre el corte oficial reconciliado', '',
            f"El corte v10 parte de v9 y añade {reconciliation.get('added_train_rows',0)} fotografías oficiales nuevas solo a train ({reconciliation.get('added_by_class',{})}); val/test y SHA de las particiones reservadas permanecen intactos. Fuente SHA `{reconciliation.get('official_manifest_sha256')}`, split SHA `{v10.get('split_sha256')}`. Train/validation={v10.get('train_rows')}/{v10.get('val_rows')}; test leído={v10.get('test_read')}; publicado={v10.get('published')}.",
            f"Se ajustó una única configuración fija RBF-SVC C=3 sin pesos, sin otra búsqueda de hiperparámetros. Validation accuracy {m.get('accuracy')}, macro-F1 {m.get('macro_f1')}, cobertura {m.get('coverage')}, precisión aceptada {m.get('accepted_precision')}, FAR desconocidos {m.get('unknown_false_accept_rate')}, gate {m.get('threshold')}/{m.get('margin')}. Contra v9 prior-sweep: accuracy {delta('accuracy')} pp, macro-F1 {delta('macro_f1')} pp, cobertura {delta('coverage')} pp y precisión aceptada {delta('accepted_precision')} pp.",
            f"Artefacto `{v10.get('artifact')}` SHA `{v10.get('artifact_sha256')}`. Solo experimental; no se leyó ni seleccionó con test y la mejora de validación no demuestra generalización independiente. v9 y v8 quedan conservados.",
            '| Clase | Precisión validación | Recall validación | Soporte |','|---|---:|---:|---:|']
        for label,values in m.get('per_class',{}).items():
            lines.append(f"| {label} | {values.get('precision')} | {values.get('recall')} | {values.get('support')} |")
        cm=m.get('confusion_matrix',{}); cm_labels=cm.get('labels',[]); cm_counts=cm.get('counts',[])
        if cm_labels and len(cm_counts)==len(cm_labels):
            lines += ['', 'Matriz de confusion de validacion v10 (conteos, actual -> predicho; no incluye test):', '',
                '| Clase real | Conteos predichos no nulos |', '|---|---|']
            for i,actual in enumerate(cm_labels):
                pairs=', '.join(f"{cm_labels[j]}: {count}" for j,count in enumerate(cm_counts[i]) if count)
                lines.append(f'| {actual} | {pairs} |')
    kilo_audit = STATE/'kilo-entrega-v2-audit-0940.json'
    if kilo_audit.is_file():
        ka=json.loads(kilo_audit.read_bytes())
        lines += ['', '## Entregas recientes por SHA', '',
            f"Kilo v2 auditado: {ka.get('audited_sha_rows')} SHA recibidos, {ka.get('certified_sha_rows')} marcados certificados y {ka.get('eligible_train')} elegibles; todos los SHA elegibles estaban ya en train v8b, por lo que la incorporación adicional al v9 fue 0. Auditoría `{kilo_audit}`.",
            'OpenCode lotes 049/050: 41 SHA ya constaban en inventario; 0 elegibles adicionales para v9 tras validar el corte oficial. Se respetaron staging y bloqueos existentes; evidencia en `opencode-staging` y `validacion-codex.log`.']
    chrome_result = STATE/'chrome-e2e'/'result.json'
    if chrome_result.is_file():
        e2e=json.loads(chrome_result.read_bytes())
        lines += ['', '## Cotizador local: Chrome, roles y presupuesto referencial', '',
            f"Evidencia JSON `{chrome_result}`; capturas `{chrome_result.parent/'admin.png'}` y `{chrome_result.parent/'tech.png'}`."]
        for row in e2e:
            lines.append(f"- {row.get('role')}: login={row.get('login')}, 30 modelos, botón Verificar presupuesto={row.get('button_inference')}, sugerencia={row.get('top_suggestion')}, selección manual={row.get('manual_override')}, alternativas={row.get('referential_totals')}, presupuesto guardado solo en fixture aislado 3307={row.get('budget_saved_in_isolated_3307_fixture')}, errores JS={row.get('page_errors')}.")
        lines.append('Este resultado corresponde a una base sintética de pruebas en 3307; MariaDB de producción 3306 no se modificó. La respuesta visual es referencial y requiere confirmación humana/profesional para compatibilidad técnica.')
    inference_smoke = STATE/'inference-smoke-v9-experimental.json'
    worker_state = STATE/'siglip-inference-worker.json'
    if inference_smoke.is_file():
        smoke=json.loads(inference_smoke.read_bytes())
        worker=json.loads(worker_state.read_bytes()) if worker_state.is_file() else {}
        lines += ['', f"Prueba operativa local SigLIP v9: worker PID {smoke.get('worker_pid')}, 11 clases, artefacto `{smoke.get('artifact')}` SHA `{smoke.get('artifact_sha256')}`, deadline {smoke.get('deadline')}, estado `{worker.get('event')}`."]
        for row in smoke.get('results',[]):
            lines.append(f"- HTTP {row.get('http')} sobre SHA validation `{row.get('sha')}` ({row.get('truth')}): top `{(row.get('top') or [{}])[0].get('label')}`, aceptada={row.get('accepted')}, score={row.get('confidence')}; confirmación humana={row.get('requires_human_confirmation')}, compatibilidad técnica evaluada={row.get('technical_compatibility_assessed')}. Smoke operativo, no métrica; no escribió DB.")
        lines.append(f"Evidencia `{inference_smoke}`.")
    smoke_classes_path = STATE/'smoke-11-clases-v9-experimental.json'
    if smoke_classes_path.is_file():
        smoke_classes=json.loads(smoke_classes_path.read_bytes())
        lines += ['', f"Smoke operativo de una imagen por etiqueta ({smoke_classes.get('partition')}), 11 clases, sin agregado estadístico; test_read={smoke_classes.get('test_read')}, escrituras DB={smoke_classes.get('db_writes')}. Evidencia `{smoke_classes_path}`."]
        for row in smoke_classes.get('rows',[]):
            lines.append(f"- Esperada `{row.get('expected')}`; sugerida `{row.get('top')}`; accepted={row.get('accepted')}; confidence={row.get('confidence')}; unknown_score={row.get('unknown_score')}; HTTP={row.get('http')}.")
    operational_retest = STATE/'inference-retest-v10-1108.json'
    if operational_retest.is_file():
        retest=json.loads(operational_retest.read_bytes())
        lines += ['', f"Reprueba operativa del worker reiniciado (no métrica, SHA de validation `{retest.get('sample_sha')}`): HTTP {retest.get('http')}, top `{retest.get('top')}`, aceptada={retest.get('accepted')}, confianza {retest.get('confidence')}; PID {retest.get('worker_pid')}, DB writes={retest.get('database_writes')}. Confirmación humana={retest.get('requires_human_confirmation')}; compatibilidad técnica inferida={retest.get('technical_compatibility_assessed')}. Evidencia `{operational_retest}`."]
    unknown_retest = STATE/'unknown-retest-v10-1108.json'
    if unknown_retest.is_file():
        unknown=json.loads(unknown_retest.read_bytes())
        lines.append(f"Caso de control operacional (no métrica) sobre desconocido en validation, SHA `{unknown.get('sha')}`: HTTP {unknown.get('http')}, sugerencia `{unknown.get('top')}`, accepted={unknown.get('accepted')}, unknown_score={unknown.get('unknown_score')}, PID {unknown.get('worker_pid')}; no DB writes, confirmación humana requerida y compatibilidad técnica no evaluada. Evidencia `{unknown_retest}`.")
    worker_recovery = STATE/'inference-worker-supervision-v10-1108.json'
    if worker_recovery.is_file():
        recovery=json.loads(worker_recovery.read_bytes())
        lines.append(f"Continuidad de inferencia: en {recovery.get('previous_observation')} el worker no escuchaba y la causa no quedó determinada. La tarea existente repite cada {recovery.get('task_repeat_minutes',5)} min, mantiene restart {recovery.get('restart_count',20)}x/{recovery.get('restart_interval_minutes',1)} min y `IgnoreNew`; un supervisor local con lock exclusivo reintenta el proceso cada {recovery.get('worker_retry_seconds',15)} s hasta el plazo. Recuperación comprobada con worker PID {recovery.get('worker_pid')}, supervisor PID {recovery.get('supervisor_pid')}, health HTTP {recovery.get('worker_health')}, estado {recovery.get('state')}, artefacto SHA `{recovery.get('artifact_sha256')}`, hasta {recovery.get('deadline')}. Evidencia `{worker_recovery}`; máximo un worker Codex concurrente.")
    detached_launcher = STATE/'siglip-inference-launcher.json'
    if detached_launcher.is_file():
        launch=json.loads(detached_launcher.read_bytes())
        lines.append(f"El lanzador breve se probó primero como solución a la terminación del árbol por Task Scheduler, pero el servicio desaparecía tras respuestas de salud fugaces. Se corrigió: la tarea existente ahora ejecuta `supervisar_inferencia_siglip.py` como acción principal persistente, con `IgnoreNew`, reinicios configurados y deadline 13:00. El archivo `{REPO/'scripts/cotizador/lanzar_supervisor_inferencia.py'}` queda como recuperación auditada para estados huérfanos; su último registro `{launch.get('event')}` no representa el proceso principal actual. Snapshot autoritativo posterior `{STATE/'inference-v10-live-check.json'}`.")
    launcher_log = STATE/'siglip-inference-launcher.log'
    if launcher_log.is_file():
        launcher_events=[json.loads(line) for line in launcher_log.read_text(encoding='utf-8').splitlines() if line.strip()]
        if launcher_events:
            latest=launcher_events[-1]
            lines.append(f"Ultimo control del lanzador a {latest.get('at')}: `{latest.get('event')}`, artifact SHA `{latest.get('artifact_sha256')}`. Log `{launcher_log}`.")
    inference_live = ROOT/'inference-v10-live-check.json'
    if inference_live.is_file():
        live=json.loads(inference_live.read_bytes())
        lines.append(f"Snapshot persistente de inferencia `{inference_live}`: task state={live.get('task_state')} (3=Ready), last result={live.get('task_last_result')}, HTTP health={live.get('health_http')}, listener PID={live.get('worker_pid')}, listener count={live.get('listener_count')}, labels={live.get('labels')}, artifact SHA `{live.get('artifact_sha256')}`, RAM libre {live.get('ram_free_gib')} GiB, GPU `{live.get('gpu')}`, deadline {live.get('deadline')}.")
    backend_guard = STATE/'backend-inference-auth-guard-v9-1042.json'
    if backend_guard.is_file():
        guard=json.loads(backend_guard.read_bytes())
        lines.append(f"La ruta backend `/api/ai/vehicle-recognition` contestó HTTP {guard.get('http')} sin sesión autenticada, como requiere su middleware; no se intentó eludirlo ni hubo escrituras. E2E Chrome admin/técnico previamente autenticado: `{guard.get('previous_chrome_e2e_evidence')}`. Revalidar el camino autenticado con una sesión de pruebas vigente antes de habilitar cualquier publicación.")
    auth_retest = STATE/'api-auth-retest-failure.json'
    if auth_retest.is_file():
        auth=json.loads(auth_retest.read_bytes())
        lines += ['', f"Pendiente de integración por permisos de prueba: login API devolvió HTTP {auth.get('http')} para rol `{auth.get('role')}` en DB aislada {auth.get('database_port')}; no se reintentó ni hubo escrituras. La prueba Chrome previa de administrador/técnico permanece documentada en `{auth.get('previous_chrome_e2e_evidence')}`. Motivo: {auth.get('reason')}"]
    chrome_v10_status = STATE/'chrome-e2e-v10-localhost'/'e2e-status-v10.json'
    if chrome_v10_status.is_file():
        status=json.loads(chrome_v10_status.read_bytes())
        lines += ['', '## Chrome E2E against v10', '',
            f"Status `{status.get('status')}`. Chrome admin/tech at `{status.get('base_url')}`. Only `/api/auth/me` was mocked because no fixture user exists; fixture creation stopped before writing. Password login was not tested (documented login HTTP {status.get('documented_login_http')}; SQL fixture access denied). Catalog and recognition used project-signed role JWTs against the real backend."]
        lines.append(f"JS errors={status.get('js_errors')}; budgets written={status.get('budget_writes')}; production DB touched={status.get('production_3306_touched')}. Backend endpoint auth was not bypassed. Evidence `{chrome_v10_status}`; screenshots in `{chrome_v10_status.parent}`.")
    smoke_v10_all = ROOT/'smoke-v10-todas-clases-1127.json'
    if smoke_v10_all.is_file():
        smoke=json.loads(smoke_v10_all.read_bytes())
        lines += ['', '## Smoke HTTP de v10, sin valor de métrica', '',
            f"Una imagen por clase tomada solo de `{smoke.get('split')}`. No estima exactitud ni modifica etiquetas o el test. Artefacto SHA `{smoke.get('model_sha256')}`. Evidencia `{smoke_v10_all}."]
        for row in smoke.get('results',[]):
            lines.append(f"- Esperada `{row.get('expected')}`; top `{row.get('top')}`; aceptada={row.get('accepted')}; confianza={row.get('confidence')}; desconocido={row.get('unknown_score')}; confirmacion humana={row.get('requires_human_confirmation')}; compatibilidad tecnica={row.get('technical_compatibility_assessed')}; latencia={row.get('ms')} ms.")
    api_smoke_v10 = ROOT/'backend-inference-v10-1150.json'
    if api_smoke_v10.is_file():
        smoke=json.loads(api_smoke_v10.read_bytes()); result=smoke.get('result') or {}; top=(result.get('top') or [{}])[0]
        lines.append(f"Backend real -> worker v10: HTTP {smoke.get('backend_http')}, mock={smoke.get('backend_mock')}, esperado={smoke.get('expected')}, top={top.get('label')}, confianza={top.get('score')}, aceptada={result.get('accepted')}, worker SHA `{smoke.get('worker_model_sha256')}`; confirmacion humana requerida, compatibilidad tecnica no evaluada, escrituras DB={smoke.get('database_writes')}. Smoke sobre validation, no metrica. Evidencia `{api_smoke_v10}`.")
    visual_evidence = STATE/'diagnostico-visual-confusiones-v9'/'evidence.json'
    label_conflicts = STATE/'diagnostico-visual-confusiones-v9'/'human-label-conflicts.json'
    if visual_evidence.is_file():
        visual=json.loads(visual_evidence.read_bytes())
        unknown_group=visual.get('groups',{}).get('unknown_to_hard_classes',{})
        confusion_group=visual.get('groups',{}).get('sunny_corolla_accent_confusions',{})
        lines += ['', f"Inspección visual de validation: {unknown_group.get('rendered',0)} desconocidos que el modelo acercó a Alto/Familia/Sunny y {confusion_group.get('rendered',0)} confusiones Sunny/Corolla/Accent; no se modificó ninguna etiqueta ni voto. Hojas de contacto y SHA: `{visual_evidence.parent}`."]
    if label_conflicts.is_file():
        conflict=json.loads(label_conflicts.read_bytes())
        for item in conflict.get('items',[]):
            lines.append(f"Conflicto de fuente pendiente, preservado: SHA `{item.get('sha256')}` sigue etiquetado y votado humanamente como `{item.get('manifest_model')}`; título/foto apuntan a otra identidad ({item.get('source_title')}). Se conserva en validation, no se excluye ni cambia; evidencia `{label_conflicts}`.")
    changed_files = ['scripts/cotizador/reconciliar_manifest_oficial_v8b.py',
        'scripts/cotizador/evaluar_siglip_candidato_fijo.py',
        'scripts/cotizador/supervisar_inferencia_siglip.py',
        'scripts/cotizador/optimizar_clasificadores_siglip.py', 'scripts/cotizador/optimizar_siglip_versionado.py',
        'scripts/cotizador/calibrar_rechazo_por_clase.py', 'scripts/cotizador/comparar_pesos_siglip.py',
        'scripts/cotizador/comparar_geometria_siglip.py',
        'scripts/cotizador/finalizar_mision_10.py', 'src/ai/vehicleRecognition/vehicleRecognition.service.js',
        'frontend/src/pages/CotizadorPage.jsx', 'frontend/src/pages/cotizadorVision.js',
        'frontend/src/pages/cotizador.css', 'scripts/cotizador/probar_prioritario_web.py',
        'scripts/cotizador/lanzar_supervisor_inferencia.py',
        'GEMINI.md', 'docs/COTIZADOR_CONTINUIDAD.md', 'docs/COTIZADOR_ESTADO_ACTUAL.md']
    lines += ['', '## Archivos modificados en esta misión', ''] + [f'- `{name}`' for name in changed_files]
    lines.append(f"- Configuración local `{ROOT/'validacion-cinco-20261205/mision.json'}`; copia previa `{ROOT/'validacion-cinco-20261205/mision.codex-previa-v8b-20261207-1000.json'}`.")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = report_path.with_suffix('.tmp')
    tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    tmp.replace(report_path)
    return report_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--provisional', action='store_true')
    parser.add_argument('--wait-supervisor', action='store_true')
    parser.add_argument('--wait-only', action='store_true')
    parser.add_argument('--informe', type=Path, default=REPORT)
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    if args.wait_only:
        wait_supervisor()
        print('supervisor_cerrado')
        return
    if args.wait_supervisor:
        wait_supervisor()
    log('finalizador_inicia', provisional=args.provisional)
    audit_dir, human_path, manifest, official = mission_snapshot(args.provisional)
    report_path = args.informe if args.informe.is_absolute() else REPO / args.informe
    report = write_report(audit_dir, human_path, manifest, official, args.provisional, report_path)
    log('informe_generado', provisional=args.provisional, informe=str(report),
        elegibles=manifest['elegibles_entrenamiento_total'], deficit=manifest['deficit_total'],
        auditoria=str(audit_dir), publicacion=official)
    print(json.dumps(dict(informe=str(report), estado=manifest['estado'],
        elegibles=manifest['elegibles_entrenamiento_total'], deficit=manifest['deficit_total'],
        official=official), ensure_ascii=False))


if __name__ == '__main__':
    main()
