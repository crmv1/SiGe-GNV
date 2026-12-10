"""Reconcilia por SHA el corte anterior y el publicado tras corregir copias."""
import csv,json,os,sqlite3,time
from pathlib import Path
from io_entrenamiento import atomic_json
ROOT=Path(os.environ['LOCALAPPDATA'])/'SIGE-GNV-Dataset';REPO=Path(__file__).resolve().parents[2]
STATE=ROOT/'nocturna-codex-20261204'
TARGET={'Suzuki Swift':(243,194),'Toyota Vitz':(199,157),'Suzuki Carry':(117,87),'Toyota Hiace':(263,234),'Hyundai Accent':(406,395)}
def votes(path):
    result={}
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        for table in ('identidad_revision','identidad_calibracion','decisiones'):
            for row in db.execute(f'SELECT * FROM {table}'):result[table,row[0],row[1]]=tuple(row[2:])
    return result
def run():
    proof=json.loads((ROOT/'duplicados-recurso-resueltos.json').read_bytes())
    with sqlite3.connect(REPO/'docs/cotizador-dataset/publicaciones.sqlite') as db:
        before=db.execute('SELECT id FROM cortes WHERE fecha<? ORDER BY fecha DESC LIMIT 1',(proof['fecha'],)).fetchone()[0]
        after=db.execute('SELECT id FROM cortes ORDER BY fecha DESC LIMIT 1').fetchone()[0]
        a={(m,s) for m,s in db.execute('SELECT modelo,sha FROM verificadas WHERE corte=?',(before,))}
        b={(m,s) for m,s in db.execute('SELECT modelo,sha FROM verificadas WHERE corte=?',(after,))}
    previous=votes(STATE/'respaldo-auditoria/decisiones.sqlite');now=votes(ROOT/'decisiones.sqlite')
    deleted=[k for k in previous if k not in now];changed=[k for k in previous if k in now and previous[k]!=now[k]]
    report=json.loads((STATE/'auditoria-161-resumen.json').read_bytes())
    per={}
    for model,(first,last) in TARGET.items():
        old={s for m,s in a if m==model};new={s for m,s in b if m==model}
        per[model]=dict(antes_correccion=len(old),despues_correccion=len(new),sha_originales_incorporadas=sorted(new-old),sha_copias_retiradas=sorted(old-new),neto=len(new)-len(old),referencia_reportada=[first,last])
    added={s for m,s in b-a};removed={s for m,s in a-b}
    file=STATE/'auditoria-161.csv';rows=list(csv.DictReader(file.open(encoding='utf-8-sig')))
    for r in rows:
        if r['sha256'] in added:r['estado']='original_unico_recuperado; humana+documentos+recurso+pixels+SHA'
        elif r['sha256'] in removed:r['estado']='copia_digital_confirmada_excluida; original_conservado'
    for model,s in b-a:
        if model in TARGET and not any(r['sha256']==s for r in rows):rows.append(dict(modelo=model,sha256=s,motivo='original_humano_representante_recuperado',estado='original_unico_recuperado',prueba_historica='publicaciones.sqlite'))
    fields=list(dict.fromkeys(k for r in rows for k in r))
    with file.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
    summary=dict(fecha=time.time(),causa=report['causa_comprobada'],correccion='Se conserva un original documentado ya aprobado por humano por recurso publicado; las copias equivalentes permanecen excluidas. No se borra ni modifica ningun voto humano.',por_modelo=per,grupos_resueltos=len(proof['grupos']),copias_confirmadas_excluidas=sum(len(g['copias']) for g in proof['grupos']),votos_humanos_eliminados=len(deleted),votos_humanos_cambiados=len(changed),cortes_comparados=[before,after],detalle_sha='auditoria-161.csv',limite_prueba=report['limitacion'],escritor_unico=report['escritor_unico'])
    atomic_json(STATE/'auditoria-161-resumen.json',summary)
    atomic_json(STATE/'auditoria-humanas-diff.json',dict(eliminadas=deleted,cambiadas=changed))
    print(json.dumps({m:{k:v for k,v in x.items() if not k.startswith('sha_')} for m,x in per.items()},ensure_ascii=False))
    print('votos_humanos_eliminados',len(deleted),'cambiados',len(changed))
if __name__=='__main__':run()
