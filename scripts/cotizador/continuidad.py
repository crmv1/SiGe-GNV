"""Publica en GEMINI.md un bloque operativo a partir del último corte persistente."""
import argparse
import json
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

BEGIN='<!-- SIGE-GNV:ESTADO:INICIO -->'
END='<!-- SIGE-GNV:ESTADO:FIN -->'


def read_json(path, default):
    return json.loads(path.read_text(encoding='utf8')) if path.is_file() else default


def render(root, progress):
    state=read_json(root/'estado-ciclo.json',{})
    metrics=read_json(root/'rendimiento.json',{})
    queue=read_json(root/'cola-revision.json',{})
    jobs=read_json(root/'cola-operativa.json',{})
    accelerator=read_json(root/'cuda-validada.json',{})
    rows=read_json(progress,[])
    totals={key:sum(row[key] for row in rows) for key in ('descargadas','verificadas','pendientes','descartadas')}
    now=datetime.now().astimezone().strftime('%d/%m/%Y %H:%M:%S %z')
    updated=state.get('actualizado')
    stamp=datetime.fromtimestamp(updated).astimezone().isoformat(timespec='seconds') if updated else 'sin señal'
    rates=metrics.get('por_hora',{})
    resources=metrics.get('recursos',{})
    output=[BEGIN,'## Estado operativo generado por el recolector',
            f'Actualización local: **{now}**. Señal de ciclo: {stamp}.',
            'Meta: 30.000 originales, 1.000 por clase. Cotizador web: MobileNetV2, abstención y selector manual.',
            f'Corte: {totals["descargadas"]} descargadas, {totals["verificadas"]} verificadas, {totals["pendientes"]} pendientes, {totals["descartadas"]} descartadas.',
            f'Tasa neta observada por hora: descargas {rates.get("descargadas")}, procesadas {rates.get("procesadas")}, verificadas {rates.get("verificadas")}.',
            f'Ciclo: etapa {state.get("etapa","sin señal")}, PID registrado {state.get("pid")}, hijo {state.get("hijo")}.',
            f'Intérprete de visión del ciclo: {state.get("vision_entorno","sin dato")}. Las etapas pesadas esperan CUDA.',
            'Tareas existentes: SIGE-GNV-Dataset, SIGE-GNV-Dataset-Supervisor y SIGE-GNV-Dataset-Panel.',
            f'CUDA validada: {accelerator.get("gpu","pendiente")}; PyTorch {accelerator.get("torch","sin prueba")} y runtime {accelerator.get("cuda","sin prueba")}.',
            f'Recursos del corte: {resources.get("cpu_logicos","sin medir")} CPU lógicas, RAM libre {resources.get("ram_libre","sin medir")} bytes, disco libre {resources.get("disco_libre","sin medir")} bytes.',
            'Checkpoints: %LOCALAPPDATA%/SIGE-GNV-Dataset. Conserva consolidado.csv, las SQLite, cola-revision.json y estado-ciclo.json.',
            'Fuentes: índice CarImages, índice US de Hugging Face y lotes autorizados de entrada. Consulta rendimiento.json para sus esperas.',
            'Etapas del último ciclo: '+ ', '.join(f'{name} ({result})' for name,result in state.get('etapas',{}).items()),
            'Cola persistente: '+', '.join(f'{name} ({job["estado"]}{": "+job["motivo"] if job.get("motivo") else ""})'
                                          for name,job in jobs.items()),
            'Bloqueos del corte: '+ ' · '.join(metrics.get('bloqueos',[])),
            'Próxima acción: el supervisor reevalúa cola-operativa.json y arranca SIGE-GNV-Dataset si hay trabajo. Revisa /calibracion para los votos humanos.',
            '', '| Modelo | Descargadas | Verificadas | Pendientes | Descartadas | Faltan | Entrenamiento |',
            '| --- | ---: | ---: | ---: | ---: | ---: | --- |']
    for row in rows:
        output.append(f'| {row["modelo"]} | {row["descargadas"]} | {row["verificadas"]} | {row["pendientes"]} | {row["descartadas"]} | {max(0,1000-row["verificadas"])} | {row["entrenamiento"]} |')
    count=sum(row.get('senal_completa',0) for row in queue.get('resumen',[]))
    output.extend(['',f'Señal completa para revisión: {count}. Verificación automática: 0 hasta validar una regla con evidencia independiente.',END])
    split=output.index('')
    return '\n\n'.join(output[:split])+'\n\n'+'\n'.join(output[split+1:-1])+'\n'+END


def replace_block(target,block):
    for attempt in range(8):
        original=target.read_bytes()
        source=original.decode('utf-8')
        start, stop=source.find(BEGIN),source.find(END)
        if start<0 and stop<0:
            updated=source.rstrip()+'\n\n'+block+'\n'
        elif 0<=start<stop and source.count(BEGIN)==source.count(END)==1:
            updated=source[:start]+block+source[stop+len(END):]
        else:
            raise ValueError('Marcadores de continuidad incompletos o duplicados.')
        if b'\r\n' in original:
            updated=updated.replace('\r\n','\n').replace('\n','\r\n')
        with tempfile.NamedTemporaryFile(dir=target.parent,prefix='.gemini-',delete=False) as tmp:
            staged=Path(tmp.name)
            tmp.write(updated.encode('utf-8'))
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            if target.read_bytes()==original:
                os.replace(staged,target)
                return
        except PermissionError:
            pass
        finally:
            staged.unlink(missing_ok=True)
        time.sleep(.1*(attempt+1))
    raise RuntimeError('GEMINI.md estuvo ocupado. Se conserva el texto anterior.')


def publish(root, progress, target):
    block=render(root,progress)
    replace_block(target,block)
    history=target.parent/'docs/COTIZADOR_CONTINUIDAD.md'
    if history.is_file():
        replace_block(history,block)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('datos',type=Path)
    parser.add_argument('avance',type=Path)
    parser.add_argument('gemini',type=Path)
    args=parser.parse_args()
    publish(args.datos,args.avance,args.gemini)
