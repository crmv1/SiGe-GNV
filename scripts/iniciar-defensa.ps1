<#
Inicio local del cotizador para la defensa. Reutiliza servicios existentes y
arranca v10 estable por defecto. La opción -V11 inicia el candidato experimental
en CPU solo con memoria suficiente. Nunca toca MariaDB 3306.
#>
[CmdletBinding()]
param([switch]$V11)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$datasetRoot = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$state = Join-Path $datasetRoot 'dataset-mision-10-20261207'
$log = Join-Path $datasetRoot 'inicio-defensa.log'
$python = Join-Path $datasetRoot 'entornos\cu126\Scripts\python.exe'
$v11Script = Join-Path $root 'scripts\cotizador\servir_siglip_v11_experimental.py'
$v11Artifact = Join-Path $state 'siglip-seleccion-validacion-congelado-20261207\selected-model.pt'
$expectedV11Sha = 'a8ca4b9d5f783407e98c3f40541bd324e30325a1cef078fabed38ec8774b29db'
$expectedV10Sha = 'bba0fa2bf5308d540e9d5ab1a18196ff6fff5f73717dc77fa73c4c16c38da7db'

function Write-Status([string]$Message) {
  $line = "[$(Get-Date -Format o)] $Message"
  Write-Host $line
  Add-Content -LiteralPath $log -Value $line -Encoding UTF8
}

function Wait-Json([string]$Url, [int]$Seconds = 45) {
  $until = (Get-Date).AddSeconds($Seconds)
  do {
    try { return Invoke-RestMethod -Uri $Url -TimeoutSec 3 }
    catch { Start-Sleep -Seconds 2 }
  } while ((Get-Date) -lt $until)
  throw "No respondió el servicio: $Url"
}

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null
foreach ($file in @($python)) {
  if (-not (Test-Path -LiteralPath $file)) { throw "Falta archivo requerido: $file" }
}

# V11 usa su puerto propio. El supervisor existente sigue sirviendo v10 en 3188.
$env:USE_TF = '0'
$env:TRANSFORMERS_OFFLINE = '1'
$env:HF_HUB_OFFLINE = '1'
$port = 3189
$expectedSha = $expectedV11Sha
$modelName = 'v11 experimental'
if (-not $V11) {
  $port = 3188
  $expectedSha = $expectedV10Sha
  $modelName = 'v10 respaldo'
  $env:SIGE_VEHICLE_INFERENCE_URL = 'http://127.0.0.1:3188'
  $service = $null
  try { $service = Invoke-RestMethod 'http://127.0.0.1:3188/health' -TimeoutSec 3 } catch { }
  if (-not $service.ready) {
    $taskName = 'SIGE-GNV-Codex-Inferencia-Local'
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
    if ($task.State -ne 'Running') { Start-ScheduledTask -TaskName $taskName }
    $service = Wait-Json 'http://127.0.0.1:3188/health' 90
  }
} else {
  foreach ($file in @($v11Script, $v11Artifact)) {
    if (-not (Test-Path -LiteralPath $file)) { throw "Falta archivo requerido: $file" }
  }
  $env:SIGE_VEHICLE_INFERENCE_URL = 'http://127.0.0.1:3189'
  $service = $null
  try { $service = Invoke-RestMethod 'http://127.0.0.1:3189/health' -TimeoutSec 3 } catch { }
  if (-not $service.ready) {
    $owner = Get-NetTCPConnection -State Listen -LocalPort 3189 -ErrorAction SilentlyContinue
    if ($owner) { throw 'El puerto 3189 está ocupado por un servicio que no identifica v11.' }
    $ramFreeGiB = [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB, 2)
    if ($ramFreeGiB -lt 2.0) { throw "RAM libre $ramFreeGiB GiB; no se inicia otra carga v11. Ejecuta el script sin -V11 o libera memoria primero." }
    $stdout = Join-Path $state 'siglip-v11-startup.stdout.log'
    $stderr = Join-Path $state 'siglip-v11-startup.stderr.log'
    $arguments = @('-B', ('"' + $v11Script + '"'), '--port', '3189')
    $worker = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $root `
      -PassThru -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    Write-Status "Iniciando v11 experimental en CPU, PID $($worker.Id)."
    $service = Wait-Json 'http://127.0.0.1:3189/health' 180
  }
}
if (-not $service.ready -or $service.model_sha256 -ne $expectedSha) {
  throw "$modelName no pasó ready/SHA; no se iniciará la API apuntando a ese candidato. Esperado $expectedSha"
}
Write-Status "$modelName listo en el puerto $port; SHA $($service.model_sha256)."

$apiWasListening = [bool](Get-NetTCPConnection -State Listen -LocalPort 3100 -ErrorAction SilentlyContinue)
Write-Status 'Delegando en scripts/levantar-todo.ps1; el lanzador conserva los servicios que ya responden.'
& (Join-Path $root 'scripts\levantar-todo.ps1')

$api = Wait-Json 'http://127.0.0.1:3100/api/health'
$apiResponse = Invoke-WebRequest -Uri 'http://127.0.0.1:3100/api/health' -TimeoutSec 5 -UseBasicParsing
if ($api.status -ne 'ok' -or $api.database -ne 'connected' -or $apiResponse.Headers['X-DB-Puerto'] -ne '3307') {
  throw 'La API no confirmó la base aislada 3307.'
}
Write-Status 'API lista y conectada a DB aislada 3307.'

$v10 = $null
try { $v10 = Invoke-RestMethod 'http://127.0.0.1:3188/health' -TimeoutSec 3 } catch { }
if ($v10.ready -and $v10.model_sha256 -eq $expectedV10Sha) {
  Write-Status 'Respaldo v10 verificado en el puerto 3188.'
} else {
  Write-Status 'Respaldo v10 no está listo; se conserva el artefacto para restauración manual.'
}

try {
  $web = Invoke-WebRequest 'http://127.0.0.1:5173' -TimeoutSec 5 -UseBasicParsing
  if ($web.StatusCode -ne 200) { throw 'HTTP inesperado' }
} catch { throw 'La web no respondió correctamente en http://127.0.0.1:5173' }
Write-Status 'Web disponible en http://127.0.0.1:5173.'
if ($apiWasListening) {
  Write-Status "La API ya estaba ejecutándose antes de este arranque; no se reinició. Para aplicar $modelName, ejecuta después del reinicio del API o usa el script tras reiniciar Windows."
}
Write-Status 'Inicio comprobado; presupuesto referencial y confirmación del taller se mantienen en la app; no se tocó la base real 3306.'
Write-Host 'Cotizador: http://127.0.0.1:5173'
