"""Corre pares balanceados independientes y en serie, sin tocar el test."""
import json, os, subprocess, sys, time
from datetime import datetime
from pathlib import Path


def main():
    repo=Path(__file__).resolve().parents[2]; root=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset'
    cfg_path=Path(sys.argv[1]); cfg=json.loads(cfg_path.read_bytes()); dataset=Path(cfg['training_dataset'])
    end=datetime.fromisoformat(cfg['fin']).timestamp(); state=Path(cfg['estado_informe']); state.mkdir(parents=True,exist_ok=True)
    python=root/'entornos/cu126/Scripts/python.exe'; audit=repo/'scripts/cotizador/auditar_cache_entrenamiento.py'
    train=repo/'scripts/cotizador/optimizar_cabeza_balanceada_v2.py'; log_path=state/'balanceo-experimentos.log'
    output=dataset/'comparacion-v3'; output.mkdir(parents=True,exist_ok=True)
    all_ok=True
    for arch in ('mobilenetv2','mobilenetv3','efficientnetb0'):
      source=dataset/'comparacion-v2'/arch
      audit_path=root/'dataset-mision-10-20261207'/f'cache-compatibilidad-v5-{arch}.json'
      if not audit_path.is_file():
        cmd=[str(python),'-B',str(audit),str(dataset),str(source)]
        with log_path.open('a',encoding='utf-8') as log:
          log.write(json.dumps({'fecha':datetime.now().astimezone().isoformat(),'stage':'cache_audit','architecture':arch},ensure_ascii=False)+'\n'); log.flush()
          result=subprocess.run(cmd,cwd=repo,stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode: all_ok=False; continue
      audit_data=json.loads(audit_path.read_bytes())
      required=audit_data.get('resume_compatible') and audit_data.get('blocks',{}).get('train_aug',{}).get('complete')
      if not required:
        all_ok=False
        with log_path.open('a',encoding='utf-8') as log: log.write(json.dumps({'fecha':datetime.now().astimezone().isoformat(),'stage':'skip','architecture':arch,'reason':'cache train_aug incomplete or incompatible'},ensure_ascii=False)+'\n')
        continue
      for strategy in ('sampler','class_weights'):
        if time.time()>=end: return 0
        target=output/f'{arch}-{strategy}'
        if (target/'metrics.json').is_file(): continue
        cmd=[str(python),'-B',str(train),str(dataset),str(source),str(target),'--architecture',arch,'--strategy',strategy,'--epochs','40','--lr','.0003','--precision-mixta']
        with log_path.open('a',encoding='utf-8') as log:
          log.write(json.dumps({'fecha':datetime.now().astimezone().isoformat(),'stage':'balanced_train','architecture':arch,'strategy':strategy},ensure_ascii=False)+'\n'); log.flush()
          try:
            result=subprocess.run(cmd,cwd=repo,stdout=log,stderr=subprocess.STDOUT,
              timeout=max(1,int(end-time.time())),creationflags=subprocess.CREATE_NO_WINDOW)
          except subprocess.TimeoutExpired:
            return 0
          if result.returncode:
            all_ok=False
            # The active collector/trainer owns ciclo.lock. Let the existing
            # scheduled supervisor retry this stage instead of spending the
            # remaining run trying the second balance strategy.
            if result.returncode == 75:
              return 75
    complete=all((output/f'{a}-{s}'/'metrics.json').is_file() for a in ('mobilenetv2','mobilenetv3','efficientnetb0') for s in ('sampler','class_weights'))
    marker={'updated':datetime.now().astimezone().isoformat(),'complete':complete,'all_cache_compatible':all_ok,
      'experiments':str(output),'test_read':False,'publicable':False}
    tmp=state/'balanceo-nocturno.json.tmp'; tmp.write_text(json.dumps(marker,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(tmp,state/'balanceo-nocturno.json')
    return 0 if complete else 2


if __name__=='__main__': raise SystemExit(main())
