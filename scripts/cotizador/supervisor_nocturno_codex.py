"""Reanuda la revisión nocturna por SHA mediante sesiones acotadas de Codex CLI."""
import argparse
import csv
import hashlib
import json
import msvcrt
import os
import re
import subprocess
import sys
import queue
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / 'docs/cotizador-dataset'
MANIFEST = DOC / 'lote-visual-1500-codex.json'
LEDGER = DOC / 'decisiones-individuales-codex.csv'
PROGRESS = DOC / 'progreso.json'
STOP_ERRORS = re.compile(
    r'usage limit|quota|out of credits|insufficient_quota|not logged in|'
    r'unauthorized|authentication failed|\b401\b|\b429\b', re.I)
AUTH_ERRORS = re.compile(r'not logged in|unauthorized|authentication failed|\b401\b', re.I)
CONTEXT_ERRORS = re.compile(r'context window|context length|maximum context|context_length_exceeded|too many tokens',re.I)
MISSION_MODELS = ['Toyota Corolla','Hyundai Accent','Toyota RAV4','Suzuki Swift','Suzuki Alto',
                  'Toyota Hiace','Mazda Familia','Nissan Sunny','Toyota Vitz','Suzuki Carry']


def next_row(manifest=MANIFEST, ledger=LEDGER):
    with ledger.open(encoding='utf-8-sig', newline='') as stream:
        reviewed = {row['sha256'] for row in csv.DictReader(stream)
                    if row.get('estado') not in ('', None, 'pendiente')
                    or row.get('lote', '').startswith('nocturno-1500-')}
    # A manual decision is terminal for this visual queue. Never send a
    # user-approved, rejected, or doubtful SHA back to Codex for another label.
    dataset=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    manual_sha=set()
    decisions=dataset/'decisiones.sqlite'
    if decisions.is_file():
        with sqlite3.connect(decisions.as_uri()+'?mode=ro',uri=True,timeout=15) as db:
            tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ('identidad_revision','identidad_calibracion','identidad_revision_historial'):
                if table in tables:
                    manual_sha.update(sha for (sha,) in db.execute(f'SELECT DISTINCT sha FROM {table}'))
    assigned=set(MISSION_MODELS)
    return next((row['n'] for row in json.loads(manifest.read_text(encoding='utf-8'))
                 if row.get('modelo') in assigned and row['sha256'] not in reviewed
                 and row['sha256'] not in manual_sha), None)


def human_reviewed_sha(dataset):
    path=dataset/'decisiones.sqlite'
    result=set()
    if not path.is_file():
        return result
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=15) as db:
        tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ('identidad_revision','identidad_calibracion','identidad_revision_historial'):
            if table in tables:
                result.update(sha for (sha,) in db.execute(f'SELECT DISTINCT sha FROM {table}'))
    return result


def published_individual():
    return sum(row.get('verificadas_ia_individual', 0)+row.get('verificadas_identidad_ia_documentada',0)
               for row in json.loads(PROGRESS.read_text(encoding='utf-8-sig')))


def identity_count():
    path=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset/identidad-resumen.json'
    return json.loads(path.read_bytes())['identidad_y_procedencia_sha'] if path.is_file() else 0


def night_report(state):
    from decisiones_ia import records,identity_votes,visual_identity_reviews
    from collections import Counter
    data=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    progress=json.loads(PROGRESS.read_bytes())
    summary={key:sum(row.get(key,0) for row in progress) for key in
        ('descargadas','verificadas','certificadas_completas','pendientes','descartadas',
         'verificadas_identidad_humana_documentada','verificadas_identidad_ia_documentada')}
    summary['identidades_sha']=identity_count()
    summary['votos_humanos']=dict(Counter(identity_votes(data).values()))
    summary['revisiones_ia']=len(visual_identity_reviews(data))
    docs=data/'documentacion-resumen.json'
    summary['documentados']=json.loads(docs.read_bytes()).get('documentados',0) if docs.is_file() else 0
    metadata=ROOT/'frontend/public/cotizador-modelo/metadata.json'
    summary['modelo_activo']=json.loads(metadata.read_bytes()).get('labels',[]) if metadata.is_file() else []
    baseline_path=state/'mision-inicio.json'
    if not baseline_path.is_file():
        baseline_path.write_text(json.dumps(dict(fecha=time.time(),estado=summary),indent=2),encoding='utf8')
    baseline=json.loads(baseline_path.read_bytes())
    counts=Counter(row['modelo'] for row in records(data/'experimentos-semisupervisados/provisionales.csv'))
    metrics=[]
    for path in (data/'experimentos-semisupervisados').rglob('*metrics.json'):
        if any((parent/'invalidacion-metodologica.json').is_file() for parent in path.parents):
            continue
        if path.stat().st_mtime>=baseline['fecha']:
            try:
                value=json.loads(path.read_bytes())
            except (ValueError,OSError):
                continue
            metrics.append(dict(archivo=str(path),arquitectura=value.get('architecture'),
                particion=value.get('particion'),exactitud=value.get('accuracy'),
                cobertura=value.get('coverage'),precision=value.get('accepted_accuracy'),
                errores_desconocidos=value.get('unknown_false_accept_rate'),
                por_clase=value.get('classification')))
    report=dict(actualizado=time.time(),inicio=baseline,actual=summary,
        incrementos={key:summary[key]-baseline['estado'].get(key,0) for key in summary if isinstance(summary[key],int)},
        aptas_experimentales_por_modelo=dict(counts),entrenamientos=metrics,
        modelos_incorporados=[label for label in summary['modelo_activo']
                             if label not in baseline['estado'].get('modelo_activo',[])])
    staged=state/'informe-nocturno.tmp'
    staged.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    staged.replace(state/'informe-nocturno.json')


def publish():
    data = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
    console=Path(sys.executable)
    if console.name.lower()=='pythonw.exe':console=console.with_name('python.exe')
    cmd = [str(console), '-B', str(Path(__file__).with_name('progreso.py')),
           str(DOC), str(data / 'consolidado.csv')]
    for flag, path in (('--particiones', data/'particiones.json'),
                       ('--fichas', data/'fichas.json'),
                       ('--panel', data/'decisiones.sqlite'),
                       ('--experimentos', data/'experimentos'),
                       ('--decisiones', DOC/'decisiones-visuales.csv')):
        if path.exists():
            cmd.extend((flag, str(path)))
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, encoding='utf-8',
                          errors='replace', timeout=120,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def recovery_prompt(attempted=None, prefer_visual=False):
    data = Path(os.environ['LOCALAPPDATA']) / 'SIGE-GNV-Dataset'
    documented=data/'inspeccion-documentada-codex.json'
    if attempted is not None and documented.is_file():
        from decisiones_ia import identity_votes, visual_identity_reviews, records
        from reservas_revision import claim
        items=json.loads(documented.read_bytes())
        kilo=data/'inspeccion-documentada-kilo.json'
        if kilo.is_file():
            items+=json.loads(kilo.read_bytes())
        reviews=visual_identity_reviews(data)
        # El eco generico de Nemotron no es una inspeccion individual verificable.
        # Una revision independiente agrega evidencia y se guarda sin sustituirlo.
        generic={s for s,r in reviews.items() if r.get('propietario')=='ia_visual'
                 and r.get('decision')=='correcto' and r.get('evidencia','').startswith('Inspeccion visual Nemotron:')}
        done={sha for _,sha in identity_votes(data)} | human_reviewed_sha(data) | {s for s,r in reviews.items()
            if s not in generic and (r.get('decision') in ('correcto','incorrecto') or r.get('propietario','').startswith('codex:') or r.get('conflicto_ia'))}
        inventory={r['sha256']:r for r in records(data/'consolidado.csv')}
        mission_file=data/'mision-nocturna-activa.json'
        if not mission_file.is_file():mission_file=data/'mision-codex-20261202/config.json'
        mission=json.loads(mission_file.read_bytes()) if mission_file.is_file() else {}
        priority=MISSION_MODELS
        if mission:
            import sqlite3
            with sqlite3.connect((data/'documentacion.sqlite').as_uri()+'?mode=ro',uri=True) as db:
                documented_sha={s for s,e in db.execute('SELECT sha,evidence FROM expedientes') if json.loads(e).get('documentos_confirmados')}
            items += [r for s,r in inventory.items() if r['modelo'] in priority and s in documented_sha]
        progress={row['modelo']:row.get('verificadas',0) for row in json.loads(PROGRESS.read_bytes())}
        measured=Path(mission.get('estado',data/'mision-codex-20261202'))/'corte-actual.json'
        if measured.is_file():
            progress.update({m:r.get('elegibles_entrenamiento',0) for m,r in json.loads(measured.read_bytes()).get('por_modelo',{}).items()})
        if mission:
            items=[r for r in items if r['modelo'] in priority and progress.get(r['modelo'],0)<500]
            checkpoint=data/'mision-codex-20261202/checkpoint.json'
            if checkpoint.is_file():
                completed=json.loads(checkpoint.read_bytes()).get('sha_visuales_procesados',[])
                done.update(completed)
        def order(row):
            title=inventory.get(row['sha256'],{}).get('titulo','')
            old=bool(re.search(r'\b(?:19[89]\d|200\d|2010)\b',title))
            detail=bool(re.search(r'\b(?:interior|dashboard|cockpit|steering|engine|emblem|pedals?|seats?|logo)\b',title.replace('_',' '),re.I))
            return (priority.index(row['modelo']) if row['modelo'] in priority else len(priority),detail,progress.get(row['modelo'],0),not row.get('consenso_estricto'),
                    not old,not row.get('detector_unico'),row['modelo'],row['sha256'])
        items=sorted({row['sha256']:row for row in items if row['sha256'] not in done}.values(),key=order)
        selected=[]
        keys=[]
        pool=[]
        for row in items:
            key=hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
            if key not in attempted:
                pool.append((row,key))
        reserved=set(claim(data,f'codex:supervisor:{os.getpid()}',[r for r,_ in pool],12,ttl=1500))
        for row,key in pool:
            if row['sha256'] in reserved:
                selected.append([row['sha256'],row['modelo'],row['fuente'],'documentada',row['archivo']])
                keys.append(key)
        if selected:
            return ('Inspecciona los originales indicados. Parte tiene solo un eco generico previo de Nemotron: '
                    'esta es la revision independiente requerida por la auditoria, no repitas SHA con inspeccion independiente existente. '
                    'Exterior de vehiculo real: excluye miniaturas, repuestos e interiores sin identidad visible. '
                    'No deduzcas fabricacion de la fecha de la toma. Si hay chasis o generacion inequivocos, explicalos; '
                    'si no se confirma fabricacion escribe fabricacion pendiente sin inventar fechas. '
                    'Usa una frase concreta de 60 a 180 caracteres por evidencia; agrupa aperturas de imagen cuando sea posible. '
                    'Los SHA están reservados para este turno en la cola compartida. '
                    'No inventes grupos: identidad con procedencia permite train experimental exclusivamente. '
                    'Para certificación completa usa el lector compartido y sus controles. '
                    'Conserva votos y reservas. Guarda el checkpoint. Candidatas por SHA: '+
                    json.dumps(selected,ensure_ascii=False),keys)
        return None
    with LEDGER.open(encoding='utf-8-sig', newline='') as stream:
        decisions = {r['sha256']: r for r in csv.DictReader(stream)}
    from decisiones_ia import REFERENCES, evaluation_holds, records
    reserved = evaluation_holds() | {r['sha256'] for r in records(REFERENCES)}
    if (data / 'reservadas.txt').is_file():
        reserved.update((data / 'reservadas.txt').read_text(encoding='utf-8-sig').split())
    technical = data / 'cola-evidencia-tecnica.json'
    priority = data / 'cola-evidencia-alta-confianza.json'
    if not technical.is_file():
        return None
    ranked = ({r['sha256'] for r in json.loads(priority.read_text(encoding='utf-8-sig'))['cola']}
              if priority.is_file() else set())
    evidence = json.loads(technical.read_text(encoding='utf-8-sig'))['evidence']
    shortlist = []
    for r in evidence:
        sha = r['sha256']
        vote = decisions.get(sha, {})
        if (sha not in reserved and vote.get('estado', 'pendiente') == 'pendiente'
                and r.get('evidence_complete') is True and not r.get('phash_dup_count')
                and r.get('file_exists') is True and r.get('sha_match') is True
                and r.get('license_valid') is True and r.get('source_reliable') is True):
            candidate=(sha, vote.get('evidencia_grupo', ''), r['modelo'],
                       r.get('fuente', ''), r.get('licencia', ''), r.get('autor', ''))
            # La firma individual evita repetir un SHA si solo cambia el resto del lote.
            evidence_fields=('fuente','licencia','autor','grupo_confirmado','evidencia_grupo',
                             'cotejo_fuente','licencia_url','phash_dup_count')
            key=hashlib.sha256(json.dumps([sha,[r.get(k) for k in evidence_fields]],
                                          ensure_ascii=False).encode()).hexdigest()
            if attempted is None or key not in attempted:
                shortlist.append((candidate,key,bool(vote)))
    shortlist.sort(key=lambda item: (item[0][0] not in ranked, item[0][2], item[0][0]))
    if not shortlist:
        return None
    documentary=[item for item in shortlist if item[0][1]]
    fresh=[item for item in shortlist if not item[2]]
    queue=((fresh or documentary) if prefer_visual else (documentary or fresh)) if attempted is not None else shortlist
    if not queue:
        return None
    batch=queue[:12]
    task=('Resuelve primero el bloqueo documental o de agrupación ya identificado. '
          if queue is documentary
          else 'Inspecciona primero los originales de los SHA aún sin revisión registrada. ')
    prompt=(
        task + 'Lee el último checkpoint de CODEX_RELEVO.md, CODEX_CONTEXTO.md y GEMINI.md. '
        'Coteja el siguiente conjunto de candidatas de la cola técnica de Kilo, '
        'priorizado con su cola de alta confianza, con expediente técnico completo, sin '
        'coincidencias perceptuales reportadas y fuera de reservas conocidas. Los grupos de autor '
        'son solo pistas. Prioriza cotejar parejas por evidencia física, abre originales y registra '
        'únicamente decisiones justificadas en decisiones-individuales-codex.csv. No hagas cribado '
        'del resto. El supervisor publicará después. Candidatas por SHA: '
        + json.dumps([(sha, model, source, license_id, author)
                      for (sha, _, model, source, license_id, author), _, _ in batch],
                     ensure_ascii=False)
    )
    if attempted is None:
        return prompt
    return prompt, [key for _,key,_ in batch]


def run(cli, state, hours, max_turns, probe, recovery_only=False, watch_evidence=False, until=None):
    state.mkdir(parents=True, exist_ok=True)
    seconds = hours * 3600
    if until:
        seconds = min(seconds, (until - datetime.now(timezone.utc)).total_seconds())
    deadline = time.monotonic() + seconds
    with (state / 'supervisor.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
        with (state / 'supervisor.log').open('a', encoding='utf-8', buffering=1) as log:
            def note(message):
                print(f'{datetime.now().isoformat(timespec="seconds")} {message}', file=log)

            failures = 0
            recovery_used = False
            attempts_file = state / 'evidencias-intentadas.txt'
            attempted = set(attempts_file.read_text(encoding='utf-8').split()) if attempts_file.is_file() else set()
            turn = 0
            quota_retries = 0
            quota_unknown = 0
            context_failures = 0
            if not probe:
                note('Supervisor listo; se consulta cuota antes de cargar colas o informes.')
            while time.monotonic() < deadline:
                if deadline-time.monotonic()<60:
                    note('Cierre programado próximo: no se inicia otro turno ni reserva.')
                    break
                if not probe:
                    try:
                        from cuota_codex import read_limits,next_available,exhausted,retry_delay
                        limits=read_limits(cli)
                        reset=next_available(limits)
                        (state/'cuota-real.json').write_text(json.dumps(limits,indent=2),encoding='utf8')
                        if exhausted(limits):
                            quota_unknown+=1
                            resume_epoch=reset+60 if reset and reset>time.time() else time.time()+5*3600
                            try:
                                subprocess.run(['powershell.exe','-NoProfile','-File',str(ROOT/'scripts/cotizador/reprogramar_cuota_nocturna.ps1'),
                                    '-Epoch',str(int(resume_epoch*1000))],capture_output=True,timeout=30,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
                            except (OSError,subprocess.TimeoutExpired):note('Reprogramacion Windows aplazada; supervisor local conserva temporizador.')
                            delay=min(max(1,resume_epoch-time.time()),deadline-time.monotonic())
                            note(f'Cuota agotada; próxima comprobación en {int(delay)} segundos; reset UTC epoch {reset}.')
                            time.sleep(max(0,delay))
                            continue
                        quota_unknown=0
                    except (OSError,ValueError,RuntimeError,TimeoutError,queue.Empty) as exc:
                        note('No se pudo consultar cuota: '+str(exc)[:300])
                        if AUTH_ERRORS.search(str(exc)):
                            break
                        quota_unknown+=1
                        from cuota_codex import retry_delay
                        delay=min(retry_delay(quota_unknown),deadline-time.monotonic())
                        note(f'Consulta de cuota no disponible: espera progresiva {int(delay)} s sin invocar modelo.')
                        time.sleep(max(0,delay))
                        continue
                row = next_row()
                if row is None and not watch_evidence:
                    break
                recover = recovery_only or failures >= 2
                if not recover and turn >= max_turns:
                    break
                end = min(1500, ((row - 1) // 50 + 1) * 50) if row else None
                before_count = published_individual()
                before_identity = identity_count()
                prompt = (
                    f'Lee solo el último checkpoint de CODEX_RELEVO.md. Reanuda SIGE-GNV en filas {row}–{end} del '
                    'lote-visual-1500-codex.json. Prioriza las evidencias pendientes de Kilo en '
                    '%LOCALAPPDATA%/SIGE-GNV-Dataset/cola-evidencia-tecnica.json y comparte grupos por evidencia física. '
                    'Usa las hojas nocturno-1500-NN.jpg en TEMP/sige-inspeccion o regénéralas si faltan. '
                    'Primero cruza evidencia con expedientes pendientes por SHA y coteja series con posibilidad '
                    'de incorporación inmediata, aunque pertenezcan a filas anteriores. Lee archivos grandes con Python '
                    'y devuelve solo resúmenes o filas seleccionadas. El supervisor ejecutará el publicador al cerrar '
                    'el turno. Evita consumir el turno haciendo solo cribado. '
                    'Inspecciona cada candidata antes de registrar su SHA con lote nocturno-1500-. '
                    'Incorpora solo expedientes completos con el lector de decisiones IA. Guarda decisiones y '
                    'progreso.json y añade checkpoint al relevo. No escribas votos humanos, no actives reglas '
                    'masivas, no modifiques tareas de Kilo u OpenCode ni lances otros agentes. Respeta el sandbox.'
                )
                cmd = [str(cli), '-a', 'never', '-C', str(ROOT), 'exec',
                       '--sandbox', 'read-only' if probe else 'workspace-write', '--json']
                if not probe:
                    cmd.extend(['--add-dir',str(Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset')])
                if watch_evidence and not probe:
                    if turn >= max_turns:
                        break
                    try:
                        batch = recovery_prompt(attempted, prefer_visual=turn % 2 == 1)
                    except (OSError, ValueError, KeyError,sqlite3.OperationalError) as exc:
                        note(f'Cola de Kilo temporalmente indisponible: {exc}')
                        batch = None
                    if not batch:
                        note('Sin expedientes elegibles pendientes ni evidencia nueva; próxima consulta en 15 min.')
                        time.sleep(max(0, min(900, deadline - time.monotonic())))
                        continue
                    prompt,keys=batch
                    signature=hashlib.sha256(prompt.encode()).hexdigest()
                    selected=json.loads(prompt.split('Candidatas por SHA: ',1)[1])
                    # Write-ahead attempt ledger: the supervisor may be stopped
                    # by the external memory guard before Codex returns. Persist
                    # the per-SHA evidence fingerprints before launching the
                    # CLI so the next scheduled turn does not resend identical
                    # photos. A genuinely changed evidence fingerprint remains
                    # eligible for a later, evidence-backed review.
                    attempt_tokens=[signature,*keys]
                    attempted.update(attempt_tokens)
                    with attempts_file.open('a',encoding='utf-8') as attempt_stream:
                        for attempt_token in attempt_tokens:
                            print(attempt_token,file=attempt_stream)
                    note(f'Intento registrado antes del turno: {len(keys)} SHA con huella documental; los reintentos requieren evidencia cambiada.')
                    note('SHA enviados: ' + json.dumps([row[0] for row in selected]))
                    contract=state/f'revision-{time.time_ns()}.json'
                    contact=contract.with_suffix('.jpg')
                    from PIL import Image,ImageOps,ImageDraw
                    sheet=Image.new('RGB',(1250,235*((len(selected)+4)//5)),'white')
                    views=[]
                    for i,item in enumerate(selected):
                        try:
                            with Image.open(item[4]) as im:
                                photo=ImageOps.exif_transpose(im).convert('RGB')
                                thumbnail=ImageOps.contain(photo,(245,200))
                                preview=contact.with_name(contact.stem+f'-vista-{i+1:02d}.jpg')
                                ImageOps.contain(photo,(1280,1280)).save(preview,quality=92)
                                views.append(dict(sha256=item[0],vista=str(preview),original=item[4]))
                            x,y=i%5*250,i//5*235
                            sheet.paste(thumbnail,(x,y))
                            ImageDraw.Draw(sheet).text((x,y+203),f'{i+1} {item[1]}',fill='black')
                        except (OSError,ValueError):
                            pass
                    sheet.save(contact)
                    prompt+=(' Abre la hoja de contacto '+str(contact)+' y amplía los originales cuando haya dudas. '
                        'Para ampliar usa primero estas vistas completas reducidas a1280px, que no alteran '
                        'el archivo original ni cuentan como fotografías nuevas: '+json.dumps(views,ensure_ascii=False)+'. '
                        'Abre el original completo solo si esa vista no permite decidir. No abras todos los '
                        'originales de alta resolución indiscriminadamente. '
                        'Guarda únicamente en '+str(contract)+' un array JSON con una fila por SHA y campos '
                        'sha256, modelo, decision (correcto, incorrecto o dudoso), evidencia visual individual. '
                        'El nombre literal del campo de observación es evidencia. '
                        'El supervisor comprobará integridad, prioridad humana, reservas y publicará. '
                        'No escribas otros CSV ni votos humanos. Una observación dudosa se conserva como dudosa. '
                        'Evita leer historiales extensos o repetir auditorías de CUDA y fuentes.')
                    prompt+=(' El supervisor ya recuperó el contexto y la documentación; este turno es exclusivamente '
                             'la inspección de estas imágenes y su contrato JSON. No leas GEMINI.md, relevo ni '
                             'historiales completos. No ejecutes entrenamientos ni publicadores dentro del turno.')
                    cmd.append('--ephemeral')
                    prompt += (' Respeta el sandbox. No inicies agentes ni modifiques tareas o SQLite. '
                               'Conserva las decisiones humanas. Lee solo las filas necesarias y documenta '
                               'la decisión y el bloqueo concreto por SHA en el registro de IA.')
                    note('Selección de evidencia nueva o candidatas existentes para cotejo individual.')
                elif recover and not probe:
                    prompt = recovery_prompt() if not recovery_used else None
                    if not prompt:
                        note('Sin conjunto alternativo elegible o recuperación ya agotada.')
                        break
                    recovery_used = True
                    note('Cambio a expedientes de Kilo fuera del lote nocturno con evidencia completa.')
                if probe:
                    cmd.append('--ephemeral')
                    prompt = 'Responde solo SIGE_SUPERVISOR_OK. No leas ni escribas archivos.'
                note(f'Inicio turno {turn + 1}, filas {row}–{end}, prueba={probe}')
                turn += 1
                try:
                    result = subprocess.run(cmd + [prompt], cwd=ROOT, stdin=subprocess.DEVNULL,
                                            capture_output=True, encoding='utf-8', errors='replace',
                                            timeout=max(1, min(1200, deadline - time.monotonic())),
                                            creationflags=subprocess.CREATE_NO_WINDOW)
                except subprocess.TimeoutExpired:
                    if watch_evidence and not probe:
                        from reservas_revision import finish
                        finish(Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset',
                               f'codex:supervisor:{os.getpid()}',[item[0] for item in selected],'turno_timeout')
                        note('Turno agotado; reservas liberadas, siguiente sesión efímera tras espera controlada.')
                        time.sleep(max(0,min(900,deadline-time.monotonic())))
                        continue
                    break
                except OSError as exc:
                    note(f'No se pudo ejecutar CLI: {exc}')
                    break
                errors = [result.stderr]
                probe_ok = False
                for line in result.stdout.splitlines():
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    kind = event.get('type')
                    if kind in ('error', 'turn.failed'):
                        errors.append(line)
                    elif kind == 'turn.completed':
                        note('Uso reportado: ' + json.dumps(event.get('usage', {})))
                    elif event.get('item', {}).get('text') == 'SIGE_SUPERVISOR_OK':
                        probe_ok = True
                after = next_row()
                (state/f'turno-{time.time_ns()}.jsonl').write_text(result.stdout,encoding='utf8')
                if watch_evidence and not probe:
                    from reservas_revision import save_identity,finish
                    try:
                        if result.returncode==0 and contract.is_file():
                            decisions=json.loads(contract.read_bytes())
                            allowed={item[0]:item for item in selected}
                            if not isinstance(decisions,list):
                                raise ValueError('Contrato de inspección inválido.')
                            valid=[]
                            seen=set()
                            for decision in decisions:
                                try:
                                    if 'evidencia' not in decision and isinstance(decision.get('evidencia_visual'),str):
                                        decision['evidencia']=decision['evidencia_visual']
                                    item=allowed[decision['sha256']]
                                    if (decision['sha256'] in seen or decision.get('modelo')!=item[1]
                                            or decision.get('decision') not in ('correcto','incorrecto','dudoso')
                                            or not isinstance(decision.get('evidencia'),str)
                                            or not decision['evidencia'].strip()):
                                        raise ValueError('Decisión inválida, repetida o sin evidencia.')
                                    integrity=hashlib.sha256(Path(item[4]).read_bytes()).hexdigest()
                                    if integrity!=item[0]:
                                        raise ValueError('El archivo cambió respecto al SHA reservado.')
                                    decision['sha_integridad']=integrity
                                    valid.append(decision)
                                    seen.add(integrity)
                                except (OSError,ValueError,KeyError,TypeError) as exc:
                                    note('Una fotografía queda pendiente: '+str(exc)[:200])
                            saved=save_identity(Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset',
                                f'codex:supervisor:{os.getpid()}',valid)
                            checkpoint=state/'checkpoint-sha.json'
                            temporary=checkpoint.with_suffix('.tmp')
                            temporary.write_text(json.dumps(dict(fecha=time.time(),contrato=str(contract),
                                sha_inspeccionados=[item['sha256'] for item in valid],
                                decisiones_persistidas=saved,modo='individual_ia',
                                siguiente='siguiente SHA documentado sin decisión ni reserva ajena'),
                                ensure_ascii=False,indent=2),encoding='utf8')
                            temporary.replace(checkpoint)
                            note(f'Revisiones individuales persistidas: {saved}.')
                    except (OSError,ValueError,KeyError,TypeError) as exc:
                        note('Contrato pendiente sin aprobar: '+str(exc)[:300])
                    finally:
                        finish(Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset',
                               f'codex:supervisor:{os.getpid()}',[item[0] for item in selected],'fin_turno')
                if not probe:
                    try:
                        refreshed=subprocess.run([sys.executable,'-B',str(ROOT/'scripts/cotizador/identidad_dataset.py'),
                                        str(Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset')],
                                       cwd=ROOT,timeout=90,creationflags=subprocess.CREATE_NO_WINDOW,
                                       stdout=subprocess.DEVNULL,check=False)
                        if refreshed.returncode not in (0,75):
                            note('Actualización de identidad aplazada; el publicador conserva las decisiones.')
                        publication = publish()
                    except (OSError, subprocess.TimeoutExpired,subprocess.CalledProcessError) as exc:
                        note(f'Publicador detenido: {exc}')
                        break
                    if publication.returncode==75:
                        note('Publicador ocupado: decisiones guardadas; el ciclo y el próximo turno reintentan sin detener el supervisor.')
                    elif publication.returncode:
                        note('Publicación fallida: ' + publication.stderr[-2000:])
                        break
                after_count = published_individual()
                delta = after_count - before_count
                identity_delta = identity_count()-before_identity
                if not probe:
                    night_report(state)
                note(f'Salida {result.returncode}; siguiente fila {after}; prueba correcta={probe_ok}; '
                     f'IA publicadas {before_count} → {after_count} (delta {delta:+d}); '
                     f'identidades nuevas {identity_delta:+d}')
                if probe:
                    return 0 if probe_ok and result.returncode == 0 else 1
                error = '\n'.join(errors).strip()
                if error:
                    note(error[-2000:])
                if STOP_ERRORS.search(error):
                    if watch_evidence and not AUTH_ERRORS.search(error):
                        quota_retries += 1
                        from cuota_codex import next_available
                        known_reset=next_available(limits) if 'limits' in locals() else None
                        resume_epoch=known_reset+60 if known_reset and known_reset>time.time() else time.time()+5*3600
                        try:
                            subprocess.run(['powershell.exe','-NoProfile','-File',str(ROOT/'scripts/cotizador/reprogramar_cuota_nocturna.ps1'),
                                '-Epoch',str(int(resume_epoch*1000))],capture_output=True,timeout=30,
                                creationflags=subprocess.CREATE_NO_WINDOW)
                        except (OSError,subprocess.TimeoutExpired):note('Se conserva reanudacion local; tarea pendiente de actualizar.')
                        delay=min(max(1,resume_epoch-time.time()),deadline-time.monotonic())
                        note(f'Límite del proveedor; espera {int(delay)} s y consulta de reset real antes de invocar modelo.')
                        time.sleep(max(0,delay))
                        continue
                    note('Detenido por autenticación, cuota o límite del proveedor.')
                    break
                if CONTEXT_ERRORS.search(error) and watch_evidence:
                    context_failures+=1
                    note('Límite de contexto: contrato y decisiones guardadas; próxima sesión efímera recuperará por SHA.')
                    time.sleep(max(0,min(900 if context_failures<3 else 3600,deadline-time.monotonic())))
                    continue
                context_failures=0
                quota_retries=0
                if watch_evidence:
                    failures = failures+1 if result.returncode or (delta<=0 and identity_delta<=0) else 0
                    if failures>=2:
                        note('Dos turnos sin identidad nueva: recuperación documental local y pausa de modelo.')
                        try:
                            subprocess.run([sys.executable,'-B',str(ROOT/'scripts/cotizador/recuperar_documentos.py'),
                                str(Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'),
                                '--limite','500','--segundos','45'],cwd=ROOT,timeout=75,
                                creationflags=subprocess.CREATE_NO_WINDOW,stdout=subprocess.DEVNULL,check=False)
                        except subprocess.TimeoutExpired:
                            note('Recuperación documental aplazada; conserva checkpoint.')
                        failures=0
                        time.sleep(max(0,min(1800,deadline-time.monotonic())))
                        continue
                    pause=120 if delta>0 or identity_delta>0 else 900
                    note(f'Próximo lote en {pause} s; solo candidatas nuevas, cuota comprobada y reservas compartidas.')
                    time.sleep(max(0, min(pause, deadline - time.monotonic())))
                    continue
                if recover and (result.returncode or delta <= 0):
                    note('Recuperación sin incorporaciones; se detienen los reintentos de Codex.')
                    break
                failures = failures + 1 if result.returncode or delta <= 0 else 0
                if failures >= 2:
                    note('Dos turnos sin avance publicado; se comprobará una alternativa de Kilo.')
                if failures:
                    time.sleep(30)
            note(f'Fin del supervisor; siguiente fila {next_row()}.')
            if not probe:
                night_report(state)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--hours', type=float, default=5)
    parser.add_argument('--max-turns', type=int, default=30)
    parser.add_argument('--probe', action='store_true')
    parser.add_argument('--recovery-only', action='store_true')
    parser.add_argument('--watch-evidence', action='store_true')
    parser.add_argument('--until', type=datetime.fromisoformat)
    args = parser.parse_args()
    if args.until and args.until.utcoffset() is None:
        parser.error('--until requiere zona horaria')
    raise SystemExit(run(args.cli, args.state, args.hours, args.max_turns, args.probe,
                         args.recovery_only, args.watch_evidence, args.until))
