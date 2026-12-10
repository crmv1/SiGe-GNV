# Rechequeo final de solo lectura para la defensa; no inicia servicios ni DB.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$verify = Join-Path $repo 'VERIFICAR_SIGE_GNV.ps1'
$docs = Join-Path $repo 'docs\defensa-final-20261208'
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'
if (-not (Test-Path -LiteralPath $verify)) { throw 'No existe VERIFICAR_SIGE_GNV.ps1.' }
$status = (& $verify 2>&1 | Out-String).Trim()
if (-not $status) { throw 'El verificador no produjo estado.' }
$block = @"

## Rechequeo automático de cierre — $stamp

Solo lectura; no se reinició ni modificó ningún servicio/base. Resultado de `VERIFICAR_SIGE_GNV.ps1`:

````text
$status
````

"@
Add-Content -LiteralPath (Join-Path $docs 'PROGRESO_NOCTURNO.md') -Value $block -Encoding UTF8
Add-Content -LiteralPath (Join-Path $docs 'EVIDENCIAS_DE_PRUEBAS.md') -Value $block -Encoding UTF8
Add-Content -LiteralPath (Join-Path $docs 'INFORME_FINAL.md') -Value $block -Encoding UTF8
Add-Content -LiteralPath (Join-Path $env:LOCALAPPDATA 'SIGE-GNV-Dataset\validacion-codex.log') `
  -Value ("[$stamp] Cierre automático solo lectura completado; evidencia en docs/defensa-final-20261208; sin secretos.") -Encoding UTF8
Write-Output "Rechequeo escrito en informe final: $stamp"
