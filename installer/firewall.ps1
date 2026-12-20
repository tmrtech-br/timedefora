param([Parameter(Mandatory)][string]$Program)
# Entrada UDP/TCP do interpretador do agente (perfil Publico incluso): sem isso o video nao conecta.
$ErrorActionPreference = 'Stop'
if (!(Test-Path -LiteralPath $Program -PathType Leaf)) { throw 'Interpretador ausente.' }
foreach ($protocol in 'UDP', 'TCP') {
    $name = "Time de Fora - Python ($protocol)"
    Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Protocol $protocol -Program $Program -Profile Private, Public | Out-Null
}
