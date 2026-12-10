import { useEffect, useRef, useState } from 'react';
import { cotizador, getProductos } from '../api';
import { calcular } from '../../../src/modules/cotizador/calculo.js';
import { encontrarModeloAceptado, mayorCapacidadAprobada, recomendar } from '../../../src/modules/cotizador/recomendacion.js';
import { referenciasCarga } from './cotizadorCarga.js';
import './cotizador.css';

const money = (n) => `${new Intl.NumberFormat('es-BO', { minimumFractionDigits: 2 }).format(n)} Bs`;
const name = (m) => `${m.marca} ${m.modelo}`;
const field = (label, input) => <label>{label}{input}</label>;
const num = (v) => v === '' ? null : Number(v);
const select = (key, label, rows, value, description, initial = '') => field(label,
  <select name={key} defaultValue={initial ?? ''}><option value="">Seleccionar</option>
    {rows.map((r) => <option key={value(r)} value={value(r)}>{description(r)}</option>)}</select>);
const input = (key, label, initial, type = 'text') => field(label, <input name={key} type={type}
  min={type === 'number' ? 0 : undefined} step={type === 'number' ? 'any' : undefined} defaultValue={initial ?? ''} />);

function equipoComercialInicial(equipos, anio, anioGuia) {
  if (!equipos?.length) return null;
  // El año de guía solo define el equipo de referencia comercial. Sin año,
  // se usa la generación de referencia y se etiqueta como pendiente de taller.
  const generacion = Number.isInteger(anio) && anio < Number(anioGuia) ? 'tercera' : 'quinta';
  const normalizar = (value) => String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  return equipos.find((item) => normalizar(item.nombre).includes(generacion)) ?? equipos[0];
}

function alternativaInicialAprobada(opciones, equipos, anio, anioGuia) {
  if (!opciones?.length) return null;
  const mayor = Math.max(...opciones.map((item) => Number(item.litros) || 0));
  const candidatas = opciones.filter((item) => Number(item.litros) === mayor);
  if (candidatas.length === 1) return candidatas[0];
  const preferido = equipoComercialInicial(equipos, anio, anioGuia);
  return candidatas.find((item) => item.equipo_id === preferido?.id)
    ?? [...candidatas].sort((a, b) => Number(a.id) - Number(b.id))[0]
    ?? null;
}

// Aprobaciones de capacidad comunicadas por la usuaria como tabla de VC Gas.
// litrosInicial usa un tamaño cuyo precio existe en MariaDB; las opciones sin
// precio en el catálogo se informan y no se les asigna un importe inventado.
const aprobacionesCapacidadPorModelo = {
  'Toyota Corolla': { litros: [50, 60], litrosInicial: 60, nota: '50 L está aprobado en la tabla, pero no tiene precio en MariaDB; 60 L sí tiene precio.' },
  'Toyota RAV4': { litros: [60, 65], litrosInicial: 60, nota: '65 L está aprobado en la tabla, pero no tiene precio en MariaDB; 60 L sí tiene precio.' },
  'Toyota Vitz': { litros: [30, 40], litrosInicial: 40, nota: '30 L está aprobado en la tabla, pero no tiene precio en MariaDB; 40 L sí tiene precio.' },
  'Hyundai Accent': { litros: [50, 60], litrosInicial: 60, nota: '50 L está aprobado en la tabla, pero no tiene precio en MariaDB; 60 L sí tiene precio.' },
  'Mazda Familia': { litros: [50, 60], litrosInicial: 60, nota: '50 L está aprobado en la tabla, pero no tiene precio en MariaDB; 60 L sí tiene precio.' },
  'Nissan Sunny': { litros: [50, 60], litrosInicial: 60, nota: '50 L está aprobado en la tabla, pero no tiene precio en MariaDB; 60 L sí tiene precio.' },
  'Suzuki Swift': { litros: [30, 40], litrosInicial: 40, nota: '30 L está aprobado en la tabla, pero no tiene precio en MariaDB; 40 L sí tiene precio.' },
  'Suzuki Alto': { litros: [20, 30, 40], litrosInicial: 40, nota: '20 L y 30 L no tienen precio en el catálogo; se usa 40 L según la indicación de VC Gas.' },
  'Toyota Hiace': { litros: [80, 100], litrosInicial: 100 },
  'Suzuki Carry': { litros: [60, 80], litrosInicial: 80 },
};

function Form({ title, children, send, convert = (v) => v }) {
  return <form onSubmit={(event) => {
    event.preventDefault();
    send(convert(Object.fromEntries(new FormData(event.currentTarget))));
  }}><strong>{title}</strong><div className="cot-grid">{children}</div><button>Guardar</button></form>;
}

function AlternativeEditor({ alternative, ficha, modelo, d, send, isAdmin }) {
  const [editing, setEditing] = useState(false);
  const [fichaId, setFichaId] = useState(String(alternative.ficha_id));
  const [equipmentId, setEquipmentId] = useState(String(alternative.equipo_id));
  const [litros, setLitros] = useState(String(alternative.litros));
  const [notes, setNotes] = useState(alternative.notas ?? '');
  const [confirmed, setConfirmed] = useState(false);
  const fichas = d.fichas.filter((item) => item.modelo_id === ficha.modelo_id && item.verificada && item.desde != null && item.hasta != null);
  return <article className="cot-approved-row">
    <p>{name(modelo)} · {ficha.generacion} · {d.equipos.find((item) => item.id === alternative.equipo_id)?.nombre} / {alternative.litros} L · {alternative.notas}
      <small> · aprobación #{alternative.id}, usuario #{alternative.verificada_por}</small></p>
    {isAdmin && (!editing ? <button type="button" onClick={() => setEditing(true)}>Editar y registrar nueva aprobación</button> : <form onSubmit={async (event) => {
      event.preventDefault();
      const ok = await send(`/alternativas/${alternative.id}`, 'PUT', {
        ficha_id:Number(fichaId), equipo_id:Number(equipmentId), litros:Number(litros), notas, confirmada:confirmed,
      });
      if (ok) { setEditing(false); setConfirmed(false); }
    }}>
      {field('Ficha verificada y rango de años', <select value={fichaId} onChange={(event) => setFichaId(event.target.value)}>
        {fichas.map((item) => <option key={item.id} value={item.id}>{name(d.modelos.find((m) => m.id === item.modelo_id))} · {item.generacion} · {item.desde}–{item.hasta}</option>)}
      </select>)}
      {field('Equipo aprobado', <select value={equipmentId} onChange={(event) => setEquipmentId(event.target.value)}>
        {d.equipos.map((item) => <option key={item.id} value={item.id}>{item.nombre}</option>)}
      </select>)}
      {field('Capacidad aprobada por el taller', <select value={litros} onChange={(event) => setLitros(event.target.value)}>
        {d.cilindros.map((item) => <option key={item.litros} value={item.litros}>{item.litros} L</option>)}
      </select>)}
      {field('Evidencia / motivo de aprobación', <textarea required maxLength={1000} value={notes} onChange={(event) => setNotes(event.target.value)} />)}
      {field('Confirmo que personal cualificado volvió a aprobar esta combinación', <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />)}
      <button type="submit" disabled={!confirmed || !notes.trim()}>Guardar nueva versión aprobada</button>
      <button type="button" onClick={() => { setEditing(false); setConfirmed(false); }}>Cancelar</button>
    </form>)}
  </article>;
}

function Catalogo({ d, send, isAdmin }) {
  const [fichaId, setFichaId] = useState('');
  const [productos, setProductos] = useState([]);
  const [inventarioError, setInventarioError] = useState('');
  const f = d.fichas.find((r) => String(r.id) === fichaId) || {};
  return <section className="cot-panel">
    <h2>Catálogo y alternativas</h2>
    {isAdmin && <>
      <Form title="Agregar modelo" send={(v) => send('/modelos','POST',v)}>
        {input('marca','Marca')}{input('modelo','Modelo')}
      </Form>
      {field('Ficha a editar', <select value={fichaId} onChange={(e) => setFichaId(e.target.value)}>
        <option value="">Nueva ficha</option>{d.fichas.map((r) => <option key={r.id} value={r.id}>
          {name(d.modelos.find((m) => m.id === r.modelo_id))} · {r.generacion}</option>)}</select>)}
      <Form key={`${fichaId}-${JSON.stringify(f)}`} title="Ficha por generación" send={(v) => send('/fichas','POST',v)}
        convert={(v) => ({ ...v, id:f.id, modelo_id:num(v.modelo_id), desde:num(v.desde), hasta:num(v.hasta), maletera_l:num(v.maletera_l), verificada:v.verificada === 'on' })}>
        {select('modelo_id','Modelo',d.modelos,(m)=>m.id,name,f.modelo_id)}
        {input('generacion','Generación / variante',f.generacion)}{input('desde','Año inicial',f.desde,'number')}
        {input('hasta','Año final',f.hasta,'number')}{input('carroceria','Carrocería',f.carroceria)}
        {input('maletera_l','Maletera (L)',f.maletera_l,'number')}{input('dimensiones','Dimensiones documentadas (con unidades)',f.dimensiones)}
        {input('codigo_chasis','Código de chasis',f.codigo_chasis)}{input('motorizacion','Motorización',f.motorizacion)}
        {input('mercado','Mercado',f.mercado)}{input('maletera_detalle','Dimensiones y configuración de maletera',f.maletera_detalle)}
        {input('fuente','Fuente y página',f.fuente)}{field('Ficha verificada',<input name="verificada" type="checkbox" defaultChecked={!!f.verificada}/>)}
      </Form>
      <Form title="Configuración comercial" send={(v) => send('/config','PUT',{ ...v, anio_guia:num(v.anio_guia) })}>
        {input('anio_guia','Año de referencia',d.config.anio_guia,'number')}
        {field('Modalidad',<select name="modalidad" defaultValue={d.config.modalidad}>
          <option value="separado">Kit + cilindro</option><option value="kit_incluye_cilindro">El kit incluye cilindro</option></select>)}
      </Form>
      {d.equipos.map((r) => <Form key={r.id} title={r.nombre} send={(v) => send(`/equipos/${r.id}`,'PUT',{ precio:num(v.precio) })}>
        {input('precio','Precio (Bs)',r.precio,'number')}</Form>)}
      <button onClick={async () => {
        try {
          const result = await getProductos();
          setProductos(result.data ?? result.productos ?? []);
          setInventarioError('');
        } catch (e) { setInventarioError(e.message); }
      }}>Consultar productos de inventario</button>
      {inventarioError && <p role="alert">{inventarioError}</p>}
      {productos.length > 0 && <p>{productos.map((p) => `#${p.id_producto} ${p.nombre}`).join(' · ')}</p>}
      {d.cilindros.map((r) => <Form key={r.litros} title={`Cilindro de ${r.litros} L`} send={(v) => send(`/cilindros/${r.litros}`,'PUT',{
        ...v, precio:num(v.precio), producto_id:num(v.producto_id) })}>
        {input('precio','Precio (Bs)',r.precio,'number')}{input('producto_id','ID de producto en inventario',r.producto_id,'number')}
        {input('ficha_oficial','Referencia de ficha oficial',r.ficha_oficial)}{input('datos_verificados','Datos verificados por VC Gas',r.datos_verificados)}
      </Form>)}
      <Form title="Registrar capacidad nueva en el catálogo" send={(v) => send('/cilindros','POST',v)}
        convert={(v) => ({ ...v, litros:num(v.litros), precio:num(v.precio), producto_id:num(v.producto_id) })}>
        {input('litros','Capacidad comercial (L)','','number')}{input('precio','Precio comercial (Bs)','', 'number')}
        {input('producto_id','ID de producto de inventario (opcional)','','number')}
        {input('ficha_oficial','Fuente de fabricante (opcional)')}{input('datos_verificados','Detalles de precio/producto (opcional)')}
      </Form>
    </>}
    {isAdmin && <Form title="Registrar alternativa comercial verificada" send={(v) => send('/alternativas','POST',v)}
      convert={(v) => ({ ...v, ficha_id:num(v.ficha_id), equipo_id:num(v.equipo_id), litros:num(v.litros), confirmada:v.confirmada === 'on' })}>
      {select('ficha_id','Ficha verificada con rango de años',d.fichas.filter((r)=>r.verificada && r.desde != null && r.hasta != null),(r)=>r.id,(r)=>`${name(d.modelos.find((m)=>m.id===r.modelo_id))} · ${r.generacion}`)}
      {select('equipo_id','Equipo',d.equipos,(r)=>r.id,(r)=>r.nombre)}
      {select('litros','Cilindro',d.cilindros,(r)=>r.litros,(r)=>`${r.litros} L`)}
      {input('notas','Evidencia de validación técnica')}{field('Confirmo la validación técnica',<input name="confirmada" type="checkbox" required />)}
    </Form>}
    {d.alternativas.map((a) => {
      const ficha = d.fichas.find((r) => r.id === a.ficha_id);
      const modelo = d.modelos.find((m) => m.id === ficha?.modelo_id);
      if (!ficha || !modelo) return null;
      return <AlternativeEditor key={a.id} alternative={a} ficha={ficha} modelo={modelo} d={d} send={send} isAdmin={isAdmin} />;
    })}
  </section>;
}

export default function CotizadorPage({ isAdmin }) {
  const [d, setData] = useState(null);
  const [tab, setTab] = useState('cotizar');
  const [photo, setPhoto] = useState('');
  const [photoFile, setPhotoFile] = useState(null);
  const [ai, setAI] = useState(null);
  const [manualMode, setManualMode] = useState(false);
  const [identifying, setIdentifying] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [model, setModel] = useState('');
  const [year, setYear] = useState('');
  const [fichaId, setFichaId] = useState('');
  const [alternative, setAlternative] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [referentialConfirmed, setReferentialConfirmed] = useState(false);
  const [referentialEquipmentId, setReferentialEquipmentId] = useState('');
  const [referentialLiters, setReferentialLiters] = useState('');
  const [history, setHistory] = useState([]);
  const [more, setMore] = useState(false);
  const image = useRef(null);
  const load = async () => setData(await cotizador());
  useEffect(() => { load().catch((e)=>setMessage(e.message)); }, []);
  useEffect(() => () => { if (photo) URL.revokeObjectURL(photo); }, [photo]);

  const send = async (path, method, data) => {
    try { setMessage(''); await cotizador(path, method, data); await load(); setMessage('Cambios guardados.'); return true; }
    catch (e) { setMessage(e.message); return false; }
  };
  const getHistory = async (before) => {
    try {
      const rows = await cotizador(`/presupuestos${before ? `?antes=${before}` : ''}`);
      setHistory((h) => before ? [...h,...rows] : rows); setMore(rows.length === 50);
    } catch (e) { setMessage(e.message); }
  };
  const reset = () => { setAlternative(''); setConfirmed(false); };
  const changeModel = (value) => {
    setModel(value); setFichaId(''); setReferentialEquipmentId(''); setReferentialLiters('');
    setReferentialConfirmed(false); reset();
  };
  const loadPhoto = (event) => {
    const f = event.target.files[0];
    if (!f) return;
    event.target.value = '';
    setAI(null); setManualMode(false); setPhoto(''); changeModel(''); setYear(''); setMessage('');
    if (!/^image\/(jpeg|png|webp)$/.test(f.type) || f.size > 8*1024*1024) {
      setPhotoFile(null);
      setMessage('Formato o tamaño de imagen inválido.'); return;
    }
    setPhotoFile(f);
    setPhoto(URL.createObjectURL(f));
  };
  const fichas = d?.fichas.filter((f) => f.modelo_id === Number(model)) ?? [];
  const vehicle = d?.modelos.find((m) => m.id === Number(model));
  const cargoReferences = vehicle ? referenciasCarga[name(vehicle)] ?? [] : [];
  const validYear = Number.isInteger(Number(year)) && Number(year) >= 1900 && Number(year) <= new Date().getFullYear()+2;
  const rule = recomendar({ fichas, alternativas:d?.alternativas ?? [], anio:validYear ? Number(year) : NaN,
    anioGuia:d?.config.anio_guia, fichaId:Number(fichaId) });
  const options = rule.opciones;
  const largestApproved = mayorCapacidadAprobada(options);
  const proposedApproved = largestApproved ?? alternativaInicialAprobada(options, d?.equipos ?? [],
    validYear ? Number(year) : null, d?.config?.anio_guia);
  const commercialSelection = String(alternative).startsWith('commercial:');
  const commercialLiters = commercialSelection ? Number(String(alternative).slice('commercial:'.length)) : null;
  const chosen = commercialSelection ? null : alternative === '' ? proposedApproved : options.find((a) => a.id === Number(alternative));
  const kit = d?.equipos.find((r) => r.id === chosen?.equipo_id);
  const cylinder = d?.cilindros.find((r) => r.litros === chosen?.litros);
  const cost = kit && cylinder && calcular(kit.precio, cylinder.precio, d.config.modalidad);
  const commercialEquipmentId = proposedApproved?.equipo_id
    ?? equipoComercialInicial(d?.equipos ?? [], validYear ? Number(year) : null, d?.config?.anio_guia)?.id
    ?? options[0]?.equipo_id ?? null;
  const commercialKit = d?.equipos.find((r) => r.id === commercialEquipmentId);
  const commercialTank = d?.cilindros.find((r) => r.litros === commercialLiters);
  const commercialScenarioCost = commercialKit && commercialTank
    ? calcular(commercialKit.precio, commercialTank.precio, d.config.modalidad) : null;
  const commercialOnlyTanks = (d?.cilindros ?? []).filter((tank) => !options.some((option) => option.litros === tank.litros));
  const commercialPriceTotals = (d?.equipos ?? []).flatMap((equipment) => (d?.cilindros ?? []).map((tank) =>
    calcular(equipment.precio, tank.precio, d.config.modalidad).total));
  const commercialPriceRange = commercialPriceTotals.length ? {
    min: Math.min(...commercialPriceTotals), max: Math.max(...commercialPriceTotals),
  } : null;
  const defaultReferentialEquipment = d?.equipos.find((r) => r.id === commercialEquipmentId)
    ?? equipoComercialInicial(d?.equipos ?? [], validYear ? Number(year) : null, d?.config?.anio_guia);
  const referentialEquipment = d?.equipos.find((r) => String(r.id) === referentialEquipmentId) ?? defaultReferentialEquipment;
  const modelApproval = vehicle ? aprobacionesCapacidadPorModelo[name(vehicle)] : null;
  const defaultReferentialCylinder = d?.cilindros.find((r) => Number(r.litros) === modelApproval?.litrosInicial);
  // Una aprobación exacta por ficha siempre tiene prioridad. En su ausencia se
  // muestra la capacidad comunicada por VC Gas para el modelo, sin llamarla
  // verificación geométrica de una variante que aún no está en el catálogo.
  const referentialCylinder = d?.cilindros.find((r) => String(r.litros) === referentialLiters)
    ?? defaultReferentialCylinder;
  const referentialCost = referentialEquipment && referentialCylinder
    ? calcular(referentialEquipment.precio, referentialCylinder.precio, d.config.modalidad) : null;
  const approvedFicha = chosen ? rule.aplicables.find((f) => f.id === chosen.ficha_id)
    : rule.aplicables.find((f) => f.id === Number(fichaId)) ?? (rule.aplicables.length === 1 ? rule.aplicables[0] : null);
  const largestKit = d?.equipos.find((r) => r.id === proposedApproved?.equipo_id);
  const largestCylinder = d?.cilindros.find((r) => r.litros === proposedApproved?.litros);
  const largestCost = largestKit && largestCylinder
    ? calcular(largestKit.precio, largestCylinder.precio, d.config.modalidad) : null;
  const savings = cost && largestCost ? Math.max(0, largestCost.total - cost.total) : 0;
  const commercialDifference = commercialScenarioCost && largestCost
    ? commercialScenarioCost.total - largestCost.total : null;
  const optionLabel = (option) => {
    const equipment = d.equipos.find((r) => r.id === option.equipo_id);
    const tank = d.cilindros.find((r) => r.litros === option.litros);
    return `${equipment.nombre} · ${tank.litros} L · ${money(calcular(equipment.precio, tank.precio, d.config.modalidad).total)}`;
  };

  return <div className="cotizador">
    <h1 className="dash-heading">Cotizador Inteligente GNV</h1>
    <p>Presupuesto referencial. No constituye una autorización técnica de instalación.</p>
    <nav aria-label="Secciones del cotizador">
      {[['cotizar','Nueva cotización'],['catalogo','Catálogo y precios'],['historial','Historial']].map(([key,label]) =>
        <button key={key} aria-pressed={tab === key} disabled={saving} onClick={()=>{
          setTab(key); setMessage(''); if(key==='historial') getHistory();
        }}>{label}</button>)}
    </nav>
    {message && <p role="status">{message}</p>}
    {!d ? <button onClick={()=>load().catch((e)=>setMessage(e.message))}>Recargar catálogo</button> : tab === 'catalogo' ?
      <Catalogo d={d} send={send} isAdmin={isAdmin} /> : tab === 'historial' ? <section className="cot-panel">
        <h2>Historial de presupuestos</h2>{!history.length && <p>Sin registros.</p>}
        {history.map(({ id, creado_en, datos:x }) => <p key={id}>#{id} · {new Date(creado_en).toLocaleString('es-BO')} ·
          {x.marca} {x.modelo} · Año {x.anio ?? 'pendiente de confirmar'} · {x.tipo_presupuesto === 'comercial_referencial' ? 'referencial; pendiente de evaluación del taller' : (x.generacion?.startsWith('DEMO LOCAL') ? 'prueba histórica' : x.generacion)} · {x.equipo} / {x.tipo_presupuesto === 'comercial_referencial' ? `${x.litros_comparacion} L (comparación de precio)` : `${x.litros} L`} · {money(x.kit)} + {money(x.cilindro)} = <strong>{money(x.total)}</strong></p>)}
        {more && <button onClick={()=>getHistory(history.at(-1)?.id)}>Ver anteriores</button>}
      </section> : <div className="cot-grid cot-workspace">
      <section className="cot-panel">
        <h2>Fotografía y reconocimiento</h2>
        <p>Modo experimental: identificación referencial de diez modelos. Confirma o corrige la sugerencia; la imagen no valida compatibilidad técnica.</p>
        {field('Fotografía (JPEG, PNG o WebP, hasta 8 MB)',<input type="file" accept="image/jpeg,image/png,image/webp" disabled={identifying}
          onChange={loadPhoto}/>) }
        {field('Capturar con la cámara del móvil',<input type="file" accept="image/jpeg,image/png,image/webp"
          capture="environment" disabled={identifying} onChange={loadPhoto} />)}
        {photo && <img ref={image} src={photo} alt="Vista previa del vehículo" />}
        <button className="cot-verify" disabled={!photo || identifying} onClick={async ()=>{
          const img = image.current;
          setIdentifying(true); setAI(null); setMessage('');
          try {
            await img.decode();
            const { identificar } = await import('./cotizadorVision.js');
            const result = await identificar(photoFile);
            setAI(result);
            const suggested = encontrarModeloAceptado(result, d?.modelos ?? []);
            if (!model && suggested) {
              setManualMode(false);
              changeModel(String(suggested.id));
              setMessage(`Sugerencia ${name(suggested)} preseleccionada. Confirma el modelo y el año.`);
            } else if (result.accepted && !suggested) {
              setManualMode(true);
              setMessage('La predicción fue aceptada, pero no coincide exactamente con el catálogo. Selecciona el modelo manualmente.');
            } else if (!result.accepted) {
              changeModel('');
              setManualMode(false);
              setMessage('');
            }
          }
          catch (e) { setMessage(e.message); }
          finally { setIdentifying(false); }
        }}>{identifying ? 'Verificando…' : 'VERIFICAR PRESUPUESTO'}</button>
        {ai && <><p>{ai.accepted ? 'Sugerencias a confirmar' : 'No se seleccionó ningún modelo.'} · {ai.ms.toFixed(0)} ms</p>
          {vehicle && ai.accepted && <p><strong>Confianza individual para {name(vehicle)}:</strong> {
            (() => { const match = (ai.top ?? []).find((entry) => entry.label === name(vehicle));
              return match ? `${(match.score * 100).toFixed(1)} %` : 'sin puntuación para el modelo seleccionado'; })()
          } <small>La confianza de esta imagen no equivale a la exactitud global del modelo.</small></p>}
          {ai.accepted && <ol>{(ai.top ?? []).map((x) => {
            const found = d.modelos.find((r)=>name(r) === x.label);
            return <li key={x.label}><button disabled={!found || !ai.accepted} onClick={()=>changeModel(String(found.id))}>
              {x.label} · {(x.score*100).toFixed(1)} %</button></li>;
          })}</ol>}
          {!ai.accepted && <div className="cot-rejection" role="alert">
            <p>No pudimos identificar este vehículo con suficiente seguridad en nuestra base de reconocimiento. Puede que no esté incluido; puedes realizar un presupuesto manual o intentar con otra fotografía.</p>
            <button type="button" onClick={()=>setManualMode(true)}>REALIZAR PRESUPUESTO MANUAL</button>
            <button type="button" onClick={()=>{
              setAI(null); setManualMode(false); setPhoto(''); setPhotoFile(null); setYear(''); setMessage(''); changeModel('');
            }}>INTENTAR CON OTRA FOTOGRAFÍA</button>
          </div>}
        </>}
        {(!ai || ai.accepted || manualMode) && field('Confirmar o corregir marca y modelo',<select value={model} onChange={(e)=>changeModel(e.target.value)}>
          <option value="">Seleccionar del catálogo</option>{d.modelos.map((r)=><option key={r.id} value={r.id}>{name(r)}</option>)}
        </select>)}
      </section>
      <section className="cot-panel cot-budget">
        <h2>Cotización comercial</h2>
        {!vehicle && <p>Sube una fotografía y verifica el presupuesto, o selecciona manualmente cualquier vehículo del catálogo.</p>}
        {vehicle && <section className="cot-quote-card" aria-live="polite" aria-label="Resultado de cotización referencial">
          <div className="cot-quote-title"><div><span>Vehículo identificado</span><h3>{name(vehicle)}</h3></div>
            {ai?.accepted && <div className="cot-confidence"><span>Confianza individual</span><strong>{(() => {
              const match = (ai.top ?? []).find((entry) => entry.label === name(vehicle));
              return match ? `${(match.score * 100).toFixed(1)} %` : 'sin puntuación para esta selección';
            })()}</strong></div>}
          </div>
          <p className="cot-quote-note">Importe referencial. La fotografía no determina qué cilindro puede instalarse; VC Gas confirma variante, espacio y compatibilidad.</p>
          {ai && !ai.accepted && <p className="cot-quote-note">La IA no aceptó la identificación; este presupuesto continúa con el vehículo que seleccionaste manualmente.</p>}
          {field('Año del vehículo (editable; puede quedar pendiente)', <input type="number" min="1980" max={new Date().getFullYear() + 2}
            placeholder="Pendiente de confirmar" value={year} onChange={(e) => { setYear(e.target.value); setFichaId(''); setReferentialConfirmed(false); reset(); }} />)}
          <p className="cot-quote-note">El año {d.config.anio_guia} es una referencia comercial; no determina compatibilidad por sí solo.</p>
          {cargoReferences.length > 0 && <div className="cot-documentation"><strong>Información publicada de carga</strong>
            <small>Las referencias corresponden a años, carrocerías y mercados concretos. Confirma la variante de tu vehículo; estas medidas no aprueban por sí solas la instalación de un cilindro.</small>
            {cargoReferences.map(({ variant, detail, source }) =>
              <p key={variant}>{variant} · {detail} · <a href={source} target="_blank" rel="noreferrer">Fuente</a></p>)}</div>}
          {approvedFicha && <div className="cot-documentation"><strong>Ficha de variante</strong>
            <p>{approvedFicha.generacion} · {approvedFicha.desde}–{approvedFicha.hasta} · {approvedFicha.carroceria ?? 'carrocería sin dato'}</p>
            {approvedFicha.maletera_detalle && <p>{approvedFicha.maletera_detalle}</p>}
            {approvedFicha.maletera_l != null && <p>Volumen de maletera documentado: {approvedFicha.maletera_l} L</p>}
            {approvedFicha.fuente && <p>Fuente: {approvedFicha.fuente}</p>}
            <small>La maletera no se usa por sí sola para aprobar una instalación.</small>
          </div>}
          {rule.aplicables.length > 1 && field('Variante para consultar las aprobaciones del taller', <select value={fichaId} onChange={(e) => { setFichaId(e.target.value); setAlternative(''); setConfirmed(false); }}>
            <option value="">Elige la variante para consultar sus aprobaciones</option>{rule.aplicables.map((f) => <option key={f.id} value={f.id}>{f.generacion} · {f.desde}–{f.hasta} · {f.carroceria ?? 'carrocería no documentada'}</option>)}
          </select>)}
          {options.length > 0 ? <>
            <p className="cot-quote-note">La propuesta inicial usa la mayor capacidad aprobada para esta ficha. También puedes consultar otros tamaños como escenarios comerciales.</p>
            {field('Propuesta y otras capacidades', <select value={commercialSelection ? alternative : (chosen?.id ?? '')} onChange={(e) => {
              setAlternative(e.target.value); setConfirmed(false); setReferentialConfirmed(false);
            }}>
              <optgroup label="Combinaciones aprobadas por VC Gas">
                {options.map((a) => <option key={`approved-${a.id}`} value={a.id}>{optionLabel(a)} · aprobada</option>)}
              </optgroup>
              {commercialOnlyTanks.length > 0 && commercialKit && <optgroup label="Solo precio comercial · sin aprobación técnica">
                {commercialOnlyTanks.map((tank) => {
                  const scenario = calcular(commercialKit.precio, tank.precio, d.config.modalidad);
                  return <option key={`commercial-${tank.litros}`} value={`commercial:${tank.litros}`}>
                    {tank.litros} L · escenario no aprobado · {money(scenario.total)}
                  </option>;
                })}
              </optgroup>}
            </select>)}
            {commercialSelection && commercialScenarioCost && <>
              <div className="cot-approved-reason cot-commercial-scenario"><strong>Escenario comercial; esta combinación no está aprobada para instalación.</strong>
                <span>Equipo de referencia: {commercialKit?.nombre}.</span>
                <span>Cilindro de {commercialTank?.litros} L; importe para comparar precios.</span>
                {approvedFicha?.fuente && <span>Ficha consultada: {approvedFicha.fuente}</span>}
              </div>
              <div className="cot-quote-lines"><p>{commercialKit.nombre} <span>{money(commercialScenarioCost.kit)}</span></p>
                <p>Cilindro de {commercialTank.litros} L · solo precio <span>{money(commercialScenarioCost.precio_catalogo_cilindro)}</span></p></div>
              <div className="cot-grand-total"><span>TOTAL DEL ESCENARIO</span><strong>{money(commercialScenarioCost.total)}</strong></div>
              {commercialDifference != null && commercialDifference !== 0 && <p className="cot-savings">
                {commercialDifference < 0 ? 'Ahorro' : 'Diferencia'} frente a la propuesta aprobada: <strong>{commercialDifference < 0 ? money(-commercialDifference) : `+${money(commercialDifference)}`}</strong>
              </p>}
              {field('Confirmo que es una comparación comercial pendiente de evaluación', <input type="checkbox" checked={referentialConfirmed}
                onChange={(e) => setReferentialConfirmed(e.target.checked)} />)}
              <button className="cot-save-quote" disabled={!referentialConfirmed || saving} onClick={async () => {
                setSaving(true);
                try {
                  const result = await cotizador('/presupuestos', 'POST', { modo:'comercial_referencial', modelo_id:Number(model), anio:validYear ? Number(year) : null,
                    equipo_id:Number(commercialKit.id), litros:Number(commercialTank.litros), confirmado:true, total_visto:commercialScenarioCost.total });
                  setMessage(`Cotización #${result.id} guardada en el historial.`); setReferentialConfirmed(false); setTab('historial'); await getHistory();
                } catch (e) { setMessage(e.message); setReferentialConfirmed(false); await load().catch(() => {}); }
                finally { setSaving(false); }
              }}>{saving ? 'Guardando…' : 'GUARDAR COTIZACIÓN'}</button>
            </>}
            {chosen && cost && <>
              <div className="cot-approved-reason"><strong>{proposedApproved?.id === chosen.id ? 'Propuesta: mayor capacidad aprobada para esta ficha.' : 'Combinación aprobada por el taller.'}</strong>
                <span>Ficha: {approvedFicha?.generacion} · {approvedFicha?.desde}–{approvedFicha?.hasta}</span>
                {approvedFicha?.fuente && <span>Fuente documentada: {approvedFicha.fuente}</span>}
                {chosen.notas && <span>Aprobación registrada: {chosen.notas}</span>}
                <span>Registro de combinación #{chosen.id}.</span>
              </div>
              <div className="cot-quote-lines"><p>{kit.nombre} <span>{money(cost.kit)}</span></p><p>Cilindro aprobado de {cylinder.litros} L <span>{money(cost.precio_catalogo_cilindro)}</span></p></div>
              <div className="cot-grand-total"><span>TOTAL REFERENCIAL</span><strong>{money(cost.total)}</strong></div>
              {largestApproved && largestApproved.id !== chosen.id && savings > 0 && <p className="cot-savings">Ahorro frente a la propuesta de mayor capacidad: <strong>{money(savings)}</strong></p>}
              {field('Confirmo el modelo, año y combinación aprobada', <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />)}
              <button className="cot-save-quote" disabled={!validYear || !confirmed || saving} onClick={async () => {
                setSaving(true);
                try {
                  const result = await cotizador('/presupuestos', 'POST', { modelo_id:Number(model), anio:Number(year), alternativa_id:chosen.id, confirmado:true, total_visto:cost.total });
                  setMessage(`Cotización #${result.id} guardada en el historial.`); setConfirmed(false); setTab('historial'); await getHistory();
                } catch (e) { setMessage(e.message); setConfirmed(false); await load().catch(() => {}); }
                finally { setSaving(false); }
              }}>{saving ? 'Guardando…' : 'GUARDAR COTIZACIÓN'}</button>
            </>}
            {!chosen && !commercialSelection && <p className="cot-quote-note">No se pudo determinar una propuesta única. Consulta con VC Gas antes de guardar.</p>}
          </> : <>
            <p className="cot-quote-note">{modelApproval
              ? 'Propuesta basada en la aprobación de capacidad de VC Gas para este modelo, según la tabla recibida. Confirma año y variante para aplicarla a la ficha exacta.'
              : 'No hay una aprobación de capacidad para este modelo en la tabla disponible. Puedes consultar precios comerciales; no se indica compatibilidad.'}</p>
            {commercialPriceRange && <div className="cot-price-range"><strong>{modelApproval ? 'Capacidad aprobada por VC Gas para este modelo' : 'Escenario comercial automático'}</strong>
              <span>El catálogo ofrece alternativas de {money(commercialPriceRange.min)} a {money(commercialPriceRange.max)}. El total inicial usa {referentialCylinder?.litros ?? 'una capacidad sin precio registrado'} L; puedes cambiar equipo y capacidad.</span>
              <small>{modelApproval?.nota ?? 'Las opciones fuera de las capacidades aprobadas son solo escenarios comerciales.'} La instalación requiere inspección del taller.</small>
            </div>}
            {field('Equipo comercial', <select value={referentialEquipment?.id ?? ''} onChange={(e) => { setReferentialEquipmentId(e.target.value); setReferentialConfirmed(false); }}>
              {d.equipos.map((equipment) => <option key={equipment.id} value={equipment.id}>{equipment.nombre} · {money(equipment.precio)}</option>)}
            </select>)}
            {field(modelApproval ? 'Capacidad recomendada por VC Gas; cambia para comparar precios' : 'Capacidad para comparar precios (sin aprobación técnica)', <select value={referentialCylinder?.litros ?? ''} onChange={(e) => { setReferentialLiters(e.target.value); setReferentialConfirmed(false); }}>
              <option value="">Elegir capacidad solo para comparar precios</option>
              {d.cilindros.map((tank) => <option key={tank.litros} value={tank.litros}>{tank.litros} L · {money(tank.precio)}{modelApproval?.litros.includes(Number(tank.litros)) ? ' · Aprobado por VC Gas' : ' · escenario comercial'}</option>)}
            </select>)}
            {referentialEquipment && referentialCylinder && referentialCost && <>
              <div className="cot-quote-lines"><p>{referentialEquipment.nombre} <span>{money(referentialCost.kit)}</span></p>
                <p>{modelApproval?.litros.includes(Number(referentialCylinder.litros))
                  ? `Cilindro aprobado por VC Gas de ${referentialCylinder.litros} L`
                  : `Cilindro de ${referentialCylinder.litros} L · solo precio`} <span>{money(referentialCost.precio_catalogo_cilindro)}</span></p></div>
              <div className="cot-grand-total"><span>TOTAL DEL PRESUPUESTO REFERENCIAL</span><strong>{money(referentialCost.total)}</strong></div>
              <p className="cot-quote-note">{modelApproval?.litros.includes(Number(referentialCylinder.litros))
                ? `Capacidad aprobada por VC Gas para ${name(vehicle)} según la tabla recibida; confirma la variante y año antes de instalar.`
                : `Escenario comercial: la capacidad elegida solo compara precios y no está aprobada por VC Gas para ${name(vehicle)}.`}</p>
              {field('Confirmo el modelo y que el presupuesto es referencial; falta validar la variante y la instalación', <input type="checkbox" checked={referentialConfirmed} onChange={(e) => setReferentialConfirmed(e.target.checked)} />)}
              <button className="cot-save-quote" disabled={!referentialConfirmed || saving} onClick={async () => {
                setSaving(true);
                try {
                  const result = await cotizador('/presupuestos', 'POST', { modo:'comercial_referencial', modelo_id:Number(model), anio:validYear ? Number(year) : null,
                    equipo_id:Number(referentialEquipment.id), litros:Number(referentialCylinder.litros), confirmado:true, total_visto:referentialCost.total });
                  setMessage(`Cotización #${result.id} guardada en el historial.`); setReferentialConfirmed(false); setTab('historial'); await getHistory();
                } catch (e) { setMessage(e.message); setReferentialConfirmed(false); await load().catch(() => {}); }
                finally { setSaving(false); }
              }}>{saving ? 'Guardando…' : 'GUARDAR COTIZACIÓN'}</button>
            </>}
          </>}
        </section>}
      </section>
    </div>}
  </div>;
}
