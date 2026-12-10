$ErrorActionPreference = 'Stop'
$repo = 'C:\Users\camii\Music\Proyecto'
$dataset = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$state = Join-Path $dataset 'mision-codex-20261202'
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
$pythonw = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
$cli = 'C:\Users\camii\.codex\packages\standalone\releases\0.172.0-x86_64-pc-windows-msvc\bin\codex.exe'
$mission = Join-Path $repo 'scripts\cotizador\mision_validacion_codex.py'
Set-Location -LiteralPath $repo
# Solo el trabajador anterior de Codex con la asignación sustituida.
Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^python' -and $_.CommandLine -match 'scripts/cotizador/validacion_masiva_10.py' -and $_.CommandLine -match 'validacion-cinco-20261202' } | ForEach-Object { Stop-Process -Id $_.ProcessId }
& $python -B $mission init
if ($LASTEXITCODE -ne 0) { throw 'Falló baseline; no se programan trabajadores.' }
$existing = Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Reanudacion'
Export-ScheduledTask -TaskName $existing.TaskName | Set-Content -LiteralPath (Join-Path $state 'tarea-anterior.xml') -Encoding UTF8
$arguments = '-B "' + $repo + '\scripts\cotizador\supervisor_nocturno_codex.py" --cli "' + $cli + '" --state "' + $dataset + '\supervisor-codex" --hours 0.82 --max-turns 20 --watch-evidence --until "2026-12-02T22:30:00-04:00"'
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $repo
$resumeAt = [DateTimeOffset]::Parse('2026-12-02T21:41:00-04:00').LocalDateTime
$reportAt = [DateTimeOffset]::Parse('2026-12-02T22:30:00-04:00').LocalDateTime
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $existing.TaskName -Action $action -Trigger (New-ScheduledTaskTrigger -Once -At $resumeAt) -Principal $existing.Principal -Settings $settings -Force | Out-Null
$reportAction = New-ScheduledTaskAction -Execute $pythonw -Argument ('-B "' + $mission + '" report') -WorkingDirectory $repo
Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Informe-2230' -Action $reportAction -Trigger (New-ScheduledTaskTrigger -Once -At $reportAt) -Principal $existing.Principal -Settings $settings -Force | Out-Null
$workerAction = New-ScheduledTaskAction -Execute $pythonw -Argument ('-B "' + $mission + '" worker') -WorkingDirectory $repo
Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Validacion-Local' -Action $workerAction -Trigger (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1)) -Principal $existing.Principal -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 4)) -Force | Out-Null
Start-ScheduledTask -TaskName 'SIGE-GNV-Codex-Validacion-Local'
$verification = foreach ($taskName in @('SIGE-GNV-Codex-Reanudacion','SIGE-GNV-Codex-Informe-2230','SIGE-GNV-Codex-Validacion-Local')) {
    $task = Get-ScheduledTask -TaskName $taskName
    $info = Get-ScheduledTaskInfo -TaskName $taskName
    [pscustomobject]@{Nombre=$taskName;Estado=[string]$task.State;Habilitada=$task.Settings.Enabled;Siguiente=$info.NextRunTime.ToString('o');Resultado=$info.LastTaskResult;Accion=$task.Actions;Usuario=$task.Principal.UserId;Nivel=$task.Principal.RunLevel;Instancias=$task.Settings.MultipleInstances}
}
$verification | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $state 'tareas-verificadas.json') -Encoding UTF8
$verification | Format-List
& $cli --version
& $python -B (Join-Path $repo 'scripts\cotizador\cuota_codex.py') --cli $cli --salida (Join-Path $state 'cuota-real.json')
