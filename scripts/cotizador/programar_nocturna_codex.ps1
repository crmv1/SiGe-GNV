$ErrorActionPreference='Stop'
$repo='C:\Users\camii\Music\Proyecto'
$state=Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset\nocturna-codex-20261204'
$node='C:\Program Files\nodejs\node.exe'
$pythonw=Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
$end=[DateTimeOffset]::Parse('2026-12-04T08:00:00-04:00').LocalDateTime
try {
    $existing=Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Reanudacion' -ErrorAction Stop
    $workerTask=Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Validacion-Local' -ErrorAction Stop
    Export-ScheduledTask -TaskName $existing.TaskName | Set-Content (Join-Path $state 'backup-reanudacion.xml') -Encoding UTF8
    Export-ScheduledTask -TaskName $workerTask.TaskName | Set-Content (Join-Path $state 'backup-validacion.xml') -Encoding UTF8
    $settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
    $first=(Get-Date).AddMinutes(2)
    if($first -ge $end){throw 'Plazo vencido; no se programa reanudacion.'}
    $trigger=New-ScheduledTaskTrigger -Once -At $first -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration ($end-$first)
    $resume=New-ScheduledTaskAction -Execute $pythonw -Argument ('-B "'+$repo+'\scripts\cotizador\supervisor_nocturno_codex.py" --cli "C:\Users\camii\.codex\packages\standalone\releases\0.173.0-x86_64-pc-windows-msvc\bin\codex.exe" --state "'+$env:LOCALAPPDATA+'\SIGE-GNV-Dataset\supervisor-codex-nocturna-20261204" --hours 20 --max-turns 60 --watch-evidence --until "2026-12-04T08:00:00-04:00"') -WorkingDirectory $repo
    Register-ScheduledTask -TaskName $existing.TaskName -Action $resume -Trigger $trigger -Principal $existing.Principal -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 16)) -Force | Out-Null
    $report=New-ScheduledTaskAction -Execute $pythonw -Argument ('-B "'+$repo+'\scripts\cotizador\informe_nocturno_codex.py"') -WorkingDirectory $repo
    Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Informe-0800' -Action $report -Trigger (New-ScheduledTaskTrigger -Once -At $end) -Principal $existing.Principal -Settings $settings -Force | Out-Null
    $long=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 16) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    $worker=New-ScheduledTaskAction -Execute $pythonw -Argument ('-B "'+$repo+'\scripts\cotizador\nocturna_productiva_codex.py"') -WorkingDirectory $repo
    Register-ScheduledTask -TaskName $workerTask.TaskName -Action $worker -Trigger (New-ScheduledTaskTrigger -Once -At $first) -Principal $workerTask.Principal -Settings $long -Force | Out-Null
    $supervisor=New-ScheduledTaskAction -Execute $node -Argument ('"'+$repo+'\scripts\cotizador\nocturna_codex_supervisor.cjs"') -WorkingDirectory $repo
    Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Supervisor-Local' -Action $supervisor -Trigger (New-ScheduledTaskTrigger -Once -At $first) -Principal $workerTask.Principal -Settings $long -Force | Out-Null
    Start-ScheduledTask -TaskName $workerTask.TaskName
    Start-ScheduledTask -TaskName 'SIGE-GNV-Codex-Supervisor-Local'
    $result=foreach($name in @($existing.TaskName,$workerTask.TaskName,'SIGE-GNV-Codex-Supervisor-Local','SIGE-GNV-Codex-Informe-0800')){
        $task=Get-ScheduledTask -TaskName $name
        $info=Get-ScheduledTaskInfo -TaskName $name
        [pscustomobject]@{nombre=$name;estado=[string]$task.State;siguiente=$info.NextRunTime.ToString('o');resultado=$info.LastTaskResult}
    }
    $result | ConvertTo-Json | Set-Content (Join-Path $state 'tareas-actuales.json') -Encoding UTF8
    $result
} catch {
    [pscustomobject]@{fecha=(Get-Date).ToString('o');configuradas=$false;error=$_.Exception.Message;alternativa='controlador Node local; no sobrevive necesariamente a cierre o reinicio'} | ConvertTo-Json | Set-Content (Join-Path $state 'tareas-bloqueadas.json') -Encoding UTF8
    Write-Output ('Tareas no configuradas: '+$_.Exception.Message)
    exit 1
}
