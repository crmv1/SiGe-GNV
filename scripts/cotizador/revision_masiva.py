"""Revisión humana de identidad dentro del panel local existente."""
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from dataset import LABELS
from decisiones_ia import records, identity_votes, individual_decisions, exclusions, visual_identity_reviews
from openverse_flickr import license_matches
from reservas_revision import claim, finish
from io_entrenamiento import atomic_json

PRIORITY=['Hyundai Accent','Nissan Bluebird','Toyota Starlet','Suzuki Swift','Toyota Corolla',
          'Toyota RAV4','Suzuki Alto','Toyota Yaris','Mazda Familia','Nissan Sentra']
ORDER=PRIORITY+[label for label in LABELS if label not in PRIORITY]
TOP10=['Toyota Corolla','Hyundai Accent','Toyota Hiace','Suzuki Alto','Toyota RAV4',
       'Mazda Familia','Suzuki Swift','Toyota Vitz','Nissan Sunny','Suzuki Carry']


def eligible_rows(root):
    result={}
    for name,key in (('elegibles-ia-opencode.json','elegibles'),('elegibles-panel.json','elegibles')):
        path=root/name
        if path.is_file():
            result.update({r['sha256']:r for r in json.loads(path.read_bytes()).get(key,[])})
    path=root/'particiones.json'
    if path.is_file():
        split=json.loads(path.read_bytes())
        for part in ('train','val','test'):
            result.update({r['sha256']:r for r in split[part] if r['modelo'] in LABELS and r.get('revisada')=='si'})
    path=root/'reservas-revision.sqlite'
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='validacion_automatica'").fetchone():
                for sha,model,decision,integrity in db.execute('SELECT sha,modelo,decision,integridad FROM validacion_automatica ORDER BY fecha'):
                    if decision=='correcto' and sha==integrity:result[sha]=dict(sha256=sha,modelo=model)
    votes=identity_votes(root)
    negative={sha for (_,sha),decision in votes.items() if decision!='correcto'}
    return {sha:r for sha,r in result.items() if sha not in negative}


def canonical_training_counts(root):
    """Read the shared SHA manifest only while it matches the current inventory file."""
    path=root/'manifiesto-entrenamiento-10.json'
    inventory=root/'consolidado.csv'
    if not path.is_file() or not inventory.is_file():return None
    try:
        manifest=json.loads(path.read_bytes());stat=inventory.stat()
        if (manifest.get('consolidado_size')!=stat.st_size
                or manifest.get('consolidado_mtime_ns')!=stat.st_mtime_ns):return None
        return manifest
    except (OSError,ValueError,TypeError):return None


def remember_eligible(root,accepted):
    result=eligible_rows(root)
    result.update(accepted)
    atomic_json(root/'elegibles-panel.json',dict(elegibles=[dict(sha256=s,modelo=r['modelo']) for s,r in result.items()],
        actualizado=time.time(),nota='Identidad documentada; grupos físicos y particiones se comprueban por separado.'))


def setup(db):
    db.execute('CREATE TABLE IF NOT EXISTS identidad_revision (modelo TEXT,sha TEXT,decision TEXT NOT NULL,fecha REAL NOT NULL,PRIMARY KEY(modelo,sha))')
    db.execute('CREATE TABLE IF NOT EXISTS identidad_revision_historial (modelo TEXT,sha TEXT,decision TEXT,fecha REAL)')


def write(root, inventory, items, decision, owner='humano', details=False):
    if decision not in ('correcto','incorrecto','dudoso') or not 1<=len(items)<=200:
        raise ValueError('Selecciona entre 1 y 200 fotografías y una decisión válida.')
    keys=[(item.get('modelo'),item.get('sha')) for item in items]
    if len(set(keys))!=len(keys) or any(key not in inventory for key in keys):
        raise ValueError('La selección contiene fotografías inexistentes o repetidas.')
    from reservas_revision import available
    usable=set(available(root,owner,[sha for _,sha in keys]))
    with closing(sqlite3.connect(root/'decisiones.sqlite',timeout=15)) as db,db:
        setup(db)
        db.execute('BEGIN IMMEDIATE')
        known=identity_votes(root)
        existing={sha:d for (_,sha),d in known.items()}
        # Primer voto durable por SHA. Un reintento de red no duplica decisiones.
        saved=0
        results=[]
        for model,sha in keys:
            if sha not in usable:
                results.append(dict(sha=sha,modelo=model,estado='fallida',motivo='Reserva activa de otro revisor; se conserva.'))
                continue
            if sha in existing:
                same=existing[sha]==decision
                results.append(dict(sha=sha,modelo=model,estado='ya_guardada' if same else 'fallida',
                    motivo='' if same else 'Existe una decisión humana diferente; se conserva.'))
                continue
            db.execute('INSERT INTO identidad_revision VALUES (?,?,?,?)',(model,sha,decision,time.time()))
            db.execute('INSERT INTO identidad_revision_historial VALUES (?,?,?,?)',(model,sha,decision,time.time()))
            saved+=1
            existing[sha]=decision
            results.append(dict(sha=sha,modelo=model,estado='guardada',motivo=''))
    finish(root,owner,[sha for _,sha in keys],decision)
    if details:
        return dict(guardadas=saved,resultados=results,
                    ya_guardadas=sum(r['estado']=='ya_guardada' for r in results),
                    fallidas=sum(r['estado']=='fallida' for r in results))
    return saved


def data(root, inventory, model='', size=100, documented_only=False, progress_path=None, owner=None, renew=False, visible=None, priority_only=True,show_completed=False):
    progress=progress_path or Path(__file__).resolve().parents[2]/'docs/cotizador-dataset/progreso.json'
    published=json.loads(progress.read_bytes())
    votes=identity_votes(root)
    done={sha for _,sha in votes}
    done.update(sha for sha,row in individual_decisions().items()
                if row.get('estado') not in ('pendiente','',None))
    done.update(sha for sha,r in visual_identity_reviews(root).items() if r.get('decision') in ('correcto','incorrecto'))
    rejected={sha for _,sha in exclusions()}
    audit=records(root/'decisiones-individuales-kilo.csv')
    rejected.update(r['sha256'] for r in audit if r.get('is_sha_duplicate')=='True'
                    or r.get('is_phash_duplicate')=='True')
    experimental={r['sha256'] for r in records(root/'experimentos-semisupervisados/provisionales.csv')}
    manifest=root/'manifiesto-alta-confianza-completo.json'
    technical=set()
    if manifest.is_file():
        technical={r['sha256'] for r in json.loads(manifest.read_bytes()).get('manifest',[])
                   if r.get('is_high_confidence')}
    duplicates=set()
    documentation={}
    database=root/'documentacion.sqlite'
    if database.is_file():
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
            documentation={sha:json.loads(value) for sha,value in db.execute('SELECT sha,evidence FROM expedientes')}
        for sha,value in documentation.items():
            if value.get('posibles_duplicados'):
                duplicates.add(sha)
    split=root/'particiones.json'
    if split.is_file():
        old=json.loads(split.read_bytes())
        done.update(row['sha256'] for part in ('train','val','test') for row in old[part]
                    if row.get('revisada')=='si')
    eligible_counts=Counter(r['modelo'] for r in eligible_rows(root).values())
    canonical=canonical_training_counts(root)
    display_counts=(Counter({m:v['total'] for m,v in canonical.get('por_modelo',{}).items()})
                    if canonical else eligible_counts)
    active_labels=[label for label in ORDER if (not priority_only or label in TOP10)
                   and (show_completed or display_counts[label]<500)]
    active_labels.sort(key=lambda label:(-max(0,500-display_counts[label]),label))
    candidates=[]
    fingerprints=set()
    seen=set()
    for (label,sha),row in inventory.items():
        if label not in active_labels:continue
        if sha in seen or sha in done or sha in rejected or sha in duplicates:
            continue
        if not row.get('archivo') or not Path(row['archivo']).is_file():
            continue
        fingerprint=row.get('phash','')
        if fingerprint and fingerprint in fingerprints:
            continue
        seen.add(sha)
        if fingerprint: fingerprints.add(fingerprint)
        doc=documentation.get(sha,{})
        allowed=license_matches(row.get('licencia',''),row.get('licencia_url',''))
        if documented_only and not (doc.get('documentos_confirmados') and allowed):
            continue
        candidates.append(dict(modelo=label,sha=sha,fuente=row['fuente'],
            licencia=row.get('licencia',''),autor=row.get('autor',''),
            documentada=bool(doc.get('documentos_confirmados')),licencia_compatible=allowed,
            reservada=bool(doc.get('reserva') or doc.get('cruces_perceptuales'))))
    # Hasta 100 por clase en la primera ronda; la cola se repone tras cada voto.
    candidates.sort(key=lambda r:(not r['documentada'],r['sha'] not in experimental,
                                   r['sha'] not in technical,not r['licencia_compatible'],r['sha']))
    buckets={label:[r for r in candidates if r['modelo']==label] for label in active_labels}
    queue=[]
    for round_index in range(100):
        for label in active_labels:
            if round_index<len(buckets[label]):
                queue.append(buckets[label][round_index])
    if model in LABELS:
        queue=[r for r in candidates if r['modelo']==model][:3000]
    else:
        queue.sort(key=lambda r:active_labels.index(r['modelo']))
    counts=Counter(votes.values())
    accepted_humans={sha:label for (label,sha),v in votes.items() if v=='correcto'}
    eligible_shas=set(eligible_rows(root))
    human_eligible=Counter(label for sha,label in accepted_humans.items() if sha in eligible_shas)
    human_accepted=Counter(accepted_humans.values())
    available=Counter(r['modelo'] for r in candidates)
    certified=sum(r.get('certificadas_completas',r['verificadas']) for r in published)
    eligible={}
    training=root/'experimentos-semisupervisados/provisionales.csv'
    for row in records(training):
        eligible.setdefault(row['modelo'],set()).add(row['sha256'])
    identity_file=root/'identidad-inventario.json'
    valid=Counter()
    if identity_file.is_file():
        valid.update(row['modelo'] for row in json.loads(identity_file.read_bytes())
                     if row['identidad_validada'] and row['procedencia_autorizada'])
    for row in published:
        valid[row['modelo']]=max(valid[row['modelo']],row.get('identidad_validada_procedencia_sha',0))
    if owner and renew:
        lease_queue=queue if visible is None else [r for r in queue if r['sha'] in visible]
        reserved=set(claim(root,owner,lease_queue,size))
        visible_rows=[r for r in queue if r['sha'] in reserved]
    else:
        visible_rows=queue[:size]
    return dict(fotografias=visible_rows,cola=len(queue),disponibles=len(candidates),
        modelos=active_labels,por_modelo=[dict(modelo=label,disponibles=available[label],
            verificadas=next((r['verificadas'] for r in published if r['modelo']==label),0),
            elegibles=display_counts[label],faltantes=max(0,500-display_counts[label]),
            humanas_aceptadas=human_accepted[label],humanas_elegibles=human_eligible[label],
            humanas_pendientes=human_accepted[label]-human_eligible[label],
            validas=valid[label],meta=500,aptas_entrenamiento=display_counts[label])
            for label in active_labels],
        contadores=dict(revisadas=sum(counts.values()),aceptadas=counts['correcto'],
            rechazadas=counts['incorrecto'],dudosas=counts['dudoso'],certificadas=certified,
            verificadas=sum(r['verificadas'] for r in published),
            aptas_entrenamiento=sum(display_counts[label] for label in TOP10),
            aceptadas_pendientes_documentacion=sum(sha not in eligible_shas for sha in accepted_humans),
            humanas_elegibles=sum(human_eligible.values()),
            elegibles_prioritarios=sum(min(500,display_counts[label]) for label in TOP10),
            deficit_entrenamiento=sum(max(0,500-display_counts[label]) for label in TOP10),
            fuente_entrenamiento='manifiesto-entrenamiento-10.json' if canonical else 'inventario-dinamico-sin-manifiesto-vigente',
            estado_entrenamiento=canonical.get('estado') if canonical else 'no_canonico',
            desconocido=(canonical.get('desconocido_por_particion') if canonical else None),
            validas=sum(valid.values()),meta=5000))


def page(token):
    return PAGE.replace('__TOKEN__',json.dumps(token))


PAGE=r"""<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Revisión masiva · SIGE-GNV</title>
<style>
body{font:16px system-ui;margin:0;background:#f4f6f8;color:#172431}
header{background:white;padding:16px 24px;position:sticky;top:0;z-index:3;border-bottom:1px solid #ccc}
button,select{font:inherit;padding:8px;margin:3px;cursor:pointer}button:disabled{cursor:wait}
#grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px;padding:20px}
article{background:white;border:3px solid transparent;padding:10px;border-radius:7px}
article.active{border-color:#176caa}article.selected{background:#d9edff}
article img{width:100%;height:155px;object-fit:contain;cursor:zoom-in}
article small{display:block}a{color:#155a87}#notice{min-height:24px}#stats{margin:8px 0}
dialog{max-width:94vw;border:0}dialog img{max-width:87vw;max-height:80vh}
table{border-collapse:collapse;margin:20px}td,th{padding:7px;text-align:left;border-bottom:1px solid #ddd}
.help{font-size:14px}#status{font-weight:600}
</style>
<header><a href="/">Panel principal</a><h1>Revisión de identidad vehicular</h1>
<label>Modelo <select id="model"><option value="">Todos los modelos</option></select></label>
<label>Fotos por lote <select id="size"><option>50</option><option selected>100</option><option>200</option></select></label>
<label><input type="checkbox" id="priorityOnly" checked> Solo los diez prioritarios</label>
<label><input type="checkbox" id="showCompleted"> Mostrar modelos con 500 elegibles</label>
<label><input type="checkbox" id="includePending" checked> Incluir documentación pendiente</label>
<div id="stats" aria-live="polite"></div>
<div><button id="selectAll">Seleccionar todas las fotografías del lote</button><button id="clear">Quitar toda la selección</button>
<button id="invert">Invertir selección</button><strong id="selectedCount">0 seleccionadas</strong>
<button data-batch="correcto">Aceptar seleccionadas revisadas</button>
<button data-batch="incorrecto">Marcar seleccionadas como incorrectas</button>
<button data-batch="dudoso">Marcar seleccionadas como dudosas</button><button id="next">Siguiente lote</button></div>
<p class="help">1 correcto · 2 incorrecto · 3 dudoso · ← → navegar · clic en la foto para ampliarla.
 Confirma únicamente las fotografías que hayas revisado personalmente. La identidad se guarda aunque falten requisitos de certificación.</p>
<div id="status" role="status"></div></header>
<main><details id="failures" hidden><summary>Fotografías sin guardar</summary><ul></ul></details><div id="grid"></div><details open><summary>Avance por vehículo · elegibilidad documental; particiones se auditan por separado</summary>
<table><thead><tr><th>Modelo</th><th>Verificadas</th><th>Elegibles / 500</th><th>Pendientes de revisión</th><th>Faltantes</th></tr></thead><tbody id="models"></tbody></table></details></main>
<dialog id="zoom"><button id="closeZoom">Cerrar</button><img alt="Fotografía ampliada"></dialog>
<script>
let token=__TOKEN__;
const grid=document.querySelector('#grid'),model=document.querySelector('#model'),
size=document.querySelector('#size'),status=document.querySelector('#status'),zoom=document.querySelector('#zoom');
const owner=sessionStorage.getItem('sige-review-owner')||('humano:'+crypto.randomUUID());
sessionStorage.setItem('sige-review-owner',owner);
let rows=[],active=0,selected=new Set(),busy=false,baseline=null;
model.value=localStorage.getItem('sige-mass-model')||'';
size.value=localStorage.getItem('sige-mass-size')||'100';
function key(r){return r.sha}
function focus(i){active=Math.max(0,Math.min(rows.length-1,i));paint();grid.children[active]?.scrollIntoView({block:'nearest'})}
function selectionKey(){return 'sige-selected:'+owner+':'+model.value}
function paint(){
 [...grid.children].forEach((card,i)=>{card.classList.toggle('active',i===active);card.classList.toggle('selected',selected.has(key(rows[i])));card.querySelector('input').checked=selected.has(key(rows[i]))});
 document.querySelector('#selectedCount').textContent=selected.size+' seleccionadas';
 sessionStorage.setItem(selectionKey(),JSON.stringify([...selected]));
}
async function jsonResponse(response){
 const text=await response.text();
 try{return JSON.parse(text)}catch{throw Error('El servidor devolvió una respuesta inválida. La selección se conserva.')}
}
async function post(items,decision){
 for(let attempt=0;attempt<2;attempt++){
  const response=await fetch('/identidad-masiva',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},
   body:new URLSearchParams({token,decision,propietario:owner,items:JSON.stringify(items.map(r=>({modelo:r.modelo,sha:r.sha})))})});
  const result=await jsonResponse(response);
  if(response.status===403&&result.codigo==='sesion_vencida'&&attempt===0){
   const renewal=await fetch('/api/revision-sesion');
   const session=await jsonResponse(renewal);
   if(!renewal.ok||!session.token)throw Error('No se pudo renovar la sesión. La selección se conserva.');
   token=session.token;
   continue;
  }
  if(!response.ok)throw Error(result.error||'No se pudo guardar. La selección se conserva.');
  return result;
 }
 throw Error('No se pudo renovar la sesión. La selección se conserva.');
}
function query(renew=false){
 const params=new URLSearchParams({modelo:model.value,tamano:size.value,pendientes:document.querySelector('#includePending').checked?'si':'no',propietario:owner});
 params.set('prioritarios',document.querySelector('#priorityOnly').checked?'si':'no');
 params.set('completos',document.querySelector('#showCompleted').checked?'si':'no');
 if(renew){params.set('reservar','si');params.set('visibles',rows.map(r=>r.sha).join(','))}
 return params;
}
async function refreshStats(){
 const response=await fetch('/api/revision-masiva?'+query());
 if(response.ok)summary(await jsonResponse(response));
}
function summary(d){
 const c=d.contadores;if(baseline===null)baseline=c.certificadas;
 document.querySelector('#stats').textContent=
 'Revisadas '+c.revisadas+' · Identidades aceptadas '+c.aceptadas+' · Rechazadas '+c.rechazadas+
 ' · Dudosas '+c.dudosas+' · Verificadas '+c.verificadas+' · Certificadas completas '+c.certificadas+' (+'+Math.max(0,c.certificadas-baseline)+' en esta apertura)'+
 ' · Aceptadas pendientes de documentación '+c.aceptadas_pendientes_documentacion+
 ' · Humanas elegibles '+c.humanas_elegibles+' · Elegibles documentadas de los diez '+c.aptas_entrenamiento+
 ' · Meta prioritaria '+c.elegibles_prioritarios+'/5.000';
 const body=document.querySelector('#models');body.replaceChildren();
 d.por_modelo.forEach(r=>{const tr=document.createElement('tr');[r.modelo,r.verificadas,r.elegibles+'/500',r.disponibles,r.faltantes].forEach(v=>{const td=document.createElement('td');td.textContent=v;tr.append(td)});body.append(tr)});
}
async function load(){
 if(busy)return;busy=true;
 document.querySelectorAll('button,select,#grid input').forEach(b=>b.disabled=true);
 status.textContent='Cargando fotografías y reservas…';
 try{
  const chosenModel=model.options.length===1?(localStorage.getItem('sige-mass-model')||''):model.value;
  const params=query();params.set('modelo',chosenModel);params.set('reservar','si');
  const response=await fetch('/api/revision-masiva?'+params);
  if(!response.ok)throw Error(await response.text());
  const d=await jsonResponse(response);summary(d);
  model.replaceChildren(new Option('Todos los modelos visibles',''));d.modelos.forEach(label=>model.add(new Option(label,label)));
  model.value=d.modelos.includes(chosenModel)?chosenModel:'';
  rows=d.fotografias;active=0;
  const remembered=new Set(JSON.parse(sessionStorage.getItem(selectionKey())||'[]'));
  selected=new Set(rows.filter(r=>remembered.has(key(r))).map(key));
  render();
  status.textContent=rows.length?'Lote listo. Cola inicial '+d.cola+'; disponibles '+d.disponibles+'.':
   'No hay fotos disponibles con este filtro. Puedes cambiar de modelo; la cola se repondrá automáticamente.';
 }catch(error){status.textContent='Error al cargar: '+error.message}finally{busy=false;document.querySelectorAll('button,select,#grid input').forEach(b=>b.disabled=false)}
}
function render(){
  grid.replaceChildren();
  rows.forEach((r,i)=>{
   const card=document.createElement('article'),label=document.createElement('label'),box=document.createElement('input');
   box.type='checkbox';box.setAttribute('aria-label','Seleccionar '+r.modelo);
   box.onchange=()=>{box.checked?selected.add(key(r)):selected.delete(key(r));active=i;paint()};
   label.append(box,document.createTextNode(r.modelo));card.append(label);
   const img=document.createElement('img');img.loading='lazy';img.alt=r.modelo+' '+(i+1);
   const args=new URLSearchParams({modelo:r.modelo,sha:r.sha});img.src='/miniatura?'+args;
   img.onclick=()=>{active=i;paint();zoom.querySelector('img').src='/foto?'+args;zoom.showModal()};
   card.append(img);
   const source=document.createElement('a');source.href=r.fuente;source.target='_blank';source.rel='noopener';source.textContent='Fuente original';card.append(source);
   const meta=document.createElement('small');meta.textContent=(r.documentada?'Documentación confirmada':'Documentación pendiente')+' · '+r.licencia+(r.reservada?' · Reservada, excluida de entrenamiento':'');card.append(meta);
   for(const [decision,text] of [['correcto','1 Correcto'],['incorrecto','2 Incorrecto'],['dudoso','3 Dudoso']]){
    const button=document.createElement('button');button.textContent=text;button.onclick=()=>save([r],decision);card.append(button)
   }
   card.onfocusin=()=>{active=i;paint()};grid.append(card);
  });paint();
}
async function save(items,decision){
 if(busy||!items.length)return;busy=true;
 document.querySelectorAll('button').forEach(b=>b.disabled=true);
 status.textContent='Guardando '+items.length+' decisiones…';
 try{
  const d=await post(items,decision);
  const completed=d.resultados||items.map(r=>({sha:r.sha,estado:'guardada'}));
  const removed=new Set(completed.filter(r=>r.estado!=='fallida').map(r=>r.sha));
  const next=rows.slice(active+1).find(r=>!removed.has(key(r)))||rows.find(r=>!removed.has(key(r)));
  rows=rows.filter(r=>!removed.has(key(r)));
  removed.forEach(sha=>selected.delete(sha));
  active=next?Math.max(0,rows.findIndex(r=>key(r)===key(next))):0;
  render();
  const failures=document.querySelector('#failures');
  failures.hidden=!d.fallidas;failures.querySelector('ul').replaceChildren();
  completed.filter(r=>r.estado==='fallida').forEach(r=>{
   const li=document.createElement('li');li.textContent=r.modelo+' · '+r.sha.slice(0,12)+' · '+r.motivo;failures.querySelector('ul').append(li)
  });
  if(!d.fallidas){busy=false;await load()}else{await refreshStats()}
  status.textContent=d.guardadas+' guardadas · '+(d.ya_guardadas||0)+' ya guardadas · '+(d.fallidas||0)+' fallidas. '+
   (d.elegibles||0)+' aptas para publicar. '+(d.motivos?.join(' · ')||'Contadores actualizados.');
 }catch(error){status.textContent='Guardado sin confirmar: '+error.message+' La selección se conserva para reintentar.'}
 finally{busy=false;document.querySelectorAll('button').forEach(b=>b.disabled=false)}
}
document.querySelector('#selectAll').onclick=()=>{rows.forEach(r=>selected.add(key(r)));paint()};
document.querySelector('#clear').onclick=()=>{selected.clear();paint()};
document.querySelector('#invert').onclick=()=>{rows.forEach(r=>{selected.has(key(r))?selected.delete(key(r)):selected.add(key(r))});paint()};
document.querySelector('#next').onclick=async()=>{
 if(busy||!rows.length)return;busy=true;
 try{await post(rows,'siguiente');selected.clear();paint();busy=false;await load()}
 catch(error){status.textContent='No se cambió de lote: '+error.message}
 finally{busy=false}
};
document.querySelectorAll('[data-batch]').forEach(b=>b.onclick=()=>save(rows.filter(r=>selected.has(key(r))),b.dataset.batch));
document.querySelector('#closeZoom').onclick=()=>zoom.close();
model.onchange=()=>{localStorage.setItem('sige-mass-model',model.value);load()};
size.onchange=()=>{localStorage.setItem('sige-mass-size',size.value);load()};
document.querySelector('#includePending').onchange=load;
document.querySelector('#priorityOnly').onchange=()=>{model.value='';localStorage.removeItem('sige-mass-model');load()};
document.querySelector('#showCompleted').onchange=()=>{model.value='';localStorage.removeItem('sige-mass-model');load()};
document.addEventListener('keydown',e=>{
 if(e.target.matches('input,select,textarea')||busy)return;
 if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();focus(active+(e.key==='ArrowRight'?1:-1))}
 const decision={'1':'correcto','2':'incorrecto','3':'dudoso'}[e.key];
 if(decision&&rows[active]){e.preventDefault();zoom.close();save([rows[active]],decision)}
});
load();setInterval(async()=>{
 if(busy||zoom.open)return;
 try{const r=await fetch('/api/revision-masiva?'+query(true));if(r.ok)summary(await jsonResponse(r));if(!rows.length)load()}catch{}
},10000);
</script></html>"""
