// Read-only smoke for cotizador API, guarded to isolated MariaDB 3307.
import jwt from 'jsonwebtoken';
import env from '../../src/config/env.js';

const API = process.env.SIGE_TEST_API || 'http://127.0.0.1:3100';
const health = await fetch(`${API}/api/health`);
const healthBody = await health.json();
const dbPort = health.headers.get('x-db-puerto');
if (!health.ok || dbPort !== '3307' || healthBody.database !== 'connected') {
  throw new Error('Guard stopped: API did not confirm connected test DB port 3307.');
}

// Short-lived local test JWT; not printed, persisted, or used for a password login.
const token = jwt.sign({ sub: 900001, username: 'codex-readonly-admin', rol: 'administrador' },
  env.jwtSecret, { expiresIn: '2m' });

for (const path of ['/api/vehiculos', '/api/cotizador', '/api/cotizador/presupuestos']) {
  const response = await fetch(`${API}${path}`, { headers: { Authorization: `Bearer ${token}` } });
  const body = await response.json().catch(() => ({}));
  const row = { path, status: response.status, dbPort: response.headers.get('x-db-puerto') };
  if (path === '/api/vehiculos') {
    row.count = Array.isArray(body.vehiculos) ? body.vehiculos.length : null;
  } else if (path === '/api/cotizador') {
    row.models = Array.isArray(body.modelos) ? body.modelos.length : null;
    row.equipment = Array.isArray(body.equipos)
      ? body.equipos.map(({ nombre, precio }) => ({ nombre, precio })) : null;
    row.cylinders = Array.isArray(body.cilindros)
      ? body.cilindros.map(({ litros, precio }) => ({ litros, precio })) : null;
    row.fichas = Array.isArray(body.fichas) ? body.fichas.length : null;
    row.alternatives = Array.isArray(body.alternativas) ? body.alternativas.length : null;
  } else {
    row.responseKeys = Object.keys(body);
    row.historyCount = Array.isArray(body.presupuestos) ? body.presupuestos.length
      : Array.isArray(body.rows) ? body.rows.length : null;
  }
  if (!response.ok) {
    row.error = body.error || body.message || body.code || 'API error';
  }
  console.log(JSON.stringify(row));
}
