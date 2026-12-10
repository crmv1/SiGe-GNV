param([Parameter(Mandatory=$true)][long]$Epoch)
$ErrorActionPreference='Stop'
$end=[DateTimeOffset]::Parse('2026-12-07T08:00:00-04:00')
$at=[DateTimeOffset]::FromUnixTimeMilliseconds($Epoch)
$task=Get-ScheduledTask -TaskName 'SIGE-GNV-Codex-Reanudacion' -ErrorAction Stop
if($at -ge $end){Disable-ScheduledTask -TaskName $task.TaskName | Out-Null; Write-Output 'Sin reanudacion dentro del plazo';exit 0}
if($at -lt [DateTimeOffset]::Now){$at=[DateTimeOffset]::Now.AddMinutes(1)}
$first=$at.LocalDateTime
$trigger=New-ScheduledTaskTrigger -Once -At $first -RepetitionInterval (New-TimeSpan -Minutes 15) -RepetitionDuration ($end.LocalDateTime-$first)
Set-ScheduledTask -TaskName $task.TaskName -Trigger $trigger -ErrorAction Stop | Out-Null
Enable-ScheduledTask -TaskName $task.TaskName | Out-Null
Get-ScheduledTaskInfo -TaskName $task.TaskName | Select-Object NextRunTime

