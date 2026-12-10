# Only permit the local mobile API and Expo Metro from the local subnet on
# Windows' Private network profile. This does not expose MariaDB or Public Wi-Fi.
$ErrorActionPreference = 'Stop'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  throw 'Abre PowerShell como administrador y ejecuta este archivo. No se cambió el firewall.'
}
foreach ($port in @(3103,8082)) {
  $name = "SIGE-GNV defensa LAN TCP $port"
  if (-not (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Protocol TCP `
      -LocalPort $port -RemoteAddress LocalSubnet -Profile Private | Out-Null
  }
}
Write-Output 'Reglas limitadas a perfil Private y subred local para TCP 3103 y 8082. MariaDB sigue solo en loopback.'
