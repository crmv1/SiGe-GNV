# Supervisor ligero de Kilo: mantiene vivo validacion_kilo.py --continuo.
# Solo CPU. No toca procesos de Codex ni el supervisor compartido.
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$python = Join-Path $env:LOCALAPPDATA 'Programs/Python/Python312/python.exe'
$script = Join-Path $PSScriptRoot 'validacion_kilo.py'
$salida = Join-Path $root 'validacion-kilo-salida'
$log = Join-Path $root 'supervisor-kilo.log'
if (!(Test-Path -LiteralPath $root)) { exit 1 }

function Log($msg) {
  Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) $msg"
}

while ($true) {
  try {
    $running = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
      Where-Object { $_.CommandLine -like '*validacion_kilo.py*' }
    if (-not $running) {
      Start-Process -WindowStyle Hidden -FilePath $python `
        -ArgumentList @('-B', ('"{0}"' -f $script), ('"{0}"' -f $root), ('"{0}"' -f $salida), '--continuo') `
        -WorkingDirectory $PSScriptRoot
      Log 'validador iniciado por supervisor'
    }
  } catch {
    Log "supervisor error: $($_.Exception.Message)"
  }
  Start-Sleep -Seconds 120
}