param([Parameter(Mandatory)][string]$TdfDirectory)
$ErrorActionPreference = 'Stop'
$script = Join-Path $TdfDirectory 'Iniciar-Tudo.ps1'
if (!(Test-Path -LiteralPath $script -PathType Leaf)) { throw 'Script de inicio ausente.' }
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if (Get-ScheduledTask -TaskName 'Time de Fora - Iniciar' -ErrorAction SilentlyContinue) {
    throw 'Tarefa existente: substituicao automatica recusada.'
}
$encoded = [Console]::In.ReadLine()
if (!$encoded) { throw 'Credencial ausente.' }
$password = $null
try {
    $password = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
    if (!$password) { throw 'Credencial ausente.' }
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
    $triggers = @(New-ScheduledTaskTrigger -AtStartup; New-ScheduledTaskTrigger -AtLogOn -User $identity)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    $settings.Priority = 4
    Register-ScheduledTask -TaskName 'Time de Fora - Iniciar' -Action $action -Trigger $triggers -Settings $settings -User $identity -Password $password -Description 'Inicia o Time de Fora no boot e no logon.' | Out-Null
} finally {
    $password = $null
    $encoded = $null
}
