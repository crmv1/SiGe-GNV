// `npm start` reutiliza la sesión WPPConnect ya activa. Evita lanzar
// Chromium dos veces contra el mismo perfil de WhatsApp.
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');
const { spawn } = require('node:child_process');

const ROOT = __dirname;
const PORT = Number(process.env.PORT || 21465);
const STATUS_URL = `http://127.0.0.1:${PORT}/api/gnv-taller/status`;
const CHECK_ONLY = process.argv.includes('--check-only');

async function status() {
  const response = await fetch(STATUS_URL, { signal: AbortSignal.timeout(2500) });
  if (!response.ok) throw new Error(`status HTTP ${response.status}`);
  return response.json();
}

function portOpen() {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host: '127.0.0.1', port: PORT });
    socket.setTimeout(1200);
    socket.once('connect', () => { socket.destroy(); resolve(true); });
    socket.once('error', () => resolve(false));
    socket.once('timeout', () => { socket.destroy(); resolve(false); });
  });
}

function showQr() {
  if (CHECK_ONLY) {
    console.log('CHECK_ONLY: no se abrió una ventana. Para abrir el QR ejecuta `npm start`.');
    return Promise.resolve(0);
  }
  const ps = path.join(ROOT, 'ABRIR_QR_ACTUAL.ps1');
  const child = spawn('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ps], {
    cwd: ROOT,
    stdio: 'inherit',
    windowsHide: false,
  });
  return new Promise((resolve) => {
    child.once('error', (error) => { console.error(`No se pudo abrir el visor QR: ${error.message}`); resolve(1); });
    child.once('exit', (code) => resolve(code ?? 1));
  });
}

async function run() {
  try {
    const current = await status();
    console.log(`WPPConnect ya está activo (${current.state}). No se iniciará Chromium duplicado.`);
    if (/UNPAIRED|DISCONNECTED/.test(current.state)) {
      if (Number(current.queueLength || 0) !== 0 || Number(current.messagesSent || 0) !== 0) {
        throw new Error('La cola de mensajes no está vacía; no se abrirá ni reiniciará WhatsApp.');
      }
      console.log('Se abrirá únicamente el QR local vigente; no se enviarán mensajes.');
      process.exitCode = await showQr();
    } else {
      console.log('La sesión no requiere QR.');
    }
    return;
  } catch (error) {
    if (await portOpen()) {
      console.error(`El puerto ${PORT} está ocupado pero no respondió como WPPConnect; no se iniciará otro proceso.`);
      process.exitCode = 1;
      return;
    }
    console.log('No hay una sesión escuchando; inicio una sola instancia local de WPPConnect.');
  }

  const server = spawn(process.execPath, [path.join(ROOT, 'server.js')], {
    cwd: ROOT,
    stdio: 'inherit',
    windowsHide: false,
  });
  let stopping = false;
  const stopChild = () => {
    if (!stopping) { stopping = true; server.kill(); }
  };
  process.once('SIGINT', stopChild);
  process.once('SIGTERM', stopChild);
  server.once('error', (error) => {
    console.error(`No se pudo iniciar WPPConnect: ${error.message}`);
    process.exitCode = 1;
  });
  server.once('exit', (code) => { process.exitCode = code ?? 1; });

  const deadline = Date.now() + 90000;
  while (Date.now() < deadline && !stopping) {
    try {
      const current = await status();
      console.log(`WPPConnect respondió (${current.state}).`);
      if (/UNPAIRED|DISCONNECTED/.test(current.state)) {
        console.log('QR ASCII se dibuja en esta terminal; mantÃ©n npm start abierto para ver renovaciones.');
      }
      return;
    } catch { await new Promise((resolve) => setTimeout(resolve, 1500)); }
  }
  if (!stopping) console.error('WPPConnect no quedó listo en 90 segundos; revisa el error del servidor.');
}

run().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
