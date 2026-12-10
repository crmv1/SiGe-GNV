import { getToken } from '../api.js';
import { aplicarAbstencionConservadora } from '../../../src/modules/cotizador/recomendacion.js';

const API = import.meta.env.VITE_API_URL ?? 'http://localhost:3100';

/** Reconocimiento local protegido por la API; la decisión final es manual. */
export async function identificar(file) {
  if (!file) throw new Error('Selecciona una fotografía válida del vehículo.');
  const form = new FormData(); form.append('imagen', file);
  const token = getToken();
  let response;
  try {
    response = await fetch(`${API}/api/ai/vehicle-recognition`, {
      method: 'POST', headers: token ? { Authorization: `Bearer ${token}` } : {}, body: form,
      signal: AbortSignal.timeout(60000),
    });
  } catch {
    throw new Error('No se pudo conectar con la inferencia local. Puedes elegir el vehículo manualmente.');
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || !body?.success || body.mock || !body.data) {
    throw new Error(body?.mensaje || body?.message || 'No hay reconocimiento disponible. Selecciona el vehículo manualmente.');
  }
  return aplicarAbstencionConservadora(body.data);
}
