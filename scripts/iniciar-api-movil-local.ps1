[CmdletBinding()]
param([string]$BindAddress)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Web-Local'
$passwordFile = Join-Path $data 'db-password.local'
$port = 3103
$node = (Get-Command node.exe -ErrorAction Stop).Source
$api = Join-Path $root 'src\server.js'
$logDir = Join-Path $data 'defensa-paralela'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

if (-not $BindAddress) {
  $route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
    Sort-Object RouteMetric | Select-Object -First 1
  if ($route) {
    $ip = Get-NetIPAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 `
      -ErrorAction SilentlyContinue | Where-Object {$_.AddressState -eq 'Preferred'} |
      Select-Object -First 1
    if ($ip) { $BindAddress = $ip.IPAddress }
  }
}
if (-not $BindAddress) { throw 'No se encontró una IPv4 local para el backend móvil.' }
if (-not (Test-Path -LiteralPath $passwordFile) -or -not (Test-Path -LiteralPath $api)) {
  throw 'Falta la clave local de DB o el backend SIGE-GNV.'
}

$listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue |
  Select-Object -First 1
if ($listener) {
  try {
    $h = Invoke-WebRequest "http://${BindAddress}:$port/api/health" -UseBasicParsing -TimeoutSec 5
    if ($h.StatusCode -ne 200 -or $h.Headers['X-DB-Puerto'] -ne '3317' -or
        ($h.Content | ConvertFrom-Json).database -ne 'connected') {
      throw 'El listener existente no confirma MariaDB 3317.'
    }
    Write-Output "API móvil ya activa en ${BindAddress}:$port, DB 3317. No se reinició."
    exit 0
  } catch { throw "El puerto 3103 ya está ocupado y no corresponde al backend móvil de DB 3317; no se cambió." }
}

$launch = Join-Path $logDir 'start-api-mobile.ps1'
$apiLog = Join-Path $logDir 'api-mobile.log'
@"
`$ErrorActionPreference = 'Stop'
`$env:DB_HOST = '127.0.0.1'
`$env:DB_PORT = '3317'
`$env:DB_NAME = 'gnv_taller'
`$env:DB_USER = 'gnv'
`$env:DB_PASSWORD = (Get-Content -LiteralPath '$passwordFile' -Raw).Trim()
`$env:DB_SSL = 'false'
`$env:PORT = '$port'
`$env:API_BIND_HOST = '$BindAddress'
`$env:CORS_ORIGINS = 'http://127.0.0.1:5174,http://localhost:5174'
`$env:SIGE_VEHICLE_INFERENCE_URL = 'http://127.0.0.1:3188'
Set-Location -LiteralPath '$root'
& '$node' '$api' *>> '$apiLog'
"@ | Set-Content -LiteralPath $launch -Encoding UTF8

Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',$launch) `
  -WorkingDirectory $root -WindowStyle Hidden | Out-Null
$deadline = (Get-Date).AddSeconds(25)
do {
  Start-Sleep -Milliseconds 500
  $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue |
    Select-Object -First 1
} while (-not $listener -and (Get-Date) -lt $deadline)
if (-not $listener) { throw 'La API móvil no abrió el puerto 3103; revisa el log local.' }
$health = Invoke-WebRequest "http://${BindAddress}:$port/api/health" -UseBasicParsing -TimeoutSec 8
if ($health.StatusCode -ne 200 -or $health.Headers['X-DB-Puerto'] -ne '3317' -or
    ($health.Content | ConvertFrom-Json).database -ne 'connected') {
  throw 'API móvil no confirmó conexión al backend de DB 3317.'
}
Write-Output "API móvil: http://${BindAddress}:$port (misma base web, MariaDB 3317)."
