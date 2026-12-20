# Runs the real Restart-* functions while the child listing returns a stale row: a PID that now belongs to
# another process. That process must survive. Used by test_restart.py.
param([string]$Root, [ValidateSet('api', 'agente')][string]$Target, [int]$Victim, [int]$TargetId,
    [string]$AgentModule, [int]$AgentPort, [int]$ApiPort, [string]$ApiMutexName)
$ErrorActionPreference = 'Stop'
if ($ApiPort -eq 8000 -or $AgentPort -eq 8765) { throw 'Production port forbidden in tests.' }
$here = $Root
. (Join-Path $Root 'Api-Supervisor.ps1')
# Only the functions of the watcher, not its loop.
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $Root 'Vigia-Reinicio.ps1'), [ref]$null, [ref]$null)
foreach ($function in $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false)) {
    . ([scriptblock]::Create($function.Extent.Text))
}
function Write-RestartLog($message) { Write-Output "LOG $message" | Out-Host }
function Start-TdfApi { return @{ Process = [pscustomobject]@{ Id = 0; HasExited = $true } } }
function Start-TdfAgent { return @{ Process = (Start-Process cmd.exe -ArgumentList '/c', 'ping -n 3 127.0.0.1 >nul' -WindowStyle Hidden -PassThru) } }
function Get-CimInstance {
    param([Parameter(Position = 0)]$ClassName, [string]$Filter)
    if ($Filter -match '^ParentProcessId=(\d+)$' -and [int]$Matches[1] -eq $TargetId) {
        CimCmdlets\Get-CimInstance $ClassName -Filter $Filter
        return [pscustomobject]@{ ProcessId = $Victim; ParentProcessId = $TargetId; Name = 'python.exe'
            CreationDate = (Get-Date); CommandLine = "python -m $AgentModule" }
    }
    CimCmdlets\Get-CimInstance $ClassName -Filter $Filter
}
if ($Target -eq 'api') {
    New-Item -ItemType Directory -Force (Join-Path $Root 'supervisor-state') | Out-Null
    @{ supervisor_pid = $TargetId; api_pid = 0; child_ticks = 0 } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $Root 'supervisor-state\owner.json')
    "RESULT $(Restart-Api)"
} else {
    "RESULT $(Restart-Agent)"
}
