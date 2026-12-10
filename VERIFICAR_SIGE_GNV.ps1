# Comprobación de solo lectura de SIGE-GNV. No inicia ni detiene servicios.
# Compatible con Windows PowerShell 5.1.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Continue'
$rows = New-Object System.Collections.Generic.List[object]
function Listener([int]$Port) {
  Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -First 1
}
function AddRow([string]$Name,[int]$Port,[string]$Url,[string]$State,[string]$Detail) {
  $l = Listener $Port
  $rows.Add([pscustomobject]@{Servicio=$Name;Estado=$State;Puerto=$Port;PID=$(if($l){$l.OwningProcess}else{''});URL=$Url;Detalle=$Detail})
}

foreach ($port in @(3306,3307)) {
  $l=Listener $port
  AddRow $(if($port -eq 3306){'MariaDB principal (no se consulta ni modifica)'}else{'MariaDB secundaria/de pruebas (no seleccionada por el cotizador)'}) $port "127.0.0.1:$port" $(if($l){'ESCUCHA'}else{'APAGADO'}) 'Solo estado del puerto.'
}
if (Listener 3322) {
  $l=Listener 3322
  AddRow 'MariaDB recuperada aislada (no activa)' 3322 '127.0.0.1:3322' 'ESCUCHA' ("PID {0}; candidata persistente separada, no conectada a web/móvil." -f $l.OwningProcess)
} else {
  AddRow 'MariaDB recuperada aislada (no activa)' 3322 '127.0.0.1:3322' 'APAGADO' 'La candidata no está ejecutándose; no afecta la base activa.'
}
if (Listener 3317) {
  try {
    $resp=Invoke-WebRequest 'http://127.0.0.1:3101/api/health' -UseBasicParsing -TimeoutSec 5
    $body=$resp.Content|ConvertFrom-Json
    $dbPort=$resp.Headers['X-DB-Puerto']
    $state=if($resp.StatusCode -eq 200 -and $body.database -eq 'connected' -and $dbPort -eq '3317'){'OK'}else{'ERROR'}
    AddRow 'MariaDB local cotizador' 3317 '127.0.0.1:3317' $state ("API confirma database={0}; puerto={1}." -f $body.database,$dbPort)
    AddRow 'API Node/Express' 3101 'http://127.0.0.1:3101/api/health' $state ("HTTP {0}; DB {1}." -f $resp.StatusCode,$dbPort)
  } catch { AddRow 'MariaDB/API local' 3101 'http://127.0.0.1:3101/api/health' 'ERROR' $_.Exception.Message }
} else {
  AddRow 'MariaDB local cotizador' 3317 '127.0.0.1:3317' 'APAGADO' 'La instancia no escucha.'
  AddRow 'API Node/Express' 3101 'http://127.0.0.1:3101/api/health' $(if(Listener 3101){'ERROR'}else{'APAGADO'}) 'No se pudo confirmar que esté conectada a la base 3317.'
}
try { $w=Invoke-WebRequest 'http://127.0.0.1:5174' -UseBasicParsing -TimeoutSec 5; AddRow 'Frontend React/Vite' 5174 'http://127.0.0.1:5174' 'OK' ("HTTP {0}." -f $w.StatusCode) }
catch { AddRow 'Frontend React/Vite' 5174 'http://127.0.0.1:5174' 'APAGADO' $_.Exception.Message }
if (Listener 3188) {
  try { $v=Invoke-RestMethod 'http://127.0.0.1:3188/health' -TimeoutSec 5; AddRow 'Inferencia local' 3188 'http://127.0.0.1:3188/health' 'OK' ("ready={0}; SHA={1}; clases={2}." -f $v.ready,$v.model_sha256,$v.labels.Count) }
  catch { AddRow 'Inferencia local' 3188 'http://127.0.0.1:3188/health' 'ERROR' $_.Exception.Message }
} else { AddRow 'Inferencia local' 3188 'http://127.0.0.1:3188/health' 'APAGADO' 'Puerto cerrado.' }
if (Listener 11434) {
  try { $o=Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 5; AddRow 'Ollama' 11434 'http://127.0.0.1:11434/api/tags' 'OK' ("modelos instalados={0}." -f $o.models.Count) }
  catch { AddRow 'Ollama' 11434 'http://127.0.0.1:11434/api/tags' 'ERROR' $_.Exception.Message }
} else { AddRow 'Ollama' 11434 'http://127.0.0.1:11434/api/tags' 'APAGADO' 'Puerto cerrado.' }
foreach($item in @(@{Port=8081;Name='Expo/Metro heredado';Url='http://127.0.0.1:8081/status'},@{Port=8082;Name='Expo/Metro LAN móvil';Url='http://127.0.0.1:8082/status'},@{Port=21465;Name='WPPConnect';Url='http://127.0.0.1:21465'})) {
  $l=Listener $item.Port
  if($l -and $item.Port -in @(8081,8082)){
    try {$s=Invoke-WebRequest $item.Url -UseBasicParsing -TimeoutSec 5; AddRow $item.Name $item.Port $item.Url 'OK' 'Metro responde; prueba física pendiente.'}
    catch {AddRow $item.Name $item.Port $item.Url 'ERROR' $_.Exception.Message}
  } elseif($l -and $item.Port -eq 21465){
    try {$s=Invoke-RestMethod 'http://127.0.0.1:21465/api/gnv-taller/status' -TimeoutSec 5; AddRow $item.Name $item.Port $item.Url $s.state ("queue={0}; Ollama={1}; la prueba no envió mensajes." -f $s.queueLength,$s.ollamaActivo)}
    catch {AddRow $item.Name $item.Port $item.Url 'ERROR' $_.Exception.Message}
  } elseif($l){AddRow $item.Name $item.Port $item.Url 'ESCUCHA' 'El puerto está activo.'}
  else {AddRow $item.Name $item.Port $item.Url 'APAGADO' 'Puerto cerrado.'}
}
if(Listener 8768){AddRow 'Panel de progreso dataset' 8768 'http://127.0.0.1:8768/progreso' 'ESCUCHA' 'Puerto activo.'}
$mobileEnv=Join-Path $PSScriptRoot 'mobile\.env'
if(Test-Path -LiteralPath $mobileEnv){
  $mobileSetting=(Select-String -LiteralPath $mobileEnv -Pattern '^EXPO_PUBLIC_API_URL=' | Select-Object -First 1).Line
  $mobileUrl=$mobileSetting -replace '^EXPO_PUBLIC_API_URL=',''
  if($mobileUrl -match ':3103/api' -and (Listener 3103)){
    try {$mh=Invoke-WebRequest ($mobileUrl -replace '/api$','/api/health') -UseBasicParsing -TimeoutSec 5;$mp=$mh.Headers['X-DB-Puerto'];AddRow 'API móvil LAN' 3103 $mobileUrl $(if($mh.StatusCode -eq 200 -and $mp -eq '3317'){'OK'}else{'ERROR'}) ("HTTP {0}; MariaDB {1}; teléfono físico no probado." -f $mh.StatusCode,$mp)}
    catch {AddRow 'API móvil LAN' 3103 $mobileUrl 'ERROR' $_.Exception.Message}
  } elseif($mobileUrl -match ':3100/api'){
    AddRow 'API móvil LAN' 3103 $mobileUrl 'ERROR' 'mobile/.env aún apunta a API 3100; la web usa 3101/DB 3317.'
  } else { AddRow 'API móvil LAN' 3103 $mobileUrl $(if(Listener 3103){'ESCUCHA'}else{'APAGADO'}) 'Revisar host LAN y base de datos.' }
}
$rows | Format-Table -AutoSize -Wrap
Write-Host "`nURL web defensa: http://127.0.0.1:5174"
Write-Host 'La prueba en teléfono físico sigue pendiente; el firewall solo se configurará para perfil Private y subred local.'
