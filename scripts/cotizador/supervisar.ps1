$ErrorActionPreference = 'Stop'
$task = 'SIGE-GNV-Dataset'
$root = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
if (!(Test-Path -LiteralPath $root)) { exit 1 }
$statePath = Join-Path $root 'estado-ciclo.json'
$state = if (Test-Path -LiteralPath $statePath) { [IO.File]::ReadAllText($statePath) | ConvertFrom-Json }
$scheduled = Get-ScheduledTask -TaskName $task
$panel = Get-ScheduledTask -TaskName 'SIGE-GNV-Dataset-Panel' -ErrorAction SilentlyContinue
if ($panel.State -eq 'Ready') { Start-ScheduledTask -TaskName $panel.TaskName }
if (Test-Path -LiteralPath (Join-Path $root 'pausar-automatizacion')) { exit 0 }
$deep = Join-Path (Split-Path $PSScriptRoot -Parent) 'opencode/descargar_commons_deep.py'
$deepLog = Join-Path $root 'opencode-staging/commons-deep.log'
if ((Test-Path -LiteralPath $deepLog) -and (Test-Path -LiteralPath $deep)) {
  try {
    $last = Get-Content -LiteralPath $deepLog -Tail 1
    $idleMinutes = ((Get-Date) - (Get-Item -LiteralPath $deepLog).LastWriteTime).TotalMinutes
    if ($last -notmatch '\bFIN stats=' -and $idleMinutes -ge 15) {
      $writers = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -match 'descargar_commons_deep\.py' }
      $memory = (Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory
      $drive = Get-PSDrive -Name ([IO.Path]::GetPathRoot($root).Substring(0,1))
      if (!$writers -and $memory -ge 1572864 -and $drive.Free -ge 15GB) {
        $python = Join-Path $env:LOCALAPPDATA 'Programs/Python/Python312/python.exe'
        Start-Process -WindowStyle Hidden -FilePath $python -ArgumentList @('-B', ('"{0}"' -f $deep), '60') -WorkingDirectory (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent)
      }
    }
  } catch {
    Add-Content -LiteralPath (Join-Path $root 'supervisor-commons.log') -Value "$(Get-Date -Format o) Commons aplazado: $($_.Exception.Message)"
  }
}
$age = if ($state) { [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - $state.actualizado } else { 0 }
if ($scheduled.State -eq 'Running' -and $state -and $age -gt 420 -and $state.hijo) {
  $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($state.pid)"
  $child = Get-CimInstance Win32_Process -Filter "ProcessId=$($state.hijo)"
  if ($parent.CommandLine -like '*scripts\cotizador\ciclo.py*' -and $child.ParentProcessId -eq $parent.ProcessId -and $child.CommandLine -like '*scripts\cotizador\*.py*') {
    Stop-Process -Id $child.ProcessId
  }
}
$pending = $false
if ($scheduled.State -eq 'Ready' -and (!$state -or $state.etapa -eq 'terminado' -or $age -gt 420)) {
  $python = Join-Path $env:LOCALAPPDATA 'Programs/Python/Python312/python.exe'
  $pending = (& $python -B (Join-Path $PSScriptRoot 'cola_operativa.py') $root) -eq 'trabajo'
}
if ($scheduled.State -eq 'Ready' -and ($pending -or !$state -or ($age -gt 420 -and $state.etapa -notin @('terminado','sin manifiestos')))) {
  if ($state.hijo) {
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($state.pid)"
    $child = Get-CimInstance Win32_Process -Filter "ProcessId=$($state.hijo)"
    $created = if ($child) { ([DateTimeOffset]$child.CreationDate).ToUnixTimeSeconds() } else { 0 }
    if ($child -and !$parent -and $created -ge ($state.inicio - 2) -and $created -le ($state.actualizado + 30) -and $child.ParentProcessId -eq $state.pid -and $child.CommandLine -like '*scripts\cotizador\*.py*' -and $child.CommandLine.Contains($root)) {
      Stop-Process -Id $child.ProcessId
    }
  }
  Start-ScheduledTask -TaskName $task
}
