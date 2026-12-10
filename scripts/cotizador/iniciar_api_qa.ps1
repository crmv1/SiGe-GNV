$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$logs = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset\recovery-audit\qa-api'
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$log = Join-Path $logs 'api.log'
$node = (Get-Command node.exe -ErrorAction Stop).Source
$passwordFile = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Web-Local\db-password.local'
if (-not (Test-Path -LiteralPath $passwordFile)) { throw 'Falta el archivo local de acceso para la base QA.' }
if (Get-NetTCPConnection -LocalPort 3102 -State Listen -ErrorAction SilentlyContinue) {
  throw 'El puerto 3102 ya está ocupado; no se crea un segundo servidor QA.'
}
$api = Join-Path $repo 'src\server.js'
$code = "`$env:DB_HOST='localhost'; `$env:DB_PORT='3317'; `$env:DB_NAME='gnv_cotizador_qa_20261207'; `$env:DB_USER='gnv'; `$env:DB_PASSWORD=(Get-Content -LiteralPath '$passwordFile' -Raw).Trim(); `$env:DB_SSL='false'; `$env:PORT='3102'; `$env:API_BIND_HOST='127.0.0.1'; `$env:CORS_ORIGINS='http://127.0.0.1:5174'; Set-Location -LiteralPath '$repo'; & '$node' '$api' *>> '$log'"
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($code))
Start-Process powershell.exe -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded) -WindowStyle Hidden | Out-Null
for ($i = 0; $i -lt 20; $i++) {
  Start-Sleep -Milliseconds 500
  $listener = Get-NetTCPConnection -LocalPort 3102 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($listener) { break }
}
if (-not $listener) { Get-Content $log -Tail 30 -ErrorAction SilentlyContinue; throw 'API QA no abrió el puerto 3102.' }
$health = Invoke-WebRequest 'http://127.0.0.1:3102/api/health' -UseBasicParsing -TimeoutSec 5
if ($health.StatusCode -ne 200 -or $health.Headers['X-DB-Puerto'] -ne '3317') { throw 'API QA no confirmó su conexión local esperada.' }
Write-Output "API QA lista en 127.0.0.1:3102; PID $($listener.OwningProcess); base gnv_cotizador_qa_20261207."
