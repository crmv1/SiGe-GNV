"""Ciclo Windows reanudable, independiente del IDE. Un único escritor por directorio."""
import argparse
import csv
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import msvcrt
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from recursos import local_resources
from cola_operativa import Queue, checkpoint_covers, content, decision_inputs, delivery_inputs, experimental_inputs, inputs, local_validation_jobs

HERE = Path(__file__).resolve().parent
PROGRESS_DIR = HERE.parents[1]/'docs/cotizador-dataset'
PYTHON = Path(sys.executable)
if PYTHON.name.lower() == 'pythonw.exe':
    PYTHON = PYTHON.with_name('python.exe')


def child_still_running(previous):
    pid=previous.get('hijo')
    if not pid:
        return False
    kernel=ctypes.windll.kernel32
    kernel.OpenProcess.restype=ctypes.c_void_p
    handle=kernel.OpenProcess(0x1000,False,pid)
    if not handle:
        return False
    from ctypes import wintypes
    created,exited,system,user=(wintypes.FILETIME() for _ in range(4))
    try:
        if not kernel.GetProcessTimes(ctypes.c_void_p(handle),ctypes.byref(created),ctypes.byref(exited),
                                      ctypes.byref(system),ctypes.byref(user)):
            return False
        epoch=((created.dwHighDateTime<<32)|created.dwLowDateTime)/10_000_000-11644473600
        return not (exited.dwHighDateTime or exited.dwLowDateTime) and previous['inicio']-2<=epoch<=previous['actualizado']+30
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def run(args):
    root=args.datos.resolve(); root.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(level=logging.INFO, handlers=[RotatingFileHandler(root/'ciclo.log',maxBytes=2_000_000,backupCount=3,encoding='utf8')],
                        format='%(asctime)s %(levelname)s %(message)s')
    with (root/'ciclo.lock').open('a+b') as lock:
        lock.seek(0)
        deadline=time.monotonic()+args.esperar_bloqueo
        while True:
            try:
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if time.monotonic()>=deadline: return
                time.sleep(2)
        status=root/'estado-ciclo.json'
        if status.is_file() and child_still_running(json.loads(status.read_text(encoding='utf8'))):
            logging.warning('Se aplaza la vuelta: sigue activo un hijo del ciclo anterior.')
            return
        state=dict(pid=os.getpid(),inicio=time.time(),etapas={})
        queue=Queue(root)
        if (root/'pausar-automatizacion').exists():
            return
        def heartbeat(**values):
            state.update(values,actualizado=time.time())
            tmp=status.with_suffix('.tmp')
            payload=json.dumps(state,ensure_ascii=False,indent=2)
            for attempt in range(8):
                try:
                    tmp.write_text(payload,encoding='utf8')
                    tmp.replace(status)
                    return
                except PermissionError:
                    if attempt<7: time.sleep(.05*(attempt+1))
            logging.warning('No se pudo publicar la señal de actividad; se volverá a intentar.')
        heartbeat(etapa='preparación')
        cuda_python=root/'entornos/cu126/Scripts/python.exe'
        cuda_ready=cuda_python.is_file() and (root/'cuda-validada.json').is_file()
        heartbeat(vision_entorno='cu126' if cuda_ready else 'aplazado')
        if args.adoptar and not (root/'flickr').exists():
            staging=root/'adopcion-flickr'
            shutil.copytree(args.adoptar,staging,dirs_exist_ok=True)
            staging.rename(root/'flickr')
        def step(name, *values, timeout=900, stage=None, executable=None):
            stage=stage or name
            memory_before=local_resources(root)['ram_libre']
            logging.info('Inicio %s (RAM libre %s bytes)',stage,memory_before)
            with (root/f'{name}.ultima.log').open('wb') as out:
                with subprocess.Popen([str(executable or PYTHON),str(HERE/f'{name}.py'),*map(str,values)],
                                      stdout=out,stderr=subprocess.STDOUT,
                                      creationflags=subprocess.CREATE_NO_WINDOW|subprocess.BELOW_NORMAL_PRIORITY_CLASS) as child:
                    deadline=time.monotonic()+timeout
                    heartbeat(etapa=stage,hijo=child.pid)
                    while child.poll() is None and time.monotonic()<deadline:
                        try: child.wait(timeout=min(10,max(.1,deadline-time.monotonic())))
                        except subprocess.TimeoutExpired: heartbeat()
                    if child.poll() is None:
                        child.kill(); child.wait()
                        outcome='plazo agotado; se retoma con el checkpoint'
                    elif child.returncode==75:
                        outcome='aplazado; consultar el registro de la etapa'
                    else: outcome=f'código {child.returncode}'
                    state['etapas'][stage]=outcome
                    heartbeat(hijo=None)
                    logging.info('Fin %s: %s (RAM libre tras salir %s bytes)',
                                 stage,outcome,local_resources(root)['ram_libre'])
            if stage!=name:
                try:
                    shutil.copyfile(root/f'{name}.ultima.log',root/f'{stage}.ultima.log')
                except OSError:
                    logging.exception('No se pudo conservar el registro de %s',stage)
            return outcome=='código 0'

        def vision(name,*values,timeout,stage=None):
            stage=stage or name
            reason=resource_issue(1536)
            if reason:
                state['etapas'][stage]=reason
                heartbeat()
                return False
            return step(name,*values,'--dispositivo','cuda',timeout=timeout,stage=stage,executable=cuda_python)

        def resource_issue(ram):
            if not cuda_ready:
                return 'Entorno CUDA validado pendiente'
            available=local_resources(root)['ram_libre']
            if available is not None and available<ram*1024**2:
                return f'RAM libre inferior a {ram} MiB'
            try:
                free=subprocess.check_output(['nvidia-smi','--query-gpu=memory.free','--format=csv,noheader,nounits'],
                                             text=True,timeout=5,creationflags=subprocess.CREATE_NO_WINDOW)
                if int(free.splitlines()[0])<3072:
                    return 'VRAM libre inferior a 3072 MiB'
            except (OSError,ValueError,IndexError,subprocess.SubprocessError):
                return 'Medición de VRAM pendiente'
            return ''

        def job(name,signature,action,reason=''):
            if not queue.ready(name,signature):
                return queue.jobs[name]['estado']=='completada'
            if reason:
                queue.record(name,signature,'bloqueada',reason)
                return False
            queue.record(name,signature,'en ejecución')
            try:
                ok=action()
            except (OSError,ValueError,RuntimeError):
                logging.exception('Fallo recuperable en %s',name)
                ok=False
            queue.record(name,signature,'completada' if ok else 'reintento',
                         '' if ok else state['etapas'].get(name,'Etapa sin resultado válido; revisar su registro.'))
            return ok

        def close_cycle():
            heartbeat(etapa='terminado')
            try:
                from continuidad import publish
                publish(root,PROGRESS_DIR/'progreso.json',HERE.parents[1]/'GEMINI.md')
            except (OSError,ValueError,RuntimeError):
                logging.exception('No se pudo publicar la continuidad')

        def report_progress(manifest):
            opts=[]
            for flag,path in (('--particiones',root/'particiones.json'),('--fichas',root/'fichas.json'),
                              ('--decisiones',PROGRESS_DIR/'decisiones-visuales.csv')):
                if path.is_file():
                    opts.extend((flag,path))
            return step('progreso',PROGRESS_DIR,manifest,*opts,
                 '--panel',root/'decisiones.sqlite','--experimentos',root/'experimentos')

        def curate(manifest):
            step('recuperar_documentos',root,'--limite',500,'--segundos',60,timeout=85,
                 executable=cuda_python if cuda_ready else PYTHON)
            step('identidad_dataset',root,timeout=90,
                 executable=cuda_python if cuda_ready else PYTHON)
            corpus=content(manifest)
            humans=decision_inputs(root)
            roadmap=content(HERE/'hitos.py')
            if queue.ready('decisiones',[corpus,humans,roadmap]):
                progress_ok=report_progress(manifest)
            else:
                progress_ok=True
            for engine,limit,seconds in (('clip',256,180),('siglip',256,240)):
                if checkpoint_covers(root,engine,manifest):
                    continue
                job(engine,[corpus,inputs([root/f'{engine}.sqlite'])],lambda: vision('clip_preliminar',manifest,root/f'{engine}.sqlite','--motor',engine,
                       '--limite',0 if args.solo_curacion else limit,
                       timeout=args.segundos if args.solo_curacion else seconds,stage=engine)
                    and checkpoint_covers(root,engine,manifest),resource_issue(1536))
            weights=root/'fuentes/ssdlite320_mobilenet_v3_large_coco-a79551df.pth'
            if weights.is_file() and not checkpoint_covers(root,'deteccion',manifest):
                job('detectar_vehiculos',[corpus,inputs([root/'deteccion.sqlite'])],lambda: vision('detectar_vehiculos',manifest,root/'deteccion.sqlite',weights,
                       '--cola',root/'cola-revision.json','--limite',384,
                       timeout=270) and checkpoint_covers(root,'deteccion',manifest),resource_issue(1536))
            evidence=[corpus,inputs([root/f'{engine}.sqlite' for engine in ('clip','siglip','deteccion')])]
            reviewed=job('revision_local',evidence,lambda:step('revision_local',root/'revision',manifest,'--clip',root/'clip.sqlite',
                    '--siglip',root/'siglip.sqlite','--cache',root/'calidad.sqlite',timeout=360))
            if reviewed:
                sheets=job('cola_prioritaria',[evidence,humans,content(HERE/'cola_prioritaria.py')],lambda:step('cola_prioritaria',root,'--indice',root/'cola-revision.json',timeout=90))
                job('decisiones',[corpus,humans,roadmap],lambda:progress_ok and sheets)
            job('comparar_predicciones',evidence,lambda:step('comparar_predicciones',root,'--salida',root/'comparacion-predicciones.json'))
            job('pares_revision',evidence,lambda:step('pares_revision',root,timeout=90))
            budget=max(240,args.segundos)
            job('experimento_local',[humans,roadmap,inputs([root/'particiones.json',*root.glob('experimentos/**/metrics.json')])],
                lambda:step('experimento_local',root,'--segundos',budget,timeout=budget+30),resource_issue(1536))
            job('rendimiento',[evidence,humans,roadmap,content(HERE/'rendimiento.py')],lambda:step('rendimiento',root,PROGRESS_DIR/'progreso.json',timeout=90))
            if (root/'particiones.json').is_file() and (root/'cola-revision.json').is_file():
                provisional=root/'experimentos-semisupervisados'
                night_path=root/'entrenamiento-nocturno.json'
                night=json.loads(night_path.read_bytes()) if night_path.is_file() else {}
                night_active=night.get('hasta',0)>time.time()
                references=content(PROGRESS_DIR/'referencias-experimentales.csv')
                def prepare_experimental():
                    return (step('semisupervisado',root,timeout=90,
                                 executable=cuda_python if cuda_ready else PYTHON)
                            and report_progress(manifest))
                job('semisupervisado',experimental_inputs(root),prepare_experimental)
                local_jobs = local_validation_jobs(root)
                if 'clasificar_lotes' in local_jobs:
                    job('clasificar_lotes', local_jobs['clasificar_lotes'],
                        lambda:step('clasificar_lotes', root, '--limite', 4000, timeout=90,
                                    executable=cuda_python if cuda_ready else PYTHON))
                if 'calibrar_aceptacion' in local_jobs:
                    job('calibrar_aceptacion', local_jobs['calibrar_aceptacion'],
                        lambda:step('calibrar_aceptacion', root, '--etiquetas',
                                    root/'etiquetas-calibracion-independientes.csv', timeout=90,
                                    executable=cuda_python if cuda_ready else PYTHON))
                if night_active:
                    job('ajuste_nocturno',[content(night_path),content(provisional/'provisionales.csv'),references,
                        content(HERE/'entrenar_cuda.py'),content(HERE/'semisupervisado.py')],
                        lambda:step('semisupervisado',root,'--entrenar','--clases',*night['clases'],
                            '--min-provisionales',str(night.get('min_provisionales',20)),'--epochs',str(night.get('epochs',30)),
                            '--ajustar-backbone',str(night.get('ajustar_backbone',5)),
                            timeout=3600,executable=cuda_python),resource_issue(night.get('ram_min_mib',2048)))
                elif references or not any(provisional.glob('*/provisional/run/metrics.json')):
                    signature=references or content(provisional/'provisionales.csv')
                    if references and (provisional/'provisionales.csv').is_file():
                        from collections import Counter
                        with (PROGRESS_DIR/'referencias-experimentales.csv').open(encoding='utf-8-sig') as stream:
                            reserved_labels={row['modelo'] for row in csv.DictReader(stream)}
                        with (provisional/'provisionales.csv').open(encoding='utf8') as stream:
                            available=Counter(row['modelo'] for row in csv.DictReader(stream))
                        signature=[references,content(HERE/'semisupervisado.py'),
                                   sorted((label,available[label]//32) for label in reserved_labels if available[label]>=32)]
                    job('piloto_semisupervisado',signature,
                        lambda:step('semisupervisado',root,'--entrenar',timeout=420,executable=cuda_python),
                        resource_issue(2048))
            onnx=root/'multimodal-onnx'
            name='SmolVLM2-256M-Video-Instruct'
            report=onnx/f'{name}-evaluacion.json'
            if ((onnx/f'{name}-observaciones.jsonl').is_file()
                    and not (report.is_file() and json.loads(report.read_bytes()).get('muestra_completa'))):
                job('evaluar_multimodal_onnx',inputs([onnx/f'{name}-observaciones.jsonl']),
                    lambda:step('evaluar_multimodal_onnx',root,name,'--nuevas-max',1,timeout=150,executable=cuda_python)
                    and report.is_file() and json.loads(report.read_bytes()).get('muestra_completa'),resource_issue(3072))
            if (root/'fuentes/multimodal-habilitado').is_file():
                signature=inputs([root/'multimodal.sqlite',root/'cola-revision.json'])
                job('inspeccion_multimodal',signature,lambda:vision('inspeccion_multimodal',root,timeout=180),resource_issue(5120))

        if args.solo_curacion:
            manifest=root/'consolidado.csv'
            if not manifest.is_file(): heartbeat(etapa='sin manifiestos'); return
            curate(manifest)
            close_cycle()
            return

        # Copia idempotente de fotos y manifiestos previos; el lote en curso se vuelve a leer en cada ciclo.
        inbox=root/'entrada'
        inbox.mkdir(exist_ok=True)
        checkpoint=root/'opencode-staging/checkpoint-commons-deep.json'
        if checkpoint.is_file():
            job('sellar_commons_deep',inputs([checkpoint]),lambda:step('sellar_commons_deep',root,timeout=150),
                'Disco libre insuficiente' if shutil.disk_usage(root).free < args.min_gib*1024**3 else '')
        job('importar_opencode',delivery_inputs(root),lambda:step('importar_opencode',root,timeout=300),
            'Disco libre insuficiente' if shutil.disk_usage(root).free < args.min_gib*1024**3 else '')
        commons_checkpoints=sorted(inbox.glob('commons-baja-cobertura-*/recoleccion.json'))
        if args.busqueda_individual and commons_checkpoints and not args.solo_reporte and shutil.disk_usage(root).free >= args.min_gib*1024**3:
            previous=commons_checkpoints[-1]
            retry_at=json.loads(previous.read_text(encoding='utf8')).get('retry_at')
            if retry_at and retry_at<=time.time():
                name=time.strftime('commons-baja-cobertura-%Y%m%d-%H%M%S')
                attempt=root/'commons-reintentos'/name
                if step('commons',attempt,'--reanudar-candidatos',previous.parent,timeout=180) and (
                        attempt/'recoleccion.json').is_file():
                    attempt.rename(inbox/name)
        validated=sorted((root/'entregas-validadas').glob('*/para_revision.csv'))
        for manifest in [*args.importar,*sorted(inbox.glob('*/para_revision.csv')),*validated]:
            if manifest.parent.name.startswith('opencode-') and not (manifest.parent/'LISTOS_PARA_IMPORTAR').is_file():
                continue
            target=root/'importados'/manifest.parent.name/manifest.name
            target.parent.mkdir(parents=True,exist_ok=True)
            with manifest.open(encoding='utf-8-sig',newline='') as inp, target.with_suffix('.tmp').open('w',encoding='utf8',newline='') as out:
                reader=csv.DictReader(inp); writer=csv.DictWriter(out,reader.fieldnames); writer.writeheader()
                for row in reader:
                    if row.get('archivo'):
                        source=manifest.parent/row['archivo']
                        if not source.is_file(): continue
                        asset=target.parent/'fotos'/row['modelo']/source.name
                        asset.parent.mkdir(parents=True,exist_ok=True)
                        if not asset.exists():
                            tmp=asset.with_suffix('.tmp'); shutil.copyfile(source,tmp); tmp.replace(asset)
                        row['archivo']=asset.relative_to(target.parent).as_posix()
                    writer.writerow(row)
            temporary=target.with_suffix('.tmp')
            if content(temporary)!=content(target):
                temporary.replace(target)
            else:
                temporary.unlink()
        # Son snapshots de confianza, no archivos servidos por la web.
        for src,name in ((args.particiones,'particiones.json'),(args.fichas,'fichas.json')):
            if src and src.is_file(): shutil.copyfile(src,root/name)
        manifests=sorted(root.glob('importados/*/*.csv'))
        known=['--conocidos',*manifests] if manifests else []
        progress=PROGRESS_DIR/'progreso.json'
        if args.busqueda_individual and not args.solo_reporte and shutil.disk_usage(root).free >= args.min_gib*1024**3:
            step('openverse_flickr',root/'flickr','--por-consulta',20,'--todos','--barrido','--reanudar','--prioridad',
                 '--avance',progress,*known,timeout=min(args.segundos,420))
            known_sources=[*manifests,root/'flickr/para_revision.csv']
            step('openverse_flickr',root/'wikimedia','--fuente','wikimedia','--por-consulta',15,'--todos','--barrido','--reanudar','--prioridad',
                 '--avance',progress,'--conocidos',*(p for p in known_sources if p.is_file()),timeout=180)
        elif not args.solo_reporte and shutil.disk_usage(root).free < args.min_gib*1024**3:
            logging.warning('Pausa por espacio libre insuficiente')
        for provider in ('flickr','wikimedia'):
            if (root/provider/'para_revision.csv').is_file(): manifests.append(root/provider/'para_revision.csv')
        hf_metadata=root/'fuentes'/'hf-car-metadata.csv'
        hf_lot=root/'hugging-face'
        rights_index=root/'fuentes'/'carimages-candidatas.csv'
        rights_lot=root/'carimages'
        resources=local_resources(root)
        available=resources['ram_libre']
        enough_ram=available is None or available>=1536*1024**2
        bulk_allowed=not args.solo_reporte and resources['disco_libre']>=args.min_gib*1024**3 and enough_ram
        if not args.solo_reporte and not enough_ram:
            logging.info('RAM libre insuficiente para recolección masiva; se continúa con el inventario local.')
        if rights_index.is_file() and bulk_allowed:
            known_bulk=[*manifests,hf_lot/'para_revision.csv']
            job('importar_carimages',[int(time.time()//1800),inputs([rights_index])],
                lambda:step('importar_carimages',rights_index,rights_lot,progress,'--conocidos',*known_bulk,timeout=180))
        if (rights_lot/'para_revision.csv').is_file(): manifests.append(rights_lot/'para_revision.csv')
        if hf_metadata.is_file() and bulk_allowed:
            priorities=[]
            if progress.is_file():
                classes=json.loads(progress.read_text(encoding='utf8'))
                priorities=['--labels',*(row['modelo'] for row in sorted(classes,key=lambda row:row['verificadas']))]
            job('importar_hf',[int(time.time()//1800),inputs([hf_metadata])],
                lambda:step('importar_hf',hf_metadata,hf_lot,'--maximo',1000,'--incremento',24,'--reanudar',
                 *priorities,*(['--conocidos',*manifests] if manifests else []),timeout=150))
        if (hf_lot/'para_revision.csv').is_file(): manifests.append(hf_lot/'para_revision.csv')
        if not manifests: heartbeat(etapa='sin manifiestos'); return
        staged=root/'consolidado-siguiente.csv'
        staged.unlink(missing_ok=True)
        consolidated=root/'consolidado.csv'
        def audit():
            if not step('auditar_candidatos',staged,*manifests,'--cache',root/'huellas.sqlite',
                        '--anterior',consolidated,timeout=420):
                return False
            if content(staged)!=content(consolidated):
                staged.replace(consolidated)
            else:
                staged.unlink()
            return True
        job('auditar_candidatos',inputs(manifests),audit)
        if consolidated.is_file():
            curate(consolidated)
        close_cycle()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('datos',type=Path); p.add_argument('--importar',type=Path,nargs='+',default=[])
    p.add_argument('--particiones',type=Path); p.add_argument('--fichas',type=Path)
    p.add_argument('--adoptar',type=Path,help='Copiar lote existente cuando su escritor esté detenido.')
    p.add_argument('--min-gib',type=int,default=15); p.add_argument('--segundos',type=int,default=1200)
    p.add_argument('--solo-reporte',action='store_true')
    p.add_argument('--busqueda-individual',action='store_true',help='Habilita Commons y Openverse por consulta.')
    p.add_argument('--solo-curacion',action='store_true',help='Procesar el consolidado desde los checkpoints sin recolectar.')
    p.add_argument('--esperar-bloqueo',type=int,default=0,help='Segundos de espera antes de abandonar si hay otro ciclo.')
    run(p.parse_args())
