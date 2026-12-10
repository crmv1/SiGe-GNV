# Supervisor ligero Kilo (CPU, RAM-aware). Trabaja en lotes pequenos con RAM baja
# y reactiva validacion pesada solo cuando hay >3 GB libres. No toca Codex/OpenCode.
$ErrorActionPreference = 'SilentlyContinue'
$root = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$py   = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
$cot  = 'C:\Users\camii\Music\Proyecto\scripts\cotizador'
$pd   = 'C:\Users\camii\Music\Proyecto\docs\cotizador-dataset'
$log  = Join-Path $root 'supervisor-ligero-kilo.log'
function Log($m) { Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) $m" }

$START = 3.5
$STOP  = 2.5
$up = 0; $down = 0; $heavy = $false
$i = 0
while ($true) {
  $i++
  $os = Get-CimInstance Win32_OperatingSystem
  $freeGB = [math]::Round($os.FreePhysicalMemory/1MB, 2)
  $w = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*validacion_kilo.py*' }
  if ($w -and -not $heavy) { $heavy = $true }
  if ($freeGB -ge $START) { $up++; $down = 0 }
  elseif ($freeGB -le $STOP) { $down++; $up = 0 }
  else { $up = 0; $down = 0 }
  if (-not $heavy -and $up -ge 3) {
    Start-Process -WindowStyle Hidden -FilePath $py -ArgumentList @('-B', "$cot\validacion_kilo.py", $root, "$root\validacion-kilo-salida", '--continuo') -WorkingDirectory $cot
    $heavy = $true; $up = 0
    Log "ligero: validador pesado INICIADO (RAM $freeGB GB sostenida >= $START)"
  } elseif ($heavy -and $down -ge 2) {
    $w | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    $heavy = $false; $down = 0
    Log "ligero: validador pesado DETENIDO (RAM $freeGB GB sostenida <= $STOP)"
  }
  if (-not $heavy -and $freeGB -ge 1.5 -and $i % 3 -eq 0) {
    & $py -B "C:\Users\camii\AppData\Local\Temp\kilo\make_handoff2.py" *> $null
    Log "ligero: entrega incremental refrescada"
  }
  Log ("ligero tick $i RAM=$freeGB GB heavy=$heavy up=$up down=$down")
  Start-Sleep -Seconds 300
}