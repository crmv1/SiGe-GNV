"""Genera el informe verificable de la misión local de defensa."""
import json
import hashlib
import os
import subprocess
import sys
import argparse
from datetime import datetime
from pathlib import Path


def read(path):
    try:
        return json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return {}


def pct(v):
    return "n/d" if v is None else f"{100 * float(v):.2f}%"


def sha_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true", help="Valida fuentes y métricas sin crear el informe final.")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    root = Path(os.environ["LOCALAPPDATA"]) / "SIGE-GNV-Dataset"
    state = root / "dataset-mision-10-20261207"
    py = Path(sys.executable)
    subprocess.run([str(py), "-B", str(repo / "scripts/cotizador/registrar_checkpoint_defensa.py")],
                   check=True, timeout=30)
    v10_dir = state / "siglip-classifiers-v10-fixed-c3"
    v10 = read(v10_dir / "summary.json")
    specialist = read(state / "siglip-specialist-v10-cluster-1509" / "summary.json")
    chrome = read(state / "chrome-ten-models-v10-1525" / "resultado.json")
    budget = read(state / "chrome-budget-history-1528" / "resultado.json")
    checkpoint_dir = state / "checkpoints-defensa"
    checkpoints = sorted(checkpoint_dir.glob("checkpoint-*.json"), key=lambda p: p.stat().st_mtime) if checkpoint_dir.exists() else []
    latest = read(checkpoints[-1]) if checkpoints else {}
    best = (v10.get("selected") or {}).get("metrics", {})
    specialist_metrics = ((specialist.get("best_validation_variant") or {}).get("best") or {}).get("metrics", {})
    cm = (best.get("confusion_matrix") or {}).get("counts", [])
    labels = (best.get("confusion_matrix") or {}).get("labels", [])
    per_class = best.get("per_class", {})
    lines = []
    lines += ["# Informe Codex: defensa SIGE-GNV VC Gas — 7 de diciembre de 2026, 22:00", "",
              f"Generado: {datetime.now().astimezone().isoformat()}", "",
              "## Estado y decisión", "",
              "El modelo SigLIP v10 permanece como candidato experimental de inferencia local. Se conserva el artefacto original y no se publicó un modelo nuevo. La prioridad de esta misión fue la integración del cotizador y la calidad de reconocimiento; no se fijó una cuota obligatoria de fotografías.", "",
              "## Reconocimiento visual", "",
              f"Corte v10: `{v10.get('dataset','n/d')}`; train={v10.get('train_rows','n/d')}, validación={v10.get('val_rows','n/d')}; split SHA-256 `{v10.get('split_sha256','n/d')}`.",
              f"Artefacto: `{v10_dir / 'best-validation-candidate.joblib'}`; SHA-256 `{v10.get('artifact_sha256','n/d')}`; seleccionado exclusivamente por validación en la corrida v10.",
              f"Validación v10 (n={v10.get('val_rows','n/d')}): accuracy {pct(best.get('accuracy'))}; macro F1 {pct(best.get('macro_f1'))}; cobertura {pct(best.get('coverage'))}; precisión aceptada {pct(best.get('accepted_precision'))}; falsa aceptación desconocidos {pct(best.get('unknown_false_accept_rate'))}. Umbral de aceptación: confianza {best.get('threshold','n/d')}, margen {best.get('margin','n/d')}.",
              "", "### Resultados por clase en validación v10", "",
              "| Clase | Precisión | Recall | F1 derivado | n |", "|---|---:|---:|---:|---:|"]
    for label in labels:
        m = per_class.get(label, {})
        p, r = m.get("precision", 0), m.get("recall", 0)
        f1 = 2*p*r/(p+r) if p+r else 0
        lines.append(f"| {label} | {pct(p)} | {pct(r)} | {pct(f1)} | {m.get('support','n/d')} |")
    lines += ["", "Matriz de confusión v10, filas=clase real y columnas=predicción. Orden: " + ", ".join(labels) + ".", "",
              "```json", json.dumps(cm, ensure_ascii=False), "```", "",
              "Confusiones prioritarias observadas: Accent→Sunny 9; Sunny→desconocido 15 y Familia 2; Corolla→desconocido 21, Sunny 5 y Alto/Familia 1 cada uno. Alto tiene 14 casos en validación, Familia 22 y Sunny 54; los denominadores limitan la lectura de clases pequeñas.", "",
              "La auditoría por SHA revisó los errores de validación de las cinco clases prioritarias contra `identidad_revision` en modo solo lectura: 63 errores del clasificador; 35 de esas imágenes tienen una decisión humana `correcto`. Se inspeccionaron ejemplos difíciles documentados: Mazda Familia Van `07169087427bf8e9…` (predicho desconocido, 97.43%); Nissan Sunny 1994 `d3070e2613049c53…` (predicho desconocido, 95.10%); Hyundai Accent de rally `0bbf953bedd8365c…` (predicho Sunny, 59.70%). Sus votos y etiquetas no se alteraron; sus SHA, fuente, autor/licencia y grupos están en `auditoria-errores-validacion-v10/errores.jsonl`. Son errores de validación y no se movieron a train.", "",
              "### Prueba de especialista", "",
              f"Se compararon cuatro RBF-SVC del subgrupo Corolla/Accent/Vitz/Sunny/Familia/Alto/desconocido con C=0.5/3 y pesos equilibrados/sin pesos; se mezclaron sus probabilidades dentro del grupo usando α=0.25/0.5/0.75/1. Solo se leyeron embeddings cacheados y train/val; test no se leyó, decisiones humanas no se modificaron. Mejor variante: C={((specialist.get('best_validation_variant') or {}).get('C','n/d'))}, class_weight={((specialist.get('best_validation_variant') or {}).get('class_weight','n/d'))}, α={((specialist.get('best_validation_variant') or {}).get('best') or {}).get('alpha','n/d')}. Accuracy {pct(specialist_metrics.get('accuracy'))}; macro F1 {pct(specialist_metrics.get('macro_f1'))}; cobertura {pct(specialist_metrics.get('coverage'))}; precisión aceptada {pct(specialist_metrics.get('accepted_precision'))}.",
              "El cambio fue pequeño: macro F1 +0.12 puntos porcentuales, accuracy sin cambio y cobertura +0.12 puntos. Sunny recall subió de 66.67% a 68.52%; Familia precision subió de 69.23% a 72.00%; Accent recall bajó de 81.16% a 79.71%; Corolla y Alto no cambiaron. No se guardó ni integró el especialista; v10 continúa como artefacto de respaldo y servicio experimental.", "",
              "## Evaluación independiente y límites", "",
              "No se reporta una nueva accuracy de test para v10. El conjunto de test de v10 tiene 560 imágenes, pero sus 560 SHA coinciden exactamente con los tests de los cortes v8, v8b y v9, que ya se evaluaron para comparar modelos. Reutilizarlo ahora no daría una prueba final independiente. Sus soportes son Corolla 38, Accent 20, Alto 3, Familia 19, Hiace 1, Swift 51, RAV4 130, Vitz 46, Sunny 78, Carry 48 y desconocido 126.",
              "El test histórico n=70 (accuracy 72.86%) corresponde a otro SigLIP anterior y no evalúa v10; no contiene Corolla ni Hiace. No se incorporaron imágenes sintéticas ni se reutilizó test para tuning en esta misión. No llegó un lote Kilo/OpenCode con marcador listo para importar al último sondeo verificable.", "",
              "OpenCode entregó el lote `2026-12-05-entrega-050` (21 filas: Sunny 10, Accent 3, Swift 3, Hiace 2, Alto 2, Familia 1). Importador verificó integridad y licencias; todas seguían `revisada=no`. El publicador oficial informó `PUBLICACION nada nuevo; consolidado=35104; descartes={\"pHash_duplicada\":1072}`. Auditoría focal: 21/21 SHA ya existían en consolidado y su distancia pHash mínima fue 0; no hubo incorporación duplicada ni se modificaron decisiones.", "",
              "## Integración y pruebas funcionales", "",
              "La API React/Node local sirve el modelo SigLIP v10 en modo experimental mediante el worker local de Python. La respuesta entrega ranking y confianza individual, exige confirmación humana y marca explícitamente que no evaluó compatibilidad técnica. La compatibilidad e instalación las confirma el taller.",
              "Chrome probó diez modelos y desconocido con una imagen verificada por SHA de la partición de validación por clase, en sesiones de administrador y técnico: 22 llamadas reales al backend de inferencia; cero errores JavaScript; selección manual comprobada; catálogo de 30 vehículos y seis precios comprobados; cero escrituras de cotizaciones en ese smoke. Las imágenes son smoke funcional, no una evaluación de exactitud ni fotos nuevas independientes.",
              f"Evidencia: `{state / 'chrome-ten-models-v10-1525' / 'resultado.json'}`; capturas `{state / 'chrome-ten-models-v10-1525' / 'administrador-diez-modelos.png'}` y `tecnico-diez-modelos.png`.",
              "Flujo de guardado de presupuesto probado en Chrome con fixture aislado Corolla 2012: alternativa quinta generación + cilindro 60 L, total referencial 11.300 Bs; registro #3 apareció en el historial luego de recargar. Solo se escribió en la base de prueba identificada por `X-DB-Puerto: 3307`; producción 3306 no fue contactada ni modificada.",
              f"Evidencia de guardado/historial: `{state / 'chrome-budget-history-1528' / 'resultado.json'}` y capturas `presupuesto-guardado.png`, `historial-tras-recarga.png`.",
              "### Login y fixtures de prueba", "",
              "El login real de administrador/técnico sigue bloqueado en la base aislada: las cuentas de prueba del documento devolvieron HTTP 401; comprobaciones de `/api/auth/me` para IDs 5, 6 y 7 también devolvieron 401. La batería `scripts/validacion-final.js` volvió a detenerse el 7 de diciembre antes de `sembrar()` en su primera consulta de solo lectura, con `ER_ACCESS_DENIED_ERROR` para la conexión directa a 3307. La API activa sí responde `/api/health` con `status=ok`, `database=connected` y `X-DB-Puerto: 3307`; esto confirma el backend, no el login de usuario. No se cambiaron contraseñas, permisos ni datos. El smoke de roles usó JWT temporales firmados con la clave local y simuló únicamente `/api/auth/me`; las demás rutas y el servicio de inferencia respondieron desde el backend real. Por ello no se presenta como prueba de inicio de sesión.",
              "| Prueba | Resultado |", "|---|---|", "| Administrador, rol y acceso al cotizador | API real con JWT temporal; `/auth/me` de prueba |", "| Técnico, rol y acceso al cotizador | API real con JWT temporal; `/auth/me` de prueba |", "| Login con usuario/contraseña real | Bloqueado por fixtures/credenciales de MariaDB 3307 |", "| Botón Verificar presupuesto y confianza por predicción | 22/22 llamadas HTTP 200 |", "| Selección manual y precios | Correcto; precios de catálogo confirmados |", "| Guardar presupuesto e historial | Correcto; #3, 11.300 Bs en 3307 |", "| Base de producción 3306 | Sin conexiones de prueba ni escrituras |", "",
              "## Servicio y continuidad", "",
              f"Último checkpoint local: `{checkpoints[-1] if checkpoints else 'no disponible'}`.",
              f"Health SigLIP: `{(latest.get('inference') or {}).get('http',{})}`; hash coincide con el artefacto: `{(latest.get('inference') or {}).get('health_hash_matches')}`.",
              f"API: `{(latest.get('backend') or {}).get('http')}`; RAM disponible {((latest.get('memory') or {}).get('available_gib','n/d'))} GiB; GPU {json.dumps(latest.get('gpu'),ensure_ascii=False)}.",
              "La tarea `SIGE-GNV-Codex-Inferencia-Local` quedó persistente sin vencimiento operativo, usa el worker local y reintenta fallos recuperables. El servicio estable continúa en CPU durante el ajuste; la RTX 3050 ejecutó un solo fine-tuning SigLIP parcial a la vez, con checkpoints por epoch y reanudación local hasta las 22:00.", "",
              "## Iniciar los servicios locales", "", "```powershell", ".\\scripts\\iniciar-defensa.ps1  # v10 estable, recomendado para la defensa",
              ".\\scripts\\iniciar-defensa.ps1 -V11  # iniciar v11 experimental con >=2 GiB libres",
              "Invoke-RestMethod http://127.0.0.1:3188/health",
              "Invoke-RestMethod http://127.0.0.1:3100/api/health", "```", "",
              "## Pendientes", "",
              "- Recuperar acceso autorizado al fixture aislado 3307 y provisionar cuentas de prueba administrador/técnico sin tocar 3306.",
              "- Construir una prueba final nueva con SHA/grupos sin solapamiento previo, con más muestras Alto, Hiace y Familia; v10 test no sirve como independiente por reutilización histórica.",
              "- Si un nuevo candidato supera de forma reproducible a v10 en evaluación independiente, ejecutar pruebas de publicación; de momento v10 permanece experimental.",
              "- No se modificaron decisiones humanas ni se hicieron cambios en la base principal.", ""]

    # Latest mission: label cleanup, Kilo additions, clean partial fine-tune,
    # frozen validation winner and the one-time independent holdout if available.
    label_audit = read(state / "auditoria-etiquetas-v11-resumen.json")
    clean = read(repo / "docs/cotizador-dataset/prioritario-10-20261207-v11-independent-clean/audit-cleaning.json")
    holdout_audit = read(state / "holdout-v11-opencode-v2-metadata-audit.json")
    correction_audit = read(state / "opencode-corrections-v2-audit.json")
    def correction_class_counts(action):
        counts = {}
        for row in correction_audit.get("rows", []):
            if row.get("action") == action:
                label = row.get("current_class") or "(sin clase)"
                counts[label] = counts.get(label, 0) + 1
        return dict(sorted(counts.items()))
    correction_source_classes = correction_class_counts("correccion_propuesta")
    quarantine_source_classes = correction_class_counts("cuarentena_propuesta")
    curated_clean = read(repo / "docs/cotizador-dataset/prioritario-10-20261207-v11-opencode-v2-clean/audit-cleaning.json")
    curated_metrics = read(state / "siglip-partial-v11-opencode-v2-20261207/metrics.json")
    curated_identity = read(state / "siglip-partial-v11-opencode-v2-20261207/identity.json")
    last2_metrics = read(state / "siglip-partial-v11-opencode-v2-last2-20261207/metrics.json")
    last2_identity = read(state / "siglip-partial-v11-opencode-v2-last2-20261207/identity.json")
    crop_summary = read(state / "siglip-crop-v11-opencode-v2/summary.json")
    specialist_summary = read(state / "siglip-specialist-v11-opencode-v2-20261207/summary.json")
    curated_embedding = read(state / "siglip-classifiers-v11-opencode-v2-clean/summary.json")
    partial_dir = state / "siglip-partial-v11-independent-20261207"
    partial_metrics = read(partial_dir / "metrics.json")
    partial_identity = read(partial_dir / "identity.json")
    sha_records = read(partial_dir / "validation-artifact-sha.json")
    quarantine = read(state / "siglip-partial-provisional-v11g-20261207/quarantine-independent-holdout.json")
    frozen = read(state / "siglip-seleccion-validacion-congelado-20261207/selection.json")
    final_test = read(state / "siglip-seleccion-validacion-congelado-20261207/independent-holdout-metrics.json")
    holdout_v2_audit = read(root / "intercambio/correcciones-v11/audit-muestra-v2-codex.json")
    manifest_match = read(root / "intercambio/correcciones-v11/v11-match-audit-codex.json")
    api_readonly = read(root / "diagnostico-cotizador-lectura.json")
    v11_smoke = read(state / "v11-experimental-contract-smoke.json")
    lines += ["## Unificación y depuración v11", "",
        f"Corte entrenable: `{repo / 'docs/cotizador-dataset/prioritario-10-20261207-v11-independent-clean'}`; SHA `{clean.get('split_sha256','n/d')}`; train={clean.get('train_rows','n/d')}, validación={clean.get('val_rows','n/d')}, test del corte={clean.get('test_rows_metadata_only','n/d')} (sin leer). Kilo incorporó {clean.get('added_kilo_train_rows','n/d')} SHA solo a train; {clean.get('added_kilo_by_class',{})}.",
        f"La verificación de independencia después de unir Kilo excluyó {clean.get('holdout_sha_or_phash_le4_collisions','n/d')} fotos de Kilo: {clean.get('added_kilo_holdout_collision_excluded','n/d')} con SHA exacto y/o pHash≤4 frente al holdout OpenCode. No se usaron píxeles, labels ni métricas del holdout en esa depuración. El corte final pasa con SHA={holdout_audit.get('sha_overlap','n/d')}, grupos={holdout_audit.get('group_overlap','n/d')}, pHash≤4={holdout_audit.get('phash_le_4_overlap','n/d')}.",
        f"El corte inicial apartó {clean.get('excluded_train_suspect_rows','n/d')} filas dudosas de train y {clean.get('excluded_val_suspect_rows','n/d')} de validation. El manifiesto versionado OpenCode v2 ya fue recibido y auditado; sus cuarentenas y cambios propuestos se resumen abajo. No se alteraron votos humanos; el corte de entrenamiento actual es v11 OpenCode v2 limpio.",
        f"La auditoría OpenCode contiene {label_audit.get('unique_warning_sha','n/d')} SHA únicos: Sunny 30, Accent 26, Corolla 6; las otras siete clases no tuvieron alertas en esa fuente, lo cual no certifica ausencia de errores. Manifiesto de correcciones listo: `{label_audit.get('corrections_manifest_ready','n/d')}`.",
        "La corrida `siglip-partial-provisional-v11g-20261207` se conserva en cuarentena y no se selecciona ni se prueba: se detectó que su dataset contenía 31 fotografías del holdout. No se leyeron métricas/test para ajustar hiperparámetros. El corte independiente limpio usa otro split SHA.", "",
        "## Fine-tuning SigLIP parcial sobre RTX 3050", ""]
    lines += ["### Auditoría coordinada de correcciones OpenCode v2", "",
        f"Manifiesto `2026-12-07-v2-coordinado`, SHA `{correction_audit.get('manifest_sha256','n/d')}`; 0 errores de integridad/cruce. Acciones: 38 correcciones propuestas, 100 cuarentenas, 87 alias. Correcciones por clase actual: `{json.dumps(correction_source_classes, ensure_ascii=False)}`; cuarentenas por clase: `{json.dumps(quarantine_source_classes, ensure_ascii=False)}`. Todas las 38 correcciones y 100 cuarentenas requieren revisión visual humana; votos/historial ya presentes: {correction_audit.get('human_vote_present_by_action',{})}. OpenCode no confirmó visualmente ninguna, por ello no se reasignaron clases.",
        f"El corte derivado apartó {curated_clean.get('excluded_rows','n/d')} filas sin voto humano ({curated_clean.get('excluded_by_action',{})}); mantuvo {curated_clean.get('human_approved_conflict_rows_kept','n/d')} filas con aprobación humana en su clase original. Votos humanos modificados: `{curated_clean.get('human_decisions_modified','n/d')}`. Nuevo split SHA `{curated_clean.get('split_sha256','n/d')}`, train {curated_clean.get('train_after','n/d')}, validation {curated_clean.get('val_after','n/d')}; test metadata {curated_clean.get('test_rows_after','n/d')} intacto.",
        f"Cruce SHA manifiesto→train/validation: correcciones {manifest_match.get('results',{}).get('correcciones',{}).get('matches_by_partition',{})} (0 cambios de etiqueta); cuarentenas {manifest_match.get('results',{}).get('cuarentena',{}).get('matches_by_partition',{})} (0 cambios); alias {manifest_match.get('results',{}).get('alias_verificados',{}).get('matches_by_partition',{})} (0 cambios). Manifiesto y auditoría del corte tienen SHA completo `{manifest_match.get('manifest_sha256','n/d')}`. No se aplicaron relabels sin revisión humana.",
        f"Holdout frente al corte derivado: SHA={holdout_audit.get('sha_overlap','n/d')}, grupos={holdout_audit.get('group_overlap','n/d')}, pHash≤4={holdout_audit.get('phash_le_4_overlap','n/d')}; no se abrieron imágenes ni se usaron etiquetas/métricas en este cotejo.",
        f"Experimento de fine-tuning sobre v11 + correcciones documentales: `{(curated_identity.get('identity') or {}).get('model','SigLIP')}`; split SHA `{(curated_identity.get('identity') or {}).get('split_sha256','n/d')}`; estado `{(curated_identity.get('identity') or {}).get('test_rows_read','n/d')}` para lectura de test.", ""]
    if curated_metrics.get("history"):
        cv = max(curated_metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
        lines.append(f"Mejor época v11 OpenCode v2 por accuracy: {cv['epoch']}; accuracy {pct(cv['val'].get('accuracy'))}, macro F1 {pct(cv['val'].get('macro_f1'))}, cobertura {pct(cv['val'].get('coverage'))}, precisión aceptada {pct(cv['val'].get('accepted_precision'))}, FAR desconocidos {pct(cv['val'].get('unknown_false_accept_rate'))}. Test no leído.")
        cval = cv["val"]
        clabels = cval.get("confusion_matrix", {}).get("labels", [])
        lines += ["", "#### Validation por clase — v11 OpenCode v2", "", "| Clase | Precision | Recall | F1 | n |", "|---|---:|---:|---:|---:|"]
        for label in clabels:
            row = cval.get("per_class", {}).get(label, {})
            lines.append(f"| {label} | {pct(row.get('precision'))} | {pct(row.get('recall'))} | {pct(row.get('f1-score'))} | {row.get('support','n/d')} |")
        lines += ["", "Matriz de confusión de validation, filas=real y columnas=predicción, orden: " + ", ".join(clabels) + ".", "", "```json", json.dumps(cval.get("confusion_matrix", {}).get("counts", []), ensure_ascii=False), "```", ""]
    if last2_metrics.get("history"):
        lv = max(last2_metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
        lc = (last2_identity.get("identity") or {})
        lines.append(f"Fine-tuning v11 OpenCode v2 adicional (últimas dos capas visuales, lr={lc.get('lr_backbone')}, test no leído): mejor epoch {lv['epoch']}, accuracy {pct(lv['val'].get('accuracy'))}, Macro F1 {pct(lv['val'].get('macro_f1'))}, cobertura {pct(lv['val'].get('coverage'))}, precisión aceptada {pct(lv['val'].get('accepted_precision'))}, FAR desconocidos {pct(lv['val'].get('unknown_false_accept_rate'))}.")
    if crop_summary:
        crop_selected = crop_summary.get("selected", {})
        crop_metrics = crop_selected.get("metrics", {})
        crop_gate = crop_metrics.get("acceptance_gate_global") or {}
        lines.append(f"Experimento exploratorio de recortes de vehículo: detector {crop_summary.get('detector_weights_sha256','n/d')}; {crop_summary.get('models_compared','n/d')} clasificadores sobre embeddings de train/validation, split SHA `{crop_summary.get('split_sha256','n/d')}`. Mejor validation `{crop_selected.get('name','n/d')}`: accuracy {pct(crop_metrics.get('accuracy'))}, Macro F1 {pct(crop_metrics.get('macro_f1'))}, coverage {pct(crop_gate.get('coverage'))}, precisión aceptada {pct(crop_gate.get('accepted_precision'))}, FAR {pct(crop_gate.get('unknown_false_accept_rate'))}; artifact SHA `{crop_summary.get('artifact_sha256','n/d')}`. Investigación solamente, sin test/holdout, sin publicación ni cambio del freeze.")
    if specialist_summary:
        specialist = specialist_summary.get("selected_validation_only", {}).get("best", {})
        sm = specialist.get("metrics", {})
        sg = sm.get("acceptance_gate_validation_only", {})
        baseline_sm = specialist_summary.get("baseline", {})
        stale = specialist_summary.get("train_embedding_audit", {}).get("stale_cache_label_count", 0) + specialist_summary.get("validation_embedding_audit", {}).get("stale_cache_label_count", 0)
        duplicate_keys = specialist_summary.get("train_embedding_audit", {}).get("duplicate_cache_key_entries", 0) + specialist_summary.get("validation_embedding_audit", {}).get("duplicate_cache_key_entries", 0)
        lines += ["### Especialista de confusiones sobre el corte limpio", "",
            f"SVC de 7 clases de confusión entrenado con {specialist_summary.get('focus_train_rows','n/d')} filas train, junto al SVC global de referencia. Split `{specialist_summary.get('split_sha256','n/d')}`; train={specialist_summary.get('train_rows','n/d')}, validation={specialist_summary.get('validation_rows','n/d')}; evaluación solo validation, test/holdout no leídos. Base global: accuracy {pct(baseline_sm.get('accuracy'))}, Macro F1 {pct(baseline_sm.get('macro_f1'))}. Mejor variante local: C={specialist_summary.get('selected_validation_only',{}).get('C')}, class_weight={specialist_summary.get('selected_validation_only',{}).get('class_weight')}, mezcla={specialist.get('alpha')}; accuracy {pct(sm.get('accuracy'))}, Macro F1 {pct(sm.get('macro_f1'))}, cobertura {pct(sg.get('coverage'))}, precisión aceptada {pct(sg.get('accepted_precision'))}, desconocidos FAR {pct(sg.get('unknown_false_accept_rate'))}. El cambio de Macro F1 frente a su SVC global fue {pct(sm.get('macro_f1',0)-baseline_sm.get('macro_f1',0))}; es inferior al v11 congelado y no se integra. Artefacto de investigación SHA `{specialist_summary.get('artifact_sha256','n/d')}`.",
            f"Auditoría del cache SigLIP: {stale} claves conservaban etiqueta histórica distinta a la del manifiesto limpio y {duplicate_keys} claves duplicadas por SHA; los vectores duplicados coincidieron, se ignoró la etiqueta cacheada y se usó la etiqueta actual del corte. No se modificaron decisiones humanas.",
            "", "| Clase | Precisión | Recall | F1 | n |", "|---|---:|---:|---:|---:|"]
        for label in sm.get("confusion_matrix", {}).get("labels", []):
            row = sm.get("per_class", {}).get(label, {})
            lines.append(f"| {label} | {pct(row.get('precision'))} | {pct(row.get('recall'))} | {pct(row.get('f1-score'))} | {row.get('support','n/d')} |")
        specialist_labels = sm.get("confusion_matrix", {}).get("labels", [])
        lines += ["", "Matriz de confusión del especialista, filas=real y columnas=predicción, orden: " + ", ".join(specialist_labels) + ".", "", "```json", json.dumps(sm.get("confusion_matrix", {}).get("counts", []), ensure_ascii=False), "```", ""]
    if curated_embedding:
        em = (curated_embedding.get("selected") or {}).get("metrics", {})
        lines.append(f"Clasificadores sobre embeddings SigLIP/CLIP del mismo corte v11 OpenCode v2: {curated_embedding.get('models_compared','n/d')} candidatos; ganador validación `{(curated_embedding.get('selected') or {}).get('name','n/d')}`, accuracy {pct(em.get('accuracy'))}, Macro F1 {pct(em.get('macro_f1'))}, coverage {pct(em.get('coverage'))}, precisión aceptada {pct(em.get('accepted_precision'))}, FAR {pct(em.get('unknown_false_accept_rate'))}; test no leído, artefacto SHA `{curated_embedding.get('artifact_sha256','n/d')}`.")
    if partial_metrics and partial_identity:
        identity = partial_identity.get("identity", {})
        history = partial_metrics.get("history", [])
        if history:
            best_epoch = max(history, key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
            val = best_epoch["val"]
            sha_row = next((row for row in sha_records.get("epochs", []) if row.get("epoch") == best_epoch["epoch"]), {})
            cm_v11 = val.get("confusion_matrix", {}).get("counts", [])
            labels_v11 = val.get("confusion_matrix", {}).get("labels", [])
            per_v11 = val.get("per_class", {})
            lines += [f"Arquitectura SigLIP base `{identity.get('revision','n/d')}` con los primeros {identity.get('trainable_layers_frozen','n/d')} bloques congelados y la última capa visual, pooling, layer norm y cabeza entrenables. Configuración: BF16 CUDA, batch={identity.get('batch_size')}, acumulación={identity.get('gradient_accumulation')}, `num_workers={identity.get('num_workers')}`, lr backbone={identity.get('lr_backbone')}, lr cabeza={identity.get('lr_head')}, máximo 6 epochs, aumento moderado solo en train.",
                f"Split común limpio `{identity.get('split_sha256','n/d')}`; train={identity.get('train_rows','n/d')}, val={identity.get('val_rows','n/d')}, test nunca leído durante entrenamiento. Mejor epoch por validación: {best_epoch['epoch']}; accuracy {pct(val.get('accuracy'))}; macro F1 {pct(val.get('macro_f1'))}; cobertura {pct(val.get('coverage'))}; precisión aceptada {pct(val.get('accepted_precision'))}; FAR desconocidos {pct(val.get('unknown_false_accept_rate'))}. Comparación v10 en el mismo validation: accuracy {pct(partial_metrics.get('baseline_v10_clean_validation',{}).get('accuracy'))}, macro F1 {pct(partial_metrics.get('baseline_v10_clean_validation',{}).get('macro_f1'))}, cobertura {pct(partial_metrics.get('baseline_v10_clean_validation',{}).get('coverage'))}, precisión aceptada {pct(partial_metrics.get('baseline_v10_clean_validation',{}).get('accepted_precision'))}.",
                f"Checkpoint de epoch {best_epoch['epoch']} SHA-256 `{sha_row.get('resume_checkpoint_sha256','n/d')}`; candidato validado SHA-256 `{sha_row.get('best_candidate_sha256','n/d')}`. Archivo de hashes por epoch: `{partial_dir / 'validation-artifact-sha.json'}`. El artefacto de inferencia servido sigue siendo v10.",
                "### Métricas por clase y matriz v11", "", "| Clase | Precisión | Recall | F1 | n |", "|---|---:|---:|---:|---:|"]
            for label in labels_v11:
                row = per_v11.get(label, {})
                lines.append(f"| {label} | {pct(row.get('precision'))} | {pct(row.get('recall'))} | {pct(row.get('f1-score'))} | {row.get('support','n/d')} |")
            lines += ["", "Matriz de confusión v11, filas=clase real y columnas=predicción; orden: " + ", ".join(labels_v11) + ".", "", "```json", json.dumps(cm_v11, ensure_ascii=False), "```", ""]
        else:
            lines.append("El fine-tuning fue iniciado pero no completó una época con métricas; no se inventan resultados.")
    else:
        lines.append("El corte limpio se construyó; no hay métricas de entrenamiento v11 disponibles.")
    lr_dir = state / "siglip-partial-v11-lr3e6-20261207"
    lr_metrics = read(lr_dir / "metrics.json")
    lr_identity = read(lr_dir / "identity.json")
    lr_hashes = read(lr_dir / "validation-artifact-sha.json")
    if lr_metrics.get("history"):
        lr_best = max(lr_metrics["history"], key=lambda row: (row["val"]["accuracy"], row["val"]["macro_f1"]))
        lr_sha = next((row for row in lr_hashes.get("epochs", []) if row.get("epoch") == lr_best["epoch"]), {})
        lr_cfg = lr_identity.get("identity", {})
        lines += ["### Fine-tuning parcial controlado con learning rate menor", "",
            f"SigLIP parcial con los mismos train/validation y seed que la primera corrida, pero lr backbone={lr_cfg.get('lr_backbone')}; batch={lr_cfg.get('batch_size')}, acumulación={lr_cfg.get('gradient_accumulation')}, BF16, máximo 6 epochs. Split SHA `{lr_cfg.get('split_sha256','n/d')}`; test no leído.",
            f"Mejor epoch por accuracy: {lr_best['epoch']}; accuracy {pct(lr_best['val'].get('accuracy'))}; macro F1 {pct(lr_best['val'].get('macro_f1'))}; cobertura {pct(lr_best['val'].get('coverage'))}; precisión aceptada {pct(lr_best['val'].get('accepted_precision'))}; FAR desconocidos {pct(lr_best['val'].get('unknown_false_accept_rate'))}. Checkpoint SHA `{lr_sha.get('resume_checkpoint_sha256','n/d')}`; candidato SHA `{lr_sha.get('best_candidate_sha256','n/d')}`.", ""]
    embedding_dir = state / "siglip-classifiers-v11-independent-clean-v1"
    embedding_summary = read(embedding_dir / "summary.json")
    if embedding_summary:
        selected_embedding = embedding_summary.get("selected", {})
        em = selected_embedding.get("metrics", {})
        lines += ["### Clasificadores sobre embeddings existentes", "",
            f"Barrido sobre {embedding_summary.get('train_rows','n/d')} train y {embedding_summary.get('val_rows','n/d')} validation del mismo split, con embeddings SigLIP/CLIP auditados; trainó logistic regression, Linear/RBF SVC, MLP, prototipos y fusión. Test no leído. Mejor por Macro F1: `{selected_embedding.get('name','n/d')}`; accuracy {pct(em.get('accuracy'))}; macro F1 {pct(em.get('macro_f1'))}; coverage {pct(em.get('coverage'))}; precisión aceptada {pct(em.get('accepted_precision'))}; FAR desconocidos {pct(em.get('unknown_false_accept_rate'))}. SHA del artefacto `{embedding_summary.get('artifact_sha256','n/d')}`.", ""]
    if frozen:
        lines += ["## Selección y evaluación independiente congelada", "",
            f"Ganador seleccionado solo por validation: `{frozen.get('winner')}`; archivo `{frozen.get('artifact')}`; SHA archivo `{frozen.get('artifact_sha256')}`; SHA del bundle modelo+base+preprocesamiento `{frozen.get('bundle_sha256')}`. Selección registrada antes de acceder al holdout: `{frozen.get('test_read')}`."]
        lines += ["", "### Comparación de candidatos en la misma validation", "", "| Candidato | Accuracy | Macro F1 | Cobertura | Precisión aceptada | FAR desconocidos |", "|---|---:|---:|---:|---:|---:|"]
        for candidate in frozen.get("candidates_validation_only", []):
            cm = candidate.get("validation", {})
            lines.append(f"| {candidate.get('winner')} | {pct(cm.get('accuracy'))} | {pct(cm.get('macro_f1'))} | {pct(cm.get('coverage'))} | {pct(cm.get('accepted_precision'))} | {pct(cm.get('unknown_false_accept_rate'))} |")
        vm = frozen.get("validation", {})
        vlabels = vm.get("confusion_matrix", {}).get("labels", [])
        lines += ["", f"Ganador, validation por clase (n={vm.get('samples','n/d')}):", "", "| Clase | Precision | Recall | F1 | n |", "|---|---:|---:|---:|---:|"]
        for label in vlabels:
            row = vm.get("per_class", {}).get(label, {})
            lines.append(f"| {label} | {pct(row.get('precision'))} | {pct(row.get('recall'))} | {pct(row.get('f1-score'))} | {row.get('support','n/d')} |")
        lines += ["", "Matriz de confusión del ganador en validation, filas=real y columnas=predicción, orden: " + ", ".join(vlabels) + ".", "", "```json", json.dumps(vm.get("confusion_matrix", {}).get("counts", []), ensure_ascii=False), "```", ""]
        if final_test:
            lines.append("La muestra independiente consta de 220 filas (20 por categoría) y ya había sido evaluada anteriormente por OpenCode con v10. El usuario había reportado para esa evaluación v10: accuracy 75%, Macro F1 76,3% y precisión de Nissan Sunny 40,7%. Esta corrida vuelve a medir el artefacto congelado; no equivale a una muestra recién recogida. El resultado no se usó para selección ni ajuste.")
            lines.append(f"Prueba independiente congelada n={final_test.get('samples')}: accuracy {pct(final_test.get('accuracy'))}; macro precision {pct(final_test.get('macro_precision'))}; macro recall {pct(final_test.get('macro_recall'))}; macro F1 {pct(final_test.get('macro_f1'))}; weighted P/R/F1 {pct(final_test.get('weighted_precision'))}/{pct(final_test.get('weighted_recall'))}/{pct(final_test.get('weighted_f1'))}; cobertura {pct(final_test.get('coverage'))}; precisión aceptada {pct(final_test.get('accepted_precision'))}; FAR desconocidos {pct(final_test.get('unknown_false_accept_rate'))}. SHA antes/después `{final_test.get('artifact_sha256_before')}` / `{final_test.get('artifact_sha256_after')}`; bundle SHA `{final_test.get('bundle_sha256')}`. Los umbrales no se ajustaron en test.")
            tlabels = final_test.get("confusion_matrix", {}).get("labels", [])
            lines += ["", "### Prueba independiente por clase", "", "| Clase | Precision | Recall | F1 | n |", "|---|---:|---:|---:|---:|"]
            for label in tlabels:
                row = final_test.get("per_class", {}).get(label, {})
                lines.append(f"| {label} | {pct(row.get('precision'))} | {pct(row.get('recall'))} | {pct(row.get('f1-score'))} | {row.get('support','n/d')} |")
            lines += ["", "Matriz de confusión independiente, filas=real y columnas=predicción, orden: " + ", ".join(tlabels) + ".", "", "```json", json.dumps(final_test.get("confusion_matrix", {}).get("counts", []), ensure_ascii=False), "```", ""]
            lines.append(f"Detalle por clase, matriz, origen humano/IA y predicción individual: `{state / 'siglip-seleccion-validacion-congelado-20261207' / 'independent-holdout-metrics.json'}`.")
        else:
            lines.append("El artefacto quedó congelado por validation, pero no se completó una prueba independiente; no se presentan métricas de test.")
    else:
        lines.append("Al cierre no existe artefacto congelado de este ciclo; se conserva v10 activo y no se leen las 220 fotos para seleccionar.")
    if holdout_v2_audit:
        lines += ["", "### Muestra OpenCode v2 (200 filas, Corolla ausente)", "",
            f"La entrega declara 200 imágenes y no incluye Toyota Corolla, por lo que nunca podría representar por sí sola las diez clases. La auditoría de independencia comparó SHA contra el split v11 congelado `{holdout_v2_audit.get('v11_split_sha256','n/d')}`: encontró {holdout_v2_audit.get('sha_overlap_count','n/d')} SHA repetidos, distribuidos por partición `{json.dumps(holdout_v2_audit.get('overlap_by_partition',{}), ensure_ascii=False)}` y clase esperada `{json.dumps(holdout_v2_audit.get('overlap_by_expected_class',{}), ensure_ascii=False)}`. Las {holdout_v2_audit.get('overlap_label_disagreement_count','n/d')} etiquetas coinciden con el corte, pero la muestra no es independiente. No se ejecutó inferencia, evaluación, calibración ni selección con ella. Auditoría Codex fuera del staging: `{root / 'intercambio/correcciones-v11/audit-muestra-v2-codex.json'}`."]
    if api_readonly:
        api_rows = {row.get("path"): row for row in api_readonly.get("results", [])}
        vehicles = api_rows.get("/api/vehiculos", {})
        catalog = api_rows.get("/api/cotizador", {})
        history = api_rows.get("/api/cotizador/presupuestos", {})
        lines += ["", "## Diagnóstico API en base aislada", "",
            f"Lectura protegida con rol local de prueba y DB 3307 confirmada: `/api/vehiculos` HTTP {vehicles.get('status','n/d')} (la lista falla); `/api/cotizador` HTTP {catalog.get('status','n/d')}, {catalog.get('models','n/d')} modelos, 18 fichas y precios comerciales leídos; historial `/api/cotizador/presupuestos` HTTP {history.get('status','n/d')} con {history.get('history_count', len(history.get('responseKeys', [])))} registros visibles. La prueba no guardó cotizaciones. Este diagnóstico no acredita inicio de sesión con contraseña; el JWT local de prueba solo ejercita rutas protegidas. No se modificó MariaDB 3306."]
    if v11_smoke:
        matched = sum(row.get("expected_class") == row.get("top_candidate") and row.get("accepted") for row in v11_smoke.get("rows", []) if row.get("expected_class") != "__desconocido__")
        unknown_abstained = v11_smoke.get("unknown_manual_fallback_checked")
        lines += ["", "### Servicio experimental v11 y contrato de inferencia", "",
            f"Se inició v11 congelado en CPU, puerto 3189, dejando v10 activo en 3188. SHA del artefacto `{v11_smoke.get('artifact_sha256','n/d')}`. Smoke funcional sobre una imagen de validation por cada categoría (n={v11_smoke.get('samples','n/d')}), comprobando integridad SHA y formato de respuesta; no es una métrica de modelo ni se usó para selección. Recomendación aceptada y correcta en {matched}/10 entradas conocidas; Mazda Familia y Nissan Sunny quedaron en abstención/manual en este pequeño smoke; desconocido también abstuvo={unknown_abstained}. Contrato conserva confirmación humana y `technical_compatibility_assessed=false`. Resultado: `{state / 'v11-experimental-contract-smoke.json'}`.",
            "El piloto v11 en 3189 se detuvo al caer la RAM libre a 1,52 GiB; v10 continuó listo en 3188. El script inicia v10 estable por defecto. `scripts/iniciar-defensa.ps1 -V11` selecciona el candidato experimental en 3189 solo con al menos 2 GiB libres y configura su URL para una API que arranque durante ese proceso. La API que ya estaba escuchando no fue reiniciada y siguió usando v10; login con contraseña y flujo web contra v11 no quedan acreditados por el smoke local."]
    lines.append("")
    report = repo / "docs/cotizador-dataset/INFORME-CODEX-2026-12-07-2200.md"
    if report.exists():
        raise FileExistsError(f"No se sobrescribe un informe previo: {report}")
    if args.preflight:
        print(json.dumps({"status": "preflight_ok", "report_path": str(report),
                          "source_metrics_present": bool(best), "chrome_roles": len(chrome.get("result", [])),
                          "budget_e2e": budget.get("result"), "test_read": v10.get("test_read")},
                         ensure_ascii=False), flush=True)
        return
    report.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"status": "written", "path": str(report)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
