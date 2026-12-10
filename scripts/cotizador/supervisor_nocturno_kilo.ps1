# Supervisor nocturno ligero de Kilo (CPU). Mantiene validador vivo y reconstruye
# identidad/elegibles/progreso cada 15 min; recuperacion documental cada ~2 h.
$ErrorActionPreference = 'SilentlyContinue'
$root = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$py   = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
$cot  = 'C:\Users\camii\Music\Proyecto\scripts\cotizador'
$pd   = 'C:\Users\camii\Music\Proyecto\docs\cotizador-dataset'
$log  = Join-Path $root 'supervisor-kilo.log'
function Log($m) { Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) $m" }

$i = 0
while ($true) {
  $i++
  $os = Get-CimInstance Win32_OperatingSystem
  $freeGB = [math]::Round($os.FreePhysicalMemory/1MB, 2)
  if ($freeGB -lt 2) {
    Log "nocturno: RAM libre $freeGB GB (<2), omito tick para no competir con Codex"
    Start-Sleep -Seconds 900
    continue
  }
  $w = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*validacion_kilo.py*' }
  if (-not $w) {
    if ($freeGB -lt 3) {
      Log "nocturno: no inicio validador (RAM $freeGB GB < 3)"
    } else {
      Start-Process -WindowStyle Hidden -FilePath $py -ArgumentList @('-B', "$cot\validacion_kilo.py", $root, "$root\validacion-kilo-salida", '--continuo') -WorkingDirectory $cot
      Log "nocturno: validador iniciado (no estaba vivo)"
    }
  }
  if ($freeGB -lt 3) { Start-Sleep -Seconds 900; continue }
  & $py -B "$cot\identidad_dataset.py" $root *> $null
  & $py -B "$cot\progreso.py" $pd "$root\consolidado.csv" --particiones "$root\particiones.json" --fichas "$root\fichas.json" --decisiones "$pd\decisiones-visuales.csv" --panel "$root\decisiones.sqlite" --experimentos "$root\experimentos" *> $null
  & $py -c "import revision_masiva as rm; from pathlib import Path; rm.remember_eligible(Path(r'$root'), {})" *> $null
  if ($i % 8 -eq 0) {
    & $py -B "$cot\recuperar_documentos_kilo.py" $root *> $null
    Log "nocturno: recuperacion documental (cada ~2h)"
  }
  $j = Get-Content -LiteralPath "$root\elegibles-panel.json" -Raw | ConvertFrom-Json
  $c = $j.elegibles | Group-Object { $_.modelo } | Where-Object { $_.Name -in 'Toyota Vitz','Mazda Familia','Toyota Hiace','Suzuki Alto' }
  Log ("nocturno tick $i elegibles: " + (($c | ForEach-Object { "$($_.Name)=$($_.Count)" }) -join ', '))
  Start-Sleep -Seconds 900
}