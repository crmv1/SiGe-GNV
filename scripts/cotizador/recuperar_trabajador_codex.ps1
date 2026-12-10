$ErrorActionPreference='Stop'
$repo='C:\Users\camii\Music\Proyecto'
$data=Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$pythonw=Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
$task=Get-ScheduledTask -TaskName SIGE-GNV-Codex-Validacion-Local
$trigger=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Hours 3)
$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 4) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $task.TaskName -Action $task.Actions -Principal $task.Principal -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $task.TaskName
Get-ScheduledTaskInfo -TaskName $task.TaskName | Format-List LastTaskResult,LastRunTime,NextRunTime
Get-CimInstance Win32_Process | Where-Object {$_.Name -match '^python' -and $_.CommandLine -match 'mision_validacion_codex.py|panel_local.py'} | Select-Object ProcessId,ParentProcessId,CommandLine | Format-List
