$ErrorActionPreference = 'Stop'
$repo = 'C:\Users\camii\Music\Proyecto'
$dataset = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$state = Join-Path $dataset 'dataset-mision-10-20261207'
$cfgPath = Join-Path $dataset 'validacion-cinco-20261205\mision.json'
$pythonw = Join-Path $dataset 'entornos\cu126\Scripts\pythonw.exe'
$python = Join-Path $dataset 'entornos\cu126\Scripts\python.exe'
$end = [DateTimeOffset]::Parse('2026-12-07T08:00:00-04:00')
if ([DateTimeOffset]::Now -ge $end) { throw 'La misión ya venció.' }
if (-not (Test-Path -LiteralPath $python)) { throw "No existe el runtime local: $python" }
$backup = Join-Path $state ('tareas-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $backup -Force | Out-Null
$taskNames = @('SIGE-GNV-Codex-Validacion-Local','SIGE-GNV-Codex-Reanudacion',
 'SIGE-GNV-Codex-Informe-1100','SIGE-GNV-Codex-Informe-1300','SIGE-GNV-Codex-Informe-1400')
foreach ($name in $taskNames) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction Stop
    Export-ScheduledTask -TaskName $name | Set-Content -LiteralPath (Join-Path $backup ($name + '.xml')) -Encoding UTF8
}
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = (Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Validacion-Local').Principal
$workerSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 13) `
    -RestartCount 4 -RestartInterval (New-TimeSpan -Minutes 1)
$first = [DateTime]::Now.AddMinutes(2)
$repeat = New-ScheduledTaskTrigger -Once -At $first `
    -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration ($end.LocalDateTime - $first)
$worker = Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Validacion-Local'
Set-ScheduledTask -TaskName $worker.TaskName -Trigger $repeat -Settings $workerSettings | Out-Null
$resume = Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Reanudacion'
$resumeArgs = $resume.Actions[0].Arguments -replace '--until\s+"[^"]+"', '--until "2026-12-07T08:00:00-04:00"'
if ($resumeArgs -notmatch '--until\s+') { $resumeArgs += ' --until "2026-12-07T08:00:00-04:00"' }
$resumeAction = New-ScheduledTaskAction -Execute $resume.Actions[0].Execute -Argument $resumeArgs `
    -WorkingDirectory $repo
Set-ScheduledTask -TaskName $resume.TaskName -Action $resumeAction -Trigger $repeat -Settings $workerSettings | Out-Null
$reportSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 75) `
    -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 2)
$wrapper = Join-Path $repo 'scripts\cotizador\informe_mision_configurable.py'
$reports = @(
    @{Name='SIGE-GNV-Codex-Informe-1100'; At='2026-12-06T22:00:00-04:00'; File='INFORME-CODEX-2026-12-06-2200.md'; Provisional=$true},
    @{Name='SIGE-GNV-Codex-Informe-1300'; At='2026-12-07T02:00:00-04:00'; File='INFORME-CODEX-2026-12-07-0200.md'; Provisional=$true},
    @{Name='SIGE-GNV-Codex-Informe-1400'; At='2026-12-07T08:00:00-04:00'; File='INFORME-CODEX-2026-12-07-0800.md'; Provisional=$false}
)
foreach ($item in $reports) {
    $existing = Get-ScheduledTask -TaskName $item.Name -ErrorAction Stop
    $report = Join-Path $repo ('docs\cotizador-dataset\' + $item.File)
    $args = '-B "' + $wrapper + '" --config "' + $cfgPath + '" --informe "' + $report + '"'
    if ($item.Provisional) { $args += ' --provisional' }
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument $args -WorkingDirectory $repo
    $trigger = New-ScheduledTaskTrigger -Once -At ([DateTimeOffset]::Parse($item.At).LocalDateTime)
    Set-ScheduledTask -TaskName $item.Name -Action $action -Trigger $trigger -Settings $reportSettings | Out-Null
}
$trainTaskName = 'SIGE-GNV-Codex-Entrenamiento-Nocturno'
$trainScript = Join-Path $repo 'scripts\cotizador\ejecutar_entrenamiento_nocturno.py'
$trainAction = New-ScheduledTaskAction -Execute $python -Argument ('-B "' + $trainScript + '" --config "' + $cfgPath + '"') -WorkingDirectory $repo
$trainTrigger = New-ScheduledTaskTrigger -Once -At ([DateTime]::Now.AddMinutes(1)) `
    -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration ($end.LocalDateTime - [DateTime]::Now.AddMinutes(1))
$trainSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 13) `
    -RestartCount 4 -RestartInterval (New-TimeSpan -Minutes 2)
if (Get-ScheduledTask -TaskName $trainTaskName -ErrorAction SilentlyContinue) {
    Export-ScheduledTask -TaskName $trainTaskName | Set-Content -LiteralPath (Join-Path $backup ($trainTaskName + '.xml')) -Encoding UTF8
    Set-ScheduledTask -TaskName $trainTaskName -Action $trainAction -Trigger $trainTrigger -Settings $trainSettings | Out-Null
} else {
    Register-ScheduledTask -TaskName $trainTaskName -Action $trainAction -Trigger $trainTrigger `
        -Principal $principal -Settings $trainSettings -ErrorAction Stop | Out-Null
}
$quota = Join-Path $repo 'scripts\cotizador\reprogramar_cuota_nocturna.ps1'
$quotaText = Get-Content -LiteralPath $quota -Raw
$quotaText = $quotaText.Replace('2026-12-06T14:00:00-04:00','2026-12-07T08:00:00-04:00')
Set-Content -LiteralPath $quota -Value $quotaText -Encoding UTF8
$verification = foreach ($name in ($taskNames + @($trainTaskName,'SIGE-GNV-Kilo-Worker','SIGE-GNV-OpenCode-Descargas'))) {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction Stop
    $i = Get-ScheduledTaskInfo -TaskName $name
    [pscustomobject]@{Task=$name;State=[string]$t.State;Enabled=$t.Settings.Enabled;Next=$i.NextRunTime;Last=$i.LastRunTime;Result=$i.LastTaskResult;Action=$t.Actions[0].Execute+' '+$t.Actions[0].Arguments}
}
$verification | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $state 'tareas-20261207.json') -Encoding UTF8
$verification | Format-Table -AutoSize
Write-Output "Backup tareas: $backup"
