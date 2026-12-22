# Shared by both launchers. Never log command lines or dependency output here.
function Test-ApiSupervisorActive {
    param([string]$Name = 'Global\Timedefora.Api.8000')
    $mutex = [Threading.Mutex]::new($false, $Name)
    $owned = $false
    try {
        try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
        return (-not $owned)
    } finally {
        if ($owned) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

function Test-ApiPortBusy {
    param([int]$Port)
    return @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object Port -eq $Port).Count -gt 0
}

function Write-ApiSupervisorEvent {
    param([string]$Directory, [string]$Event, [string]$Reason, [int]$ChildId = 0,
        [Nullable[long]]$ExitCode = $null, [long]$MaxBytes = 1048576)
    try {
        # Local to this function: catch cmdlet errors as well as IO exceptions.
        $ErrorActionPreference = 'Stop'
        [IO.Directory]::CreateDirectory($Directory) | Out-Null
        $path = Join-Path $Directory "supervisor-$PID.jsonl"
        # One writer per PID, three bounded archives. Keep JSON free of exception messages.
        if ((Test-Path -LiteralPath $path) -and (Get-Item -LiteralPath $path).Length -ge $MaxBytes) {
            for ($i = 3; $i -ge 1; $i--) {
                $source = if ($i -eq 1) { $path } else { "$path.$($i - 1)" }
                if (Test-Path -LiteralPath $source) { Move-Item -LiteralPath $source -Destination "$path.$i" -Force }
            }
        }
        $hex = if ($null -eq $ExitCode) { $null } else {
            '0x{0:X8}' -f ([long]$ExitCode -band 4294967295L)
        }
        $row = [ordered]@{ utc = [DateTime]::UtcNow.ToString('o'); event = $Event;
            supervisor_pid = $PID; api_pid = $ChildId; parent_pid = $PID;
            exit_decimal = $ExitCode; exit_hex = $hex; reason = $Reason }
        [IO.File]::AppendAllText($path, (($row | ConvertTo-Json -Compress) + [Environment]::NewLine),
            [Text.UTF8Encoding]::new($false))
    } catch {
        # Event delivery is best-effort. Never recurse, retry, or log exception text.
    }
}

function Get-AlertEmail {
    param([string]$Path)
    # Opcional: nunca interrompe a partida. Sem valor, a API avisa o superadmin mais antigo. Nao loga o conteudo.
    try {
        $value = "$(Get-Content -LiteralPath $Path -Raw -ErrorAction Stop)".Trim()
        if ($value -match '^[^@\s<>,;"]+@[^@\s<>,;"]+\.[^@\s<>,;"]+$') { return $value }
        Write-Warning 'alert-email.txt vazio ou invalido; aviso de cota vai para o superadmin.'
    } catch {
        Write-Warning 'alert-email.txt ausente ou ilegivel; aviso de cota vai para o superadmin.'
    }
    return $null
}

function Invoke-ApiSupervisor {
    param([scriptblock]$Initialize, [scriptblock]$StartChild, [switch]$Watch,
        [int]$ReplaceProcessId, [int]$Port = 8000,
        [string]$MutexName = 'Global\Timedefora.Api.8000',
        [string]$LogDirectory = (Join-Path $PSScriptRoot 'logs'),
        [string]$StateDirectory = (Join-Path $PSScriptRoot 'supervisor-state'),
        [double]$RecoverySeconds = 5, [double]$ConflictSeconds = 60,
        [double]$ReplacementTimeoutSeconds = 30)
    # Acquire before initialization, migrations status, secrets or child startup.
    $mutex = [Threading.Mutex]::new($false, $MutexName)
    $owned = $false
    $child = $null
    $nonce = [Guid]::NewGuid().ToString('N')
    $statePath = Join-Path $StateDirectory 'owner.json'
    $requestPath = $null
    try {
        try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
        if (-not $owned -and $ReplaceProcessId) {
            # Fail closed on stale/missing state. Only the current owner may stop its child.
            $state = Get-Content -LiteralPath $statePath -Raw -ErrorAction Stop | ConvertFrom-Json
            if ($state.api_pid -ne $ReplaceProcessId -or -not $state.child_ticks) {
                throw 'Substituicao recusada: processo nao pertence ao vigia atual.'
            }
            $requestPath = Join-Path $StateDirectory "$($state.nonce).replace.json"
            $request = @{ api_pid = $ReplaceProcessId; child_ticks = $state.child_ticks }
            $temp = Join-Path $StateDirectory "$nonce.tmp"
            [IO.File]::WriteAllText($temp, ($request | ConvertTo-Json -Compress))
            Move-Item -LiteralPath $temp -Destination $requestPath -Force
            try { $owned = $mutex.WaitOne([TimeSpan]::FromSeconds($ReplacementTimeoutSeconds)) }
            catch [Threading.AbandonedMutexException] { $owned = $true }
            if (-not $owned) { throw 'Substituicao nao confirmada pelo vigia atual.' }
        }
        if (-not $owned) {
            Write-Host 'Vigia da API ja ativo; nenhuma inicializacao executada.'
            return
        }
        if ($ReplaceProcessId -and (Test-ApiPortBusy $Port)) {
            # An unmanaged/orphan listener must never be killed by a candidate.
            throw 'Substituicao recusada: listener ainda presente; intervencao coordenada necessaria.'
        }
        [IO.Directory]::CreateDirectory($StateDirectory) | Out-Null
        $ownRequest = Join-Path $StateDirectory "$nonce.replace.json"
        $state = @{ nonce = $nonce; supervisor_pid = $PID; api_pid = 0; child_ticks = 0 }
        [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Compress))
        . $Initialize | Out-Host
        do {
            if (Test-ApiPortBusy $Port) {
                Write-ApiSupervisorEvent $LogDirectory 'conflict' 'bind_occupied'
                Write-Host 'Conflito de porta; nenhum processo sera encerrado.'
                if (-not $Watch) { return }
                Start-Sleep -Milliseconds ([int]($ConflictSeconds * 1000))
                continue
            }
            $child = . $StartChild
            if ($child -isnot [Diagnostics.Process]) { throw 'Inicializador nao retornou um processo.' }
            # Retain the OS handle before exit (Start-Process on Windows PowerShell 5.1
            # can otherwise lose ExitCode when a short-lived child disappears).
            $null = $child.Handle
            $state.api_pid = $child.Id
            $state.child_ticks = $child.StartTime.ToUniversalTime().Ticks
            [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Compress))
            Write-ApiSupervisorEvent $LogDirectory 'api_start' 'launch' $child.Id
            $replacing = $false
            while (-not $child.WaitForExit(200)) {
                if (Test-Path -LiteralPath $ownRequest) {
                    $request = Get-Content -LiteralPath $ownRequest -Raw | ConvertFrom-Json
                    Remove-Item -LiteralPath $ownRequest -Force
                    if ($request.api_pid -eq $child.Id -and $request.child_ticks -eq $state.child_ticks) {
                        # This Process instance is the owner's own child, not a PID lookup.
                        $replacing = $true
                        $child.Kill()
                        $child.WaitForExit()
                    }
                }
            }
            $code = $child.ExitCode
            $reason = if ($replacing) { 'replacement' } elseif ($code -eq 0) { 'normal_exit' }
                elseif ($code -eq 3 -and (Test-ApiPortBusy $Port)) { 'bind_occupied' }
                elseif ($code -eq 3) { 'startup_failure' } else { 'unexpected_exit' }
            Write-ApiSupervisorEvent $LogDirectory 'api_exit' $reason $child.Id $code
            $child.Dispose()
            $child = $null
            $state.api_pid = 0; $state.child_ticks = 0
            [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Compress))
            if ($replacing -or -not $Watch) { return }
            # Only a confirmed listener conflict justifies the longer delay.
            $delay = if ($reason -eq 'bind_occupied') { $ConflictSeconds } else { $RecoverySeconds }
            # Keep ownership through the entire recovery wait.
            Start-Sleep -Milliseconds ([int]($delay * 1000))
        } while ($Watch)
    } finally {
        if ($owned) {
            try {
                # Never leave a managed child running after an orderly supervisor failure.
                if ($child) {
                    if (-not $child.HasExited) {
                        $child.Kill(); $child.WaitForExit()
                        Write-ApiSupervisorEvent $LogDirectory 'api_exit' 'supervisor_stop' $child.Id $child.ExitCode
                    }
                    $child.Dispose()
                }
                if (Test-Path -LiteralPath $statePath) { Remove-Item -LiteralPath $statePath -Force }
                if ($ownRequest -and (Test-Path -LiteralPath $ownRequest)) { Remove-Item -LiteralPath $ownRequest -Force }
            } finally {
                $mutex.ReleaseMutex()
            }
        }
        $mutex.Dispose()
        if ($requestPath -and (Test-Path -LiteralPath $requestPath)) { Remove-Item -LiteralPath $requestPath -Force }
    }
}
