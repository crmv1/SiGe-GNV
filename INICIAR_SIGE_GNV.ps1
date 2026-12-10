# SIGE-GNV VC GAS: arranque idempotente de la pila local para defensa.
# No inicia ni modifica las bases 3306/3307. El API/web previstos son
# 3101/5174 contra la copia local de desarrollo 3317.
# Compatible con Windows PowerShell 5.1.
[CmdletBinding()]
param(
  [switch]$SinMovil,
  [switch]$IncluirWhatsApp
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$logDir = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset\defensa-final-20261208\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'inicio.log'
function Log([string]$Text) {
  $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text
  Write-Host $line
  Add-Content -LiteralPath $log -Value $line -Encoding UTF8
}
function Listener([int]$Port) {
  Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -First 1
}
function HttpOk([string]$Url) {
  try { (Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200 } catch { $false }
}

Log 'Inicio idempotente; no se detienen procesos ni se abren puertos de firewall.'
$coreHealthy = $false
if ((Listener 3317) -and (Listener 3101) -and (Listener 5174)) {
  try {
    $api = Invoke-WebRequest 'http://127.0.0.1:3101/api/health' -UseBasicParsing -TimeoutSec 5
    $body = $api.Content | ConvertFrom-Json
    $coreHealthy = ($api.StatusCode -eq 200 -and $api.Headers['X-DB-Puerto'] -eq '3317' -and $body.database -eq 'connected' -and (HttpOk 'http://127.0.0.1:5174'))
  } catch { $coreHealthy = $false }
}
if ($coreHealthy) {
  Log 'MariaDB 3317, API 3101 y web 5174 ya están activos y conectados. No se reinician.'
} else {
  $starter = Join-Path $root 'scripts\iniciar-cotizador-defensa-pruebas.ps1'
  if (-not (Test-Path -LiteralPath $starter)) { throw 'Falta scripts\iniciar-cotizador-defensa-pruebas.ps1.' }
  Log 'La pila local está incompleta; ejecuto su iniciador idempotente con secreto desde el almacén local.'
  & $starter
}

if (Listener 3188) {
  try { $vision = Invoke-RestMethod 'http://127.0.0.1:3188/health' -TimeoutSec 5; Log ("Inferencia local activa; etiquetas={0}; SHA={1}." -f $vision.labels.Count, $vision.model_sha256) }
  catch { Log 'El puerto de inferencia escucha, pero /health falló.' }
} else {
  try {
    $task = Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Inferencia-Local' -ErrorAction Stop
    if ($task.State -ne 'Running') { Start-ScheduledTask -TaskName $task.TaskName }
    Log 'Se solicitó a la tarea existente iniciar la inferencia; no se creó un trabajador duplicado.'
  } catch { Log 'Inferencia apagada y tarea existente no disponible; revisar manualmente.' }
}

if (Listener 11434) { Log 'Ollama ya está escuchando en 11434.' }
else {
  $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
  if (Test-Path -LiteralPath $ollama) {
    Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden | Out-Null
    Log 'Ollama iniciado en segundo plano.'
  } else { Log 'Ollama no está instalado en la ruta local conocida.' }
}

if (-not $SinMovil) {
  $mobileStarter = Join-Path $root 'INICIAR_MOVIL_LAN.ps1'
  if (Test-Path -LiteralPath $mobileStarter) {
    try { & $mobileStarter; Log 'API móvil local verificada contra DB 3317 y Metro LAN verificado en 8082.' }
    catch { Log ('No se inició el modo móvil LAN: {0}' -f $_.Exception.Message) }
  } else { Log 'Falta INICIAR_MOVIL_LAN.ps1; se conservó Expo existente sin cambios.' }
}

if (Listener 21465) {
  try { $wpp=Invoke-RestMethod 'http://127.0.0.1:21465/api/gnv-taller/status' -TimeoutSec 5; Log ("WPPConnect activo; estado={0}; cola={1}; Ollama disponible={2}." -f $wpp.state,$wpp.queueLength,$wpp.ollamaActivo) }
  catch { Log 'WPPConnect escucha, pero su endpoint de estado no respondió.' }
} elseif ($IncluirWhatsApp) {
  Log 'No se inicia automáticamente WPPConnect porque su cola puede enviar mensajes reales. Inícielo manualmente solo tras confirmar QR y destinatarios de prueba.'
} else {
  Log 'WPPConnect apagado; no se inicia para evitar procesar o enviar mensajes sin supervisión.'
}

$ports = 3317,3101,3103,5174,3188,11434,8081,8082,21465
foreach ($port in $ports) {
  $l = Listener $port
  Log ("Puerto {0}: {1}" -f $port, $(if ($l) { "ACTIVO PID $($l.OwningProcess)" } else { 'apagado' }))
}
Log 'Web para defensa: http://127.0.0.1:5174'
Log 'Fin; no se detuvo ningún proceso existente.'
