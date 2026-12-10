[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$mobile = Join-Path $root 'mobile'
$envFile = Join-Path $mobile '.env'
$node = (Get-Command node.exe -ErrorAction Stop).Source
$expo = Join-Path $mobile 'node_modules\expo\bin\cli'
$logs = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset\logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

$route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
  Sort-Object RouteMetric | Select-Object -First 1
if (-not $route) { throw 'No hay ruta IPv4 local activa.' }
$ip = Get-NetIPAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 `
  -ErrorAction SilentlyContinue | Where-Object {$_.AddressState -eq 'Preferred'} |
  Select-Object -First 1
if (-not $ip) { throw 'No se encontró una IPv4 local activa.' }
$address = $ip.IPAddress

& (Join-Path $root 'scripts\iniciar-api-movil-local.ps1') -BindAddress $address
$apiUrl = "http://${address}:3103/api"
$lines = if (Test-Path -LiteralPath $envFile) { @(Get-Content -LiteralPath $envFile) } else { @() }
$new = @(); $found = $false
foreach ($line in $lines) {
  if ($line -match '^EXPO_PUBLIC_API_URL=') { $new += "EXPO_PUBLIC_API_URL=$apiUrl"; $found = $true }
  else { $new += $line }
}
if (-not $found) { $new += "EXPO_PUBLIC_API_URL=$apiUrl" }
$oldLine = $lines | Where-Object {$_ -match '^EXPO_PUBLIC_API_URL='} | Select-Object -First 1
if ($oldLine -ne "EXPO_PUBLIC_API_URL=$apiUrl") {
  $backup = Join-Path $env:LOCALAPPDATA ('SIGE-GNV-Dataset\backups\mobile-env-'+(Get-Date -Format 'yyyyMMdd-HHmmss')+'.env')
  New-Item -ItemType Directory -Force -Path (Split-Path $backup) | Out-Null
  if (Test-Path -LiteralPath $envFile) { Copy-Item -LiteralPath $envFile -Destination $backup }
  Set-Content -LiteralPath $envFile -Value $new -Encoding UTF8
}
if (-not (Test-Path -LiteralPath $expo)) { throw 'Faltan dependencias Expo locales en mobile/node_modules.' }

$port = 8082
$listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue |
  Select-Object -First 1
if (-not $listener) {
  $launcher = Join-Path $logs 'start-expo-mobile-lan.ps1'
  $expoLog = Join-Path $logs 'expo-mobile-lan.log'
  @"
`$env:EXPO_PUBLIC_API_URL = '$apiUrl'
`$env:EXPO_NO_TELEMETRY = '1'
Set-Location -LiteralPath '$mobile'
& '$node' '$expo' start --port $port --lan *>> '$expoLog'
"@ | Set-Content -LiteralPath $launcher -Encoding UTF8
  Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',$launcher) `
    -WorkingDirectory $mobile -WindowStyle Hidden | Out-Null
  $deadline = (Get-Date).AddSeconds(60)
  do { Start-Sleep -Seconds 1; $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Select-Object -First 1 } `
    while (-not $listener -and (Get-Date) -lt $deadline)
}
if (-not $listener) { throw 'Expo no abrió 8082; revisa el log local.' }
$status = Invoke-WebRequest 'http://127.0.0.1:8082/status' -UseBasicParsing -TimeoutSec 10
if ($status.StatusCode -ne 200) { throw 'Metro Expo no devolvió HTTP 200.' }
Write-Output "API móvil: $apiUrl (MariaDB 3317)."
Write-Output "Metro Expo LAN: exp://${address}:8082 - Expo Go debe estar en la misma Wi-Fi."
