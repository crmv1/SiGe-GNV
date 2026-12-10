"""Detecta recursos antes de reservar memoria para inferencia."""
import ctypes
import os
import shutil


def local_resources(path):
    total=available=None
    if os.name=='nt':
        class Memory(ctypes.Structure):
            _fields_=[('length',ctypes.c_uint32),('load',ctypes.c_uint32)]+[
                (name,ctypes.c_uint64) for name in ('total','available','page','page_free','virtual','virtual_free','extended')]
        memory=Memory()
        memory.length=ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            total,available=memory.total,memory.available
    return dict(cpu_logicos=os.cpu_count() or 1,ram_total=total,ram_libre=available,
                disco_libre=shutil.disk_usage(path).free)


def inference_device(torch, minimum_gib=3, requested='auto'):
    if requested=='cpu':
        return 'cpu'
    if torch.cuda.is_available():
        try:
            if torch.cuda.mem_get_info()[0]>=minimum_gib*1024**3:
                torch.ones(1,device='cuda').add_(1).cpu()
                return 'cuda'
        except (RuntimeError,AssertionError) as error:
            print(f'CUDA indisponible: {error}',flush=True)
    if requested=='cuda':
        raise RuntimeError('CUDA compatible o VRAM libre insuficiente.')
    return 'cpu'


def inference_batch(torch, device, cpu, maximum):
    if device=='cpu':
        return cpu
    free,_=torch.cuda.mem_get_info()
    # Deja al sistema 2 GiB y reserva 384 MiB por elemento del lote.
    return max(1,min(maximum,int((free-2*1024**3)//(384*1024**2))))


def host_batch(path, maximum):
    available=local_resources(path)['ram_libre']
    if available is None:
        return maximum
    if available<1024**3:
        return 1
    if available<2*1024**3:
        return min(2,maximum)
    if available<4*1024**3:
        return min(4,maximum)
    return maximum
