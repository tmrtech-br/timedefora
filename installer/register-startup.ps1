param([Parameter(Mandatory)][string]$TdfDirectory)
$ErrorActionPreference = 'Stop'
$script = Join-Path $TdfDirectory 'Iniciar-Tudo.ps1'
if (!(Test-Path -LiteralPath $script -PathType Leaf)) { throw 'Script de inicio ausente.' }
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'Time de Fora - Iniciar' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description 'Inicia o Time de Fora ao entrar no Windows.' -Force | Out-Null
