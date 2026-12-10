$ErrorActionPreference = 'Stop'
$repo = 'C:\Users\camii\Music\Proyecto'
$dataset = Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset'
$state = Join-Path $dataset 'validacion-cinco-20261205'
$config = Join-Path $state 'mision.json'
$python = Join-Path $dataset 'entornos\cu126\Scripts\python.exe'
$pythonw = Join-Path $dataset 'entornos\cu126\Scripts\pythonw.exe'
$end = [DateTimeOffset]::Parse('2026-12-06T14:00:00-04:00')
$now = [DateTimeOffset]::Now
if ($now -ge $end) { throw 'La misión ya venció; no se programa una tarea pasada.' }
if (-not (Test-Path -LiteralPath $python)) { throw "No está el intérprete CUDA: $python" }
if (-not (Test-Path -LiteralPath $pythonw)) { throw "No está pythonw en el entorno CUDA: $pythonw" }

# Fail before registering anything if this user's environment cannot start.
& $python -c "import sys,torch,torchvision,psutil; assert torch.cuda.is_available(); torch.ones(1,device='cuda'); print(sys.executable, torch.cuda.get_device_name(0), torch.__version__)"
if ($LASTEXITCODE -ne 0) { throw 'La prueba del entorno CUDA falló; no se instalan paquetes automáticamente.' }

$env:SIGE_GNV_MISION_CONFIG = $config
$mission = Get-Content -LiteralPath $config -Raw | ConvertFrom-Json
$mission.fin = $end.ToString("yyyy-MM-dd'T'HH:mm:sszzz")
$mission.vehiculos = @('Toyota Corolla','Hyundai Accent','Toyota RAV4','Suzuki Swift','Suzuki Alto',
    'Toyota Hiace','Mazda Familia','Nissan Sunny','Toyota Vitz','Suzuki Carry')
$missionTemp = $config + '.tmp'
$mission | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $missionTemp -Encoding UTF8
Move-Item -LiteralPath $missionTemp -Destination $config -Force
& $python -B (Join-Path $repo 'scripts\cotizador\informe_mision_configurable.py') --config $config --provisional
if ($LASTEXITCODE -ne 0) { throw 'No se pudo guardar el baseline SHA; no se programan trabajadores.' }

# Retire only the obsolete Codex report triggers after saving their task XML.
$taskBackups = Join-Path $state 'tareas-obsoletas'
New-Item -ItemType Directory -Path $taskBackups -Force | Out-Null
foreach ($oldName in @('SIGE-GNV-Codex-Informe-0800','SIGE-GNV-Codex-Informe-2230')) {
    $oldTask = Get-ScheduledTask -TaskName $oldName -ErrorAction SilentlyContinue
    if ($oldTask) {
        Export-ScheduledTask -TaskName $oldName | Set-Content `
            -LiteralPath (Join-Path $taskBackups ($oldName + '.xml')) -Encoding UTF8
        Unregister-ScheduledTask -TaskName $oldName -Confirm:$false
    }
}

$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 16) `
    -RestartCount 6 -RestartInterval (New-TimeSpan -Minutes 1)
$first = [DateTimeOffset]::Now.AddMinutes(1).LocalDateTime
$repetition = New-ScheduledTaskTrigger -Once -At $first `
    -RepetitionInterval (New-TimeSpan -Minutes 15) `
    -RepetitionDuration ($end.LocalDateTime - $first)
$workerAction = New-ScheduledTaskAction -Execute $pythonw `
    -Argument ('-B "' + $repo + '\scripts\cotizador\supervisor_validacion_codex.py"') `
    -WorkingDirectory $repo
Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Validacion-Local' `
    -Action $workerAction -Trigger $repetition -Principal $principal -Settings $settings -Force | Out-Null

$reportWrapper = Join-Path $repo 'scripts\cotizador\informe_mision_configurable.py'
$reportAction = New-ScheduledTaskAction -Execute $pythonw `
    -Argument ('-B "' + $reportWrapper + '" --config "' + $config + '"') `
    -WorkingDirectory $repo
$reportSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
$interim = [DateTimeOffset]::Parse('2026-12-06T08:30:00-04:00').LocalDateTime
if ($interim -gt [DateTimeOffset]::Now.LocalDateTime -and $interim -lt $end.LocalDateTime) {
    $interimAction = New-ScheduledTaskAction -Execute $pythonw `
        -Argument ('-B "' + $reportWrapper + '" --config "' + $config + '" --provisional') `
        -WorkingDirectory $repo
    Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Informe-0830' `
        -Action $interimAction `
        -Trigger (New-ScheduledTaskTrigger -Once -At $interim) `
        -Principal $principal -Settings $reportSettings -Force | Out-Null
}
$finalAction = New-ScheduledTaskAction -Execute $pythonw `
    -Argument ('-B "' + $reportWrapper + '" --config "' + $config + '"') `
    -WorkingDirectory $repo
Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Informe-0900' `
    -Action $finalAction -Trigger (New-ScheduledTaskTrigger -Once -At $end.LocalDateTime) `
    -Principal $principal -Settings $reportSettings -Force | Out-Null

# Codex CLI sessions are allowed to recover only assigned vehicles and skip every SHA
# already present in identidad_revision. Quota waits reschedule this task to the real
# reset, or five hours later when reset time is unavailable, with the mission cutoff.
$resumeState = Join-Path $dataset 'supervisor-codex-nocturna-20261206'
New-Item -ItemType Directory -Path $resumeState -Force | Out-Null
$releaseRoot = Join-Path $env:USERPROFILE '.codex\packages\standalone\releases'
$cli = Get-ChildItem -LiteralPath $releaseRoot -Filter codex.exe -File -Recurse -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
$quotaTask = 'no_instalado'
if ($cli) {
    $cliPath = $cli.FullName
    $arguments = '-B "' + $repo + '\scripts\cotizador\supervisor_nocturno_codex.py" --cli "' + $cliPath +
        '" --state "' + $resumeState + '" --hours 15 --max-turns 120 --watch-evidence --until "2026-12-06T14:00:00-04:00"'
    $resumeAction = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $repo
    Register-ScheduledTask -TaskName 'SIGE-GNV-Codex-Reanudacion' -Action $resumeAction `
        -Trigger $repetition -Principal $principal -Settings $settings -Force | Out-Null
    $quotaTask = 'programado; el supervisor consulta el límite real y reintenta tras el reset o +5h'
} else {
    @{fecha=(Get-Date).ToString('o');estado='CLI_no_encontrado';siguiente='No se programa reanudación de Codex sin una ruta ejecutable.'} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $state 'reanudacion-cuota.json') -Encoding UTF8
}

Start-ScheduledTask -TaskName 'SIGE-GNV-Codex-Validacion-Local'
if ($cli) { Start-ScheduledTask -TaskName 'SIGE-GNV-Codex-Reanudacion' }
$names = @('SIGE-GNV-Codex-Validacion-Local','SIGE-GNV-Codex-Informe-0900')
if ($interim -gt [DateTimeOffset]::Now.LocalDateTime -and $interim -lt $end.LocalDateTime) {
    $names += 'SIGE-GNV-Codex-Informe-0830'
}
if ($cli) { $names += 'SIGE-GNV-Codex-Reanudacion' }
$verified = foreach ($name in $names) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction Stop
    $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction Stop
    [pscustomobject]@{Nombre=$name;Estado=[string]$task.State;Habilitada=$task.Settings.Enabled;
        Proxima=$info.NextRunTime.ToString('o');Resultado=$info.LastTaskResult;
        Usuario=$task.Principal.UserId;Nivel=$task.Principal.RunLevel;Instancias=$task.Settings.MultipleInstances}
}
$verified | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $state 'tareas-verificadas.json') -Encoding UTF8
@{fecha=(Get-Date).ToString('o');quota=$quotaTask;tareas=$verified} |
    ConvertTo-Json -Depth 7 | Set-Content -LiteralPath (Join-Path $state 'tareas-actuales.json') -Encoding UTF8
$verified | Format-Table -AutoSize
