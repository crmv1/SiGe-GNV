"""Publicación atómica con tolerancia a lectores de Windows y un escritor por run."""
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


def temporary_for(target):
    target=Path(target)
    return target.with_name(f'{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp')


def commit(temporary,target,critical=True,attempts=8):
    temporary,target=Path(temporary),Path(target)
    for attempt in range(attempts):
        try:
            temporary.replace(target)
            return True
        except PermissionError:
            if attempt==0:
                logging.warning('PID %s: archivo temporalmente bloqueado: %s; se reintenta.',os.getpid(),target.name)
            if attempt+1<attempts:
                time.sleep(min(.025*2**attempt,.5))
    if critical:
        # Keep both the previous committed checkpoint and the new temporary file.
        raise PermissionError(f'No se pudo confirmar {target}; candidato conservado en {temporary}.')
    logging.warning('PID %s: no se actualizó %s; el entrenamiento continúa.',os.getpid(),target.name)
    try:
        temporary.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def atomic_json(target,data,critical=True):
    temporary=temporary_for(target)
    try:
        temporary.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
        return commit(temporary,target,critical=critical)
    except PermissionError:
        if critical:
            raise
        logging.warning('PID %s: telemetría no disponible para %s; continúa.',os.getpid(),Path(target).name)
        return False


@contextmanager
def single_writer(directory):
    import msvcrt
    directory=Path(directory)
    directory.mkdir(parents=True,exist_ok=True)
    with (directory/'.entrenamiento.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as error:
            raise RuntimeError('Otro entrenamiento mantiene el bloqueo de este run.') from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
