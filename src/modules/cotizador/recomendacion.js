export function recomendar({ fichas, alternativas, anio, anioGuia, fichaId }) {
  const aplicables = fichas.filter((f) => f.verificada && f.desde != null && f.hasta != null && anio >= f.desde && anio <= f.hasta);
  const ficha = fichaId ? aplicables.find((f) => f.id === fichaId) : aplicables.length === 1 ? aplicables[0] : null;
  if (!ficha) return { aplicables, opciones: [], propuesta: null, motivo: aplicables.length ? 'variante' : 'sin_ficha' };
  const opciones = alternativas.filter((a) => a.ficha_id === ficha.id);
  const guia = anio === anioGuia ? null : anio < anioGuia ? 3 : 5;
  const preferidas = opciones.filter((a) => a.equipo_id === guia);
  const candidatas = preferidas.length ? preferidas : opciones;
  const equipos = [...new Set(candidatas.map((a) => a.equipo_id))];
  return {
    aplicables, opciones, equipo: equipos.length === 1 ? equipos[0] : null,
    propuesta: candidatas.length === 1 ? candidatas[0] : null,
    motivo: !opciones.length ? 'sin_alternativa' : preferidas.length ? 'guia' : guia == null ? 'transicion' : 'excepcion',
  };
}

const normalizarEtiqueta = (value) => String(value ?? '')
  .normalize('NFD').replace(/[\u0300-\u036f]/g, '').trim().replace(/\s+/g, ' ').toLocaleLowerCase('es');

// Ningún modelo se acepta automáticamente con score inferior al 90 %.
// Es una abstención adicional de interfaz; no cambia ni vuelve a entrenar v10.
export function aplicarAbstencionConservadora(prediccion) {
  if (prediccion?.accepted !== true) return prediccion;
  const top = prediccion.top?.[0];
  if (Number(top?.score) < 0.90) {
    return { ...prediccion, accepted: false, abstention_reason: 'confianza_menor_90' };
  }
  return prediccion;
}

/** Devuelve un modelo del catálogo solo si la predicción fue aceptada y coincide exactamente. */
export function encontrarModeloAceptado(prediccion, modelos) {
  if (prediccion?.accepted !== true || !Array.isArray(prediccion.top) || !Array.isArray(modelos)) return null;
  const label = normalizarEtiqueta(prediccion.top[0]?.label);
  if (!label || label === '__desconocido__') return null;
  return modelos.find((modelo) => normalizarEtiqueta(`${modelo.marca} ${modelo.modelo}`) === label) ?? null;
}

/** Solo propone la mayor capacidad con aprobación expresa; los empates se dejan a selección humana. */
export function mayorCapacidadAprobada(alternativas) {
  if (!Array.isArray(alternativas) || alternativas.length === 0) return null;
  const validas = alternativas.filter((item) => Number.isFinite(Number(item.litros)) && Number(item.litros) > 0);
  if (!validas.length) return null;
  const mayor = Math.max(...validas.map((item) => Number(item.litros)));
  const candidatas = validas.filter((item) => Number(item.litros) === mayor);
  return candidatas.length === 1 ? candidatas[0] : null;
}
