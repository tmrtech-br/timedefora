param([Parameter(Mandatory)][string]$TdfDirectory)
$ErrorActionPreference = 'Stop'
$script = Join-Path $TdfDirectory 'Iniciar-Tudo.ps1'
if (!(Test-Path -LiteralPath $script -PathType Leaf)) { throw 'Script de inicio ausente.' }
Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', "`"$script`"") | Out-Null
