param([string]$Root, [string]$Python, [int]$Port, [string]$Mode = 'bind',
    [double]$Lifetime = 30, [switch]$Watch, [int]$ReplaceProcessId,
    [double]$Recovery = 3, [double]$Conflict = 3, [double]$InitializeDelay = 0,
    [double]$StartDelay = 0)
$ErrorActionPreference = 'Stop'
if ($Port -eq 8000) { throw 'Production port forbidden in tests.' }
. (Join-Path $PSScriptRoot '../Api-Supervisor.ps1')
Invoke-ApiSupervisor -Port $Port -MutexName "Local\Timedefora.Test.$([IO.Path]::GetFileName($Root))" `
    -StateDirectory (Join-Path $Root 'state') -LogDirectory (Join-Path $Root 'logs') `
    -RecoverySeconds $Recovery -ConflictSeconds $Conflict -ReplacementTimeoutSeconds 5 `
    -Watch:$Watch -ReplaceProcessId $ReplaceProcessId -Initialize {
        [IO.File]::AppendAllText((Join-Path $Root 'initialized'), "$PID`n")
        if ($InitializeDelay) { Start-Sleep -Milliseconds ([int]($InitializeDelay * 1000)) }
    } -StartChild {
        [IO.File]::WriteAllText((Join-Path $Root 'starting'), 'starting')
        if ($StartDelay) { Start-Sleep -Milliseconds ([int]($StartDelay * 1000)) }
        $fixture = Start-Process -FilePath $Python -ArgumentList "`"$(Join-Path $PSScriptRoot 'child.py')`"", $Port, $Mode, $Lifetime -NoNewWindow -PassThru
        # Independent fixture inventory: cleanup also works when event logging fails.
        [IO.File]::AppendAllText((Join-Path $Root 'fixture-pids'), "$($fixture.Id)`n")
        $fixture
    }
