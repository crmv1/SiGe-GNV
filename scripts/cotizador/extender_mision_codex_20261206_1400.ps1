$ErrorActionPreference = 'Stop'
$repo = 'C:\Users\camii\Music\Proyecto'
$dataset = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$state = Join-Path $dataset 'dataset-mision-10-20261206'
$config = Join-Path $dataset 'validacion-cinco-20261205\mision.json'
$pythonw = Join-Path $dataset 'entornos\cu126\Scripts\pythonw.exe'
$end = [DateTimeOffset]::Parse('2026-12-06T14:00:00-04:00')
$models = @('Toyota Corolla','Hyundai Accent','Toyota RAV4','Suzuki Swift','Suzuki Alto',
    'Toyota Hiace','Mazda Familia','Nissan Sunny','Toyota Vitz','Suzuki Carry')
if (-not (Test-Path -LiteralPath $pythonw)) { throw "No existe el pythonw CUDA: $pythonw" }

$backupDir = Join-Path $state 'extensiones-backup'
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$cfg = Get-Content -LiteralPath $config -Raw | ConvertFrom-Json
$cfg | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $backupDir "mision-$stamp.json") -Encoding UTF8
$cfg.fin = $end.ToString("yyyy-MM-dd'T'HH:mm:sszzz")
$cfg.vehiculos = $models
$tmp = $config + '.tmp'
$cfg | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $tmp -Encoding UTF8
Move-Item -LiteralPath $tmp -Destination $config -Force

$resumeName = 'SIGE-GNV-Codex-Reanudacion'
$workerName = 'SIGE-GNV-Codex-Validacion-Local'
$resume = Get-ScheduledTask -TaskName $resumeName -ErrorAction Stop
$worker = Get-ScheduledTask -TaskName $workerName -ErrorAction Stop
foreach ($task in @($resume,$worker)) {
    Export-ScheduledTask -TaskName $task.TaskName | Set-Content -LiteralPath (Join-Path $backupDir ($task.TaskName + '-' + $stamp + '.xml')) -Encoding UTF8
}

# Preserve the existing 15-minute cadence and task identity. The current run is
# allowed to finish; the next trigger starts from the expanded config.
$first = (Get-ScheduledTaskInfo -TaskName $workerName).NextRunTime
if ($first -le [DateTime]::Now) { $first = [DateTime]::Now.AddMinutes(1) }
$repetition = New-ScheduledTaskTrigger -Once -At $first -RepetitionInterval (New-TimeSpan -Minutes 15) `
    -RepetitionDuration ($end.LocalDateTime - $first)
$args = $resume.Actions[0].Arguments -replace '--until\s+"[^"]+"', '--until "2026-12-06T14:00:00-04:00"'
if ($args -notmatch '--until\s+') { $args += ' --until "2026-12-06T14:00:00-04:00"' }
$resumeAction = New-ScheduledTaskAction -Execute $resume.Actions[0].Execute -Argument $args `
    -WorkingDirectory $resume.Actions[0].WorkingDirectory
Set-ScheduledTask -TaskName $resumeName -Action $resumeAction -Trigger $repetition -ErrorAction Stop | Out-Null
Set-ScheduledTask -TaskName $workerName -Trigger $repetition -ErrorAction Stop | Out-Null

# Keep the original 08:30 and 09:00 tasks. Each new checkpoint writes a unique file.
$principal = (Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Informe-0900').Principal
$reportSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 1)
$wrapper = Join-Path $repo 'scripts\cotizador\informe_mision_configurable.py'
foreach ($item in @(
    @{Hora='1100';At='2026-12-06T11:00:00-04:00';Provisional=$true},
    @{Hora='1300';At='2026-12-06T13:00:00-04:00';Provisional=$true},
    @{Hora='1400';At='2026-12-06T14:00:00-04:00';Provisional=$false}
)) {
    $taskName = 'SIGE-GNV-Codex-Informe-' + $item.Hora
    $report = Join-Path $repo ('docs\cotizador-dataset\INFORME-CODEX-2026-12-06-' + $item.Hora + '.md')
    $arguments = '-B "' + $wrapper + '" --config "' + $config + '" --informe "' + $report + '"'
    if ($item.Provisional) { $arguments += ' --provisional' }
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $repo
    $at = [DateTimeOffset]::Parse($item.At).LocalDateTime
    $trigger = New-ScheduledTaskTrigger -Once -At $at
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Export-ScheduledTask -TaskName $taskName | Set-Content -LiteralPath (Join-Path $backupDir ($taskName + '-' + $stamp + '.xml')) -Encoding UTF8
        Set-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $reportSettings -ErrorAction Stop | Out-Null
    } else {
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
            -Settings $reportSettings -ErrorAction Stop | Out-Null
    }
}

$quotaScript = Join-Path $repo 'scripts\cotizador\reprogramar_cuota_nocturna.ps1'
$quotaText = Get-Content -LiteralPath $quotaScript -Raw
if ($quotaText -notmatch '2026-12-06T14:00:00-04:00') {
    $quotaText = $quotaText.Replace('2026-12-06T09:00:00-04:00','2026-12-06T14:00:00-04:00')
    Set-Content -LiteralPath $quotaScript -Value $quotaText -Encoding UTF8
}

$names = @($workerName,$resumeName,'SIGE-GNV-Codex-Informe-0830','SIGE-GNV-Codex-Informe-0900',
    'SIGE-GNV-Codex-Informe-1100','SIGE-GNV-Codex-Informe-1300','SIGE-GNV-Codex-Informe-1400',
    'SIGE-GNV-Kilo-Worker','SIGE-GNV-OpenCode-Descargas')
$verified = foreach ($name in $names) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction Stop
    $info = Get-ScheduledTaskInfo -TaskName $name
    [pscustomobject]@{Task=$name;State=[string]$task.State;Enabled=$task.Settings.Enabled;
        Next=$info.NextRunTime;Result=$info.LastTaskResult;Action=(($task.Actions | ForEach-Object {$_.Arguments}) -join ' | ')}
}
$verified | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $state 'extension-1400-verificacion.json') -Encoding UTF8
$event = @{fecha=(Get-Date).ToString('o');agente='codex';evento='mision_extendida_hasta_1400';modelos=$models;tareas=$verified;backup=$backupDir} |
    ConvertTo-Json -Depth 8 -Compress
Add-Content -LiteralPath (Join-Path $dataset 'validacion-codex.log') -Value $event -Encoding UTF8
$verified | Format-Table -AutoSize
