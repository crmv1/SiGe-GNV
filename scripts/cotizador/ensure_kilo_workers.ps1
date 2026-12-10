# Asegura validador y descarga Kilo vivos. Independiente de la sesion.
$ErrorActionPreference = 'SilentlyContinue'
$root = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
$cot = 'C:\Users\camii\Music\Proyecto\scripts\cotizador'
$salida = Join-Path $root 'validacion-kilo-salida'
$lote = Join-Path $root 'lotes-kilo-20261203'
$log = Join-Path $root 'supervisor-kilo.log'

$val = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*validacion_kilo.py*' }
if (-not $val) {
  Start-Process -WindowStyle Hidden -FilePath $py -ArgumentList @('-B', "$cot\validacion_kilo.py", $root, $salida, '--continuo') -WorkingDirectory $cot
  Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) ensure: validador iniciado"
}

$dl = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*openverse_flickr.py*lotes-kilo*' }
if (-not $dl) {
  Start-Process -WindowStyle Hidden -FilePath $py -ArgumentList @('-B', "$cot\openverse_flickr.py", $lote, '--modelos', 'Toyota Vitz', 'Suzuki Swift', 'Toyota Hiace', 'Suzuki Alto', 'Mazda Familia', '--barrido', '--continuo', '--prioridad', '--avance', 'C:\Users\camii\Music\Proyecto\docs\cotizador-dataset\progreso.json', '--conocidos', "$root\consolidado.csv") -WorkingDirectory $cot
  Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) ensure: descarga iniciada"
}