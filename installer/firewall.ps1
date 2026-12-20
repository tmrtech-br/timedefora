param([Parameter(Mandatory)][string]$Program)
# Somente entrada UDP (midia WebRTC) e somente em rede Privada. O HTTP do agente fica em 127.0.0.1.
$ErrorActionPreference = 'Stop'
if (!(Test-Path -LiteralPath $Program -PathType Leaf)) { throw 'Interpretador ausente.' }
Get-NetFirewallRule -DisplayName 'Time de Fora - Python*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'Time de Fora - Python (UDP)' -Direction Inbound -Action Allow -Protocol UDP -Program $Program -Profile Private | Out-Null
