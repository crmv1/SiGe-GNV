<#
Arranca un stack paralelo, local y aislado para las pruebas de defensa.
Usa la copia MariaDB SIGE-GNV-Web-Local (3317), backend 3101 y web 5174.
No detiene ni modifica los servicios habituales 3100/5173, v10 ni MariaDB 3306.
No aplica migraciones ni crea/cambia usuarios.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Web-Local'
$dbConfig = Join-Path $data 'db\my.ini'
$dbPassword = Join-Path $data 'db-password.local'
$maria = 'C:\Program Files\MariaDB 13.0\bin\mariadbd.exe'
$node = (Get-Command node.exe -ErrorAction Stop).Source
$logDir = Join-Path $data 'defensa-paralela'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

foreach ($required in @($dbConfig, $dbPassword, $maria, (Join-Path $root 'src\server.js'),
    (Join-Path $root 'frontend\node_modules\vite\bin\vite.js'))) {
  if (-not (Test-Path -LiteralPath $required)) { throw "Falta el archivo requerido: $required" }
}

function Get-Listener([int]$Port) {
  Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
    Select-Object -First 1
}

if (-not (Get-Listener 3317)) {
  $mariaLog = Join-Path $data 'mariadb.log'
  $argsDb = '--defaults-file="{0}" --port=3317 --bind-address=127.0.0.1 --log-error="{1}"' -f $dbConfig, $mariaLog
  Start-Process -FilePath $maria -ArgumentList $argsDb -WorkingDirectory $data -WindowStyle Hidden | Out-Null
  for ($i = 0; $i -lt 25 -and -not (Get-Listener 3317); $i++) { Start-Sleep -Seconds 1 }
  if (-not (Get-Listener 3317)) { throw 'MariaDB aislada 3317 no inició; revisa mariadb.log.' }
}

$apiListener = Get-Listener 3101
if (-not $apiListener) {
  $apiLog = Join-Path $logDir 'api.log'
  $apiScript = Join-Path $logDir 'start-api.ps1'
  @"
`$ErrorActionPreference = 'Stop'
`$env:DB_HOST = '127.0.0.1'
`$env:DB_PORT = '3317'
`$env:DB_NAME = 'gnv_taller'
`$env:DB_USER = 'gnv'
`$env:DB_PASSWORD = (Get-Content -LiteralPath '$dbPassword' -Raw).Trim()
`$env:DB_SSL = 'false'
`$env:PORT = '3101'
`$env:API_BIND_HOST = '127.0.0.1'
`$env:CORS_ORIGINS = 'http://127.0.0.1:5174,http://localhost:5174'
`$env:SIGE_VEHICLE_INFERENCE_URL = 'http://127.0.0.1:3188'
Set-Location -LiteralPath '$root'
& '$node' 'src/server.js' *>> '$apiLog'
"@ | Set-Content -LiteralPath $apiScript -Encoding UTF8
  Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $apiScript) `
    -WorkingDirectory $root -WindowStyle Hidden | Out-Null
  for ($i = 0; $i -lt 25 -and -not (Get-Listener 3101); $i++) { Start-Sleep -Seconds 1 }
}
if (-not (Get-Listener 3101)) { throw 'API de prueba no abrió 3101; revisa defensa-paralela\api.log.' }
$health = Invoke-WebRequest 'http://127.0.0.1:3101/api/health' -UseBasicParsing -TimeoutSec 5
$healthBody = $health.Content | ConvertFrom-Json
if ($health.StatusCode -ne 200 -or $health.Headers['X-DB-Puerto'] -ne '3317' -or $healthBody.database -ne 'connected') {
  throw 'Guard detenido: API paralela no confirmó conexión a DB aislada 3317.'
}

$webListener = Get-Listener 5174
if (-not $webListener) {
  $webLog = Join-Path $logDir 'web.log'
  $webScript = Join-Path $logDir 'start-web.ps1'
  @"
`$ErrorActionPreference = 'Stop'
`$env:VITE_API_URL = 'http://127.0.0.1:3101'
Set-Location -LiteralPath '$(Join-Path $root 'frontend')'
& '$node' 'node_modules/vite/bin/vite.js' '--host' '127.0.0.1' '--port' '5174' '--strictPort' *>> '$webLog'
"@ | Set-Content -LiteralPath $webScript -Encoding UTF8
  Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $webScript) `
    -WorkingDirectory (Join-Path $root 'frontend') -WindowStyle Hidden | Out-Null
  for ($i = 0; $i -lt 25 -and -not (Get-Listener 5174); $i++) { Start-Sleep -Seconds 1 }
}
if (-not (Get-Listener 5174)) { throw 'Web paralela no abrió 5174; revisa defensa-paralela\web.log.' }
$web = Invoke-WebRequest 'http://127.0.0.1:5174' -UseBasicParsing -TimeoutSec 5
if ($web.StatusCode -ne 200) { throw 'Web paralela no respondió HTTP 200.' }

$apiPid = (Get-Listener 3101).OwningProcess
$webPid = (Get-Listener 5174).OwningProcess
Write-Output "Pruebas locales: http://127.0.0.1:5174"
Write-Output "API: http://127.0.0.1:3101 (DB aislada 3317, PID $apiPid)"
Write-Output "Web: 5174 (PID $webPid). v10 esperado en 3188; 3306/3307/3100/5173 no se modifican."
