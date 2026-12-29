param(
    [Parameter(Mandatory)][ValidateSet('agente', 'api', 'tunel')][string]$Servico,
    [Parameter(Mandatory)][ValidateSet('iniciar', 'parar', 'reiniciar')][string]$Acao,
    [ValidateRange(1, 65535)][int]$ApiPort = 8000
)
# Inicia, para ou reinicia um serviço do Time de Fora SEM abrir janela. Usado pelo painel (agent/painel).
# Mesma lógica de Iniciar-Tudo.ps1: segredos só dos arquivos DPAPI da pasta Timedefora; nada é impresso.
# Última linha impressa = mensagem para o usuário. Saída 0 = deu certo; 1 = falhou (mensagem em stderr).
$ErrorActionPreference = 'Stop'
$here = if ($env:PAINEL_HOME) { $env:PAINEL_HOME } else { Join-Path $env:LOCALAPPDATA 'Timedefora' }
$agentDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$backend = Join-Path (Split-Path $agentDir -Parent) 'backend'
$logs = Join-Path $here 'logs'

function Fail($msg) { [Console]::Error.WriteLine($msg); exit 1 }
function Read-Secret($name) {
    $path = Join-Path $here $name
    if (!(Test-Path -LiteralPath $path)) { return $null }
    $secure = (Get-Content -LiteralPath $path -Raw).Trim() | ConvertTo-SecureString
    return [System.Net.NetworkCredential]::new('', $secure).Password
}
function Get-Proc($nameLike, $cmdLike) {
    Get-CimInstance Win32_Process | Where-Object { $_.Name -like $nameLike -and ($null -eq $cmdLike -or $_.CommandLine -like $cmdLike) }
}
function Stop-All($procs) {
    $targets = [System.Collections.Generic.List[System.Diagnostics.Process]]::new()
    foreach ($p in @($procs)) {
        if (-not $p -or -not $p.ProcessId -or [int]$p.ProcessId -le 0 -or [int]$p.ProcessId -eq $PID) { continue }
        $proc = Get-Process -Id ([int]$p.ProcessId) -ErrorAction SilentlyContinue
        if (-not $proc) { continue }
        try {
            $null = $proc.Handle
            if ($proc.HasExited) { $proc.Dispose(); continue }
            if ($p.PSObject.Properties['CreationDate'] -and $null -ne $p.CreationDate) {
                $now = Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$p.ProcessId)" -ErrorAction SilentlyContinue
                if (-not $now -or $now.CreationDate -ne $p.CreationDate) { $proc.Dispose(); continue }
            }
            try { $proc.Kill() } catch { if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } }
            $targets.Add($proc)
        } catch {
            $proc.Dispose()
        }
    }
    $deadline = (Get-Date).AddSeconds(15)
    try {
        while ((Get-Date) -lt $deadline -and (@($targets | Where-Object { -not $_.HasExited }).Count -gt 0)) {
            Start-Sleep -Milliseconds 300
        }
    } finally {
        foreach ($t in $targets) { $t.Dispose() }
    }
}
function Normalize-FullPath([string]$path) {
    if ([string]::IsNullOrWhiteSpace($path)) { return '' }
    try { return ([IO.Path]::GetFullPath($path.Trim().Trim('"'))).TrimEnd('\', '/') }
    catch { return $path.Trim().Trim('"').Replace('/', '\').TrimEnd('\') }
}
function Get-CommandExecutable([string]$cmdLine) {
    if ([string]::IsNullOrWhiteSpace($cmdLine)) { return '' }
    $trimmed = $cmdLine.TrimStart()
    if ($trimmed.StartsWith('"')) {
        $end = $trimmed.IndexOf('"', 1)
        if ($end -gt 1) { return $trimmed.Substring(1, $end - 1) }
        return ''
    }
    $space = $trimmed.IndexOf(' ')
    if ($space -gt 0) { return $trimmed.Substring(0, $space) }
    return $trimmed
}
function Test-PathInside([string]$candidate, [string]$dir) {
    $c = Normalize-FullPath $candidate
    $d = Normalize-FullPath $dir
    if (-not $c -or -not $d) { return $false }
    return $c.Equals($d, [StringComparison]::OrdinalIgnoreCase) -or
        $c.StartsWith("$d\", [StringComparison]::OrdinalIgnoreCase)
}
function New-LogBase($prefix) {
    New-Item -ItemType Directory -Force -Path $logs | Out-Null
    Get-ChildItem -LiteralPath $logs -Filter "$prefix-*.log" -File |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } | Remove-Item -Force -ErrorAction SilentlyContinue
    return Join-Path $logs "$prefix-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
}

# ---- agente -------------------------------------------------------------------------------------
function Agente-Procs { Get-Proc 'python*' '* -m consoleagent*' }
function Agente-Parar { $p = @(Agente-Procs); if ($p.Count) { Stop-All $p } }
function Agente-Iniciar {
    if (@(Agente-Procs).Count) { return 'O agente já estava em execução.' }
    $base = New-LogBase 'agent'
    $null = Start-Process -FilePath (Join-Path $here 'agent-venv\Scripts\python.exe') -ArgumentList '-m', 'consoleagent', '--config', '.\config.json' `
        -WorkingDirectory $agentDir -WindowStyle Hidden -PassThru -RedirectStandardError "$base.log" -RedirectStandardOutput "$base.out.log"
    $deadline = (Get-Date).AddSeconds(40)
    while ((Get-Date) -lt $deadline) {
        try { if ((Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/ -TimeoutSec 2).StatusCode -eq 200) { return 'Agente iniciado e respondendo.' } } catch { }
        Start-Sleep -Seconds 1
    }
    Fail 'O agente foi iniciado, mas não respondeu em 40 s. Veja o registro do agente.'
}

# ---- túnel --------------------------------------------------------------------------------------
function Tunel-Procs { Get-Proc 'cloudflared*' $null }
function Tunel-Parar { $p = @(Tunel-Procs); if ($p.Count) { Stop-All $p } }
function Tunel-Iniciar {
    if (@(Tunel-Procs).Count) { return 'O túnel já estava em execução.' }
    $token = Read-Secret 'tunnel-token.dpapi'
    if (!$token) { Fail 'Falta o arquivo tunnel-token.dpapi (rode Configurar-Inicio-Automatico.ps1).' }
    $null = Start-Process -FilePath (Join-Path $here 'cloudflared.exe') -ArgumentList 'tunnel', 'run', '--token', $token `
        -RedirectStandardError (Join-Path $here 'tunnel.log') -WindowStyle Hidden -PassThru
    Remove-Variable token
    Start-Sleep -Seconds 4
    if (@(Tunel-Procs).Count) { return 'Túnel iniciado.' }
    Fail 'O túnel não ficou em execução. Veja tunnel.log.'
}

# ---- API (vigia + uvicorn; ordem importa: vigia primeiro, senão ele sobe a API de novo) ---------
function Get-ApiState {
    $statePath = Join-Path $here 'supervisor-state\owner.json'
    if (!(Test-Path -LiteralPath $statePath)) { return $null }
    try { return Get-Content -LiteralPath $statePath -Raw -ErrorAction Stop | ConvertFrom-Json }
    catch { return $null }
}
function Get-ProcessRow([int]$id) {
    if ($id -le 0) { return $null }
    return (Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue)
}
function Get-ProcessStartTime([int]$id) {
    if ($id -le 0) { return $null }
    $proc = Get-Process -Id $id -ErrorAction SilentlyContinue
    if (-not $proc) { return $null }
    return $proc.StartTime
}
function Test-RowInaccessible($row) {
    if (-not $row) { return $false }
    return [string]::IsNullOrWhiteSpace([string]$row.CommandLine) -and
        [string]::IsNullOrWhiteSpace([string]$row.ExecutablePath)
}
function Test-ProcInaccessible([int]$id) {
    return (Test-RowInaccessible (Get-ProcessRow $id))
}
function Test-ApiInaccessible {
    foreach ($listenPid in @(Get-ApiListenPids)) {
        if (Test-ProcInaccessible ([int]$listenPid)) { return $true }
    }
    $state = Get-ApiState
    if ($state) {
        $checks = @(
            @{ Id = $state.api_pid; Patterns = @('python*'); Ticks = $state.child_ticks },
            @{ Id = $state.supervisor_pid; Patterns = @('powershell*', 'pwsh*'); Ticks = $null }
        )
        foreach ($item in $checks) {
            if (-not $item.Id -or [int]$item.Id -le 0) { continue }
            $candId = [int]$item.Id
            $row = Get-ProcessRow $candId
            if (-not $row) { continue }
            $name = [string]$row.Name
            $nameOk = $false
            foreach ($pat in $item.Patterns) {
                if ($name -like $pat) { $nameOk = $true; break }
            }
            if (-not $nameOk) { continue }
            if (-not (Test-RowInaccessible $row)) { continue }
            if ($item.Ticks -and [long]$item.Ticks -gt 0) {
                $startTime = Get-ProcessStartTime $candId
                if ($null -ne $startTime -and $startTime.ToUniversalTime().Ticks -ne [long]$item.Ticks) { continue }
            }
            return $true
        }
    }
    return $false
}
function Api-Vigias($knownUvicorn = $null) {
    $launcher = Normalize-FullPath (Join-Path $here 'Iniciar-Api.ps1')
    $launcherSlash = $launcher.Replace('\', '/')
    $state = Get-ApiState
    $stateSupPid = if ($state -and $state.supervisor_pid -and [int]$state.supervisor_pid -gt 0) { [int]$state.supervisor_pid } else { 0 }
    $parentCreationByPid = @{}
    foreach ($u in @($knownUvicorn)) {
        if ($u -and $u.ParentProcessId -and [int]$u.ParentProcessId -gt 0) {
            $ppid = [int]$u.ParentProcessId
            if (-not $parentCreationByPid.ContainsKey($ppid) -or ($u.CreationDate -and $u.CreationDate -lt $parentCreationByPid[$ppid])) {
                $parentCreationByPid[$ppid] = $u.CreationDate
            }
        }
    }
    $matched = @{}
    foreach ($p in @(Get-Proc 'powershell*' '*Iniciar-Api.ps1*'; Get-Proc 'pwsh*' '*Iniciar-Api.ps1*')) {
        if (-not $p) { continue }
        $pidInt = [int]$p.ProcessId
        if ($matched.ContainsKey($pidInt)) { continue }
        $cmd = [string]$p.CommandLine
        if ([string]::IsNullOrWhiteSpace($cmd)) { continue }
        $isFullPath = $cmd.IndexOf($launcher, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
            $cmd.IndexOf($launcherSlash, [StringComparison]::OrdinalIgnoreCase) -ge 0
        $isStateSup = ($stateSupPid -gt 0 -and $pidInt -eq $stateSupPid)
        $isTargetParent = $parentCreationByPid.ContainsKey($pidInt) -and (
            -not $p.CreationDate -or -not $parentCreationByPid[$pidInt] -or $p.CreationDate -le $parentCreationByPid[$pidInt]
        )
        if ($isFullPath -or $isStateSup -or $isTargetParent) {
            $matched[$pidInt] = $p
        }
    }
    return @($matched.Values)
}
function Get-ApiListenPids {
    @(Get-NetTCPConnection -LocalPort $ApiPort -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.OwningProcess -gt 0 } |
        Select-Object -ExpandProperty OwningProcess -Unique)
}
function Get-ListenPortsByPid {
    $map = @{}
    foreach ($c in @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue)) {
        $pidInt = [int]$c.OwningProcess
        if ($pidInt -le 0) { continue }
        if (-not $map.ContainsKey($pidInt)) { $map[$pidInt] = [System.Collections.Generic.HashSet[int]]::new() }
        [void]$map[$pidInt].Add([int]$c.LocalPort)
    }
    return $map
}
function Get-ApiStatePid {
    $state = Get-ApiState
    if (-not $state -or -not $state.api_pid -or [int]$state.api_pid -le 0) { return $null }
    if (-not $state.child_ticks -or [long]$state.child_ticks -le 0) { return $null }
    $startTime = Get-ProcessStartTime ([int]$state.api_pid)
    if ($null -eq $startTime -or $startTime.ToUniversalTime().Ticks -ne [long]$state.child_ticks) { return $null }
    return [int]$state.api_pid
}
function Get-PythonProcs {
    @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'")
}
function Test-ApiCommand($row) {
    if (-not $row -or $row.Name -notlike 'python*') { return $false }
    $cmd = [string]$row.CommandLine
    if ([string]::IsNullOrWhiteSpace($cmd)) { return $false }
    $egress = Normalize-FullPath (Join-Path $here 'uvicorn_egress.py')
    $egressSlash = $egress.Replace('\', '/')
    if ($egress -and (
        $cmd.IndexOf($egress, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
        $cmd.IndexOf($egressSlash, [StringComparison]::OrdinalIgnoreCase) -ge 0
    )) { return $true }
    if ($cmd -like '*uvicorn*app.main*') { return $true }
    return $false
}
function Test-ApiVenv($row, $byId) {
    $venvDir = Normalize-FullPath (Join-Path $here 'api-venv')
    if (-not $venvDir) { return $false }
    if (Test-PathInside ([string]$row.ExecutablePath) $venvDir) { return $true }
    if (Test-PathInside (Get-CommandExecutable ([string]$row.CommandLine)) $venvDir) { return $true }
    $cur = $row
    $visited = @{ [int]$cur.ProcessId = $true }
    while ($cur) {
        $ppid = [int]$cur.ParentProcessId
        if ($ppid -le 0 -or $visited.ContainsKey($ppid) -or -not $byId.ContainsKey($ppid)) { break }
        $parent = $byId[$ppid]
        if ($parent.CreationDate -and $cur.CreationDate -and $parent.CreationDate -gt $cur.CreationDate) { break }
        if (-not (Test-ApiCommand $parent)) { break }
        if (Test-PathInside ([string]$parent.ExecutablePath) $venvDir) { return $true }
        if (Test-PathInside (Get-CommandExecutable ([string]$parent.CommandLine)) $venvDir) { return $true }
        $visited[$ppid] = $true
        $cur = $parent
    }
    return $false
}
function Test-ApiUvicornRow($row, $byId) {
    return (Test-ApiCommand $row) -and (Test-ApiVenv $row $byId)
}
function Test-ApiStartupMatch($row) {
    $cmd = [string]$row.CommandLine
    if ([string]::IsNullOrWhiteSpace($cmd)) { return $false }
    $egress = Normalize-FullPath (Join-Path $here 'uvicorn_egress.py')
    $egressSlash = $egress.Replace('\', '/')
    if ($egress -and (
        $cmd.IndexOf($egress, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
        $cmd.IndexOf($egressSlash, [StringComparison]::OrdinalIgnoreCase) -ge 0
    )) { return $true }
    return $cmd -match ('(?i)(?:^|\s)--port(?:=|\s+)["'']?' + [regex]::Escape([string]$ApiPort) + '["'']?(?:\s|$)')
}
function Test-TreeListensOtherPort($row, $childrenByParent, $portsByPid) {
    if (-not $portsByPid -or $portsByPid.Count -eq 0) { return $false }
    $q = [System.Collections.Queue]::new()
    $seen = @{}
    $q.Enqueue($row)
    while ($q.Count -gt 0) {
        $cur = $q.Dequeue()
        $id = [int]$cur.ProcessId
        if ($seen.ContainsKey($id)) { continue }
        $seen[$id] = $true
        if ($portsByPid.ContainsKey($id)) {
            foreach ($port in $portsByPid[$id]) {
                if ($port -ne $ApiPort) { return $true }
            }
        }
        if ($childrenByParent.ContainsKey($id)) {
            foreach ($child in $childrenByParent[$id]) {
                if ($cur.CreationDate -and $child.CreationDate -and $child.CreationDate -lt $cur.CreationDate) { continue }
                $q.Enqueue($child)
            }
        }
    }
    return $false
}
function Api-Uvicorn {
    # Identifica apenas a árvore da API desta instalação (porta alvo, PID do supervisor ou partida no api-venv na porta alvo).
    $rows = @(Get-PythonProcs)
    if ($rows.Count -eq 0) { return @() }
    $byId = @{}
    $childrenByParent = @{}
    foreach ($r in $rows) {
        $id = [int]$r.ProcessId
        $byId[$id] = $r
        $ppid = [int]$r.ParentProcessId
        if (-not $childrenByParent.ContainsKey($ppid)) {
            $childrenByParent[$ppid] = [System.Collections.Generic.List[object]]::new()
        }
        $childrenByParent[$ppid].Add($r)
    }

    $seedIds = [System.Collections.Generic.List[int]]::new()
    foreach ($listenPid in @(Get-ApiListenPids)) {
        if ($listenPid -gt 0 -and -not $seedIds.Contains([int]$listenPid)) { $seedIds.Add([int]$listenPid) }
    }
    $statePid = Get-ApiStatePid
    if ($statePid -and $statePid -gt 0 -and -not $seedIds.Contains([int]$statePid)) { $seedIds.Add([int]$statePid) }

    # Janela de partida (sem owner.json e ainda sem escutar): só processos do api-venv voltados à porta alvo / uvicorn_egress.py.
    $portsByPid = $null
    foreach ($r in $rows) {
        $id = [int]$r.ProcessId
        if ($seedIds.Contains($id)) { continue }
        if (-not (Test-ApiUvicornRow $r $byId)) { continue }
        if (-not (Test-ApiStartupMatch $r)) { continue }
        if ($null -eq $portsByPid) { $portsByPid = Get-ListenPortsByPid }
        if (Test-TreeListensOtherPort $r $childrenByParent $portsByPid) { continue }
        $seedIds.Add($id)
    }
    if ($seedIds.Count -eq 0) { return @() }

    $matched = @{}
    foreach ($seedId in $seedIds) {
        if (-not $byId.ContainsKey($seedId)) { continue }
        $row = $byId[$seedId]
        if (-not (Test-ApiUvicornRow $row $byId)) { continue }

        # Sobe até o lançador do venv (mesma linha de comando e CreationDate <= filho).
        $root = $row
        $visitedUp = @{ [int]$root.ProcessId = $true }
        while ($true) {
            $ppid = [int]$root.ParentProcessId
            if ($ppid -le 0 -or $visitedUp.ContainsKey($ppid) -or -not $byId.ContainsKey($ppid)) { break }
            $parent = $byId[$ppid]
            if ($parent.CreationDate -and $root.CreationDate -and $parent.CreationDate -gt $root.CreationDate) { break }
            if (-not (Test-ApiUvicornRow $parent $byId)) { break }
            $visitedUp[$ppid] = $true
            $root = $parent
        }

        # Desce nos filhos da mesma árvore (lançador do venv -> worker uvicorn).
        $queue = [System.Collections.Queue]::new()
        $queue.Enqueue($root)
        while ($queue.Count -gt 0) {
            $cur = $queue.Dequeue()
            $curId = [int]$cur.ProcessId
            if ($matched.ContainsKey($curId)) { continue }
            if (-not (Test-ApiUvicornRow $cur $byId)) { continue }
            $matched[$curId] = $cur
            if ($childrenByParent.ContainsKey($curId)) {
                foreach ($child in $childrenByParent[$curId]) {
                    if ($cur.CreationDate -and $child.CreationDate -and $child.CreationDate -lt $cur.CreationDate) { continue }
                    $queue.Enqueue($child)
                }
            }
        }
    }
    return @($matched.Values)
}
function Api-Escuta { [bool](Get-NetTCPConnection -LocalPort $ApiPort -State Listen -ErrorAction SilentlyContinue) }
function Api-Parar {
    # Falha segura: identifica o uvicorn alvo ANTES de encerrar o vigia. Se não identificar, nada é encerrado.
    $u = @(Api-Uvicorn)
    $listening = Api-Escuta
    if ($listening -and $u.Count -eq 0) {
        if (Test-ApiInaccessible) {
            Fail "A porta $ApiPort continua em uso por processo inacessível neste contexto (ex.: Sessão 0 sem elevação); nada foi encerrado. Use Pedir-Reinicio.ps1 ou um shell elevado."
        }
        Fail "A porta $ApiPort continua em uso por outro processo; nada foi encerrado."
    }
    if ($u.Count -eq 0 -and (Test-ApiInaccessible)) {
        Fail "A API está em execução em contexto inacessível (ex.: Sessão 0 sem elevação); nada foi encerrado. Use Pedir-Reinicio.ps1 ou um shell elevado."
    }
    $w = @(Api-Vigias $u); if ($w.Count) { Stop-All $w }
    if ($u.Count) { Stop-All $u }
    if ($w.Count) {
        $uAfter = @(Api-Uvicorn)
        if ($uAfter.Count) { Stop-All $uAfter }
    }
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline -and (Api-Escuta)) { Start-Sleep -Milliseconds 400 }
    if (Api-Escuta) { Fail "A porta $ApiPort continua em uso por outro processo." }
}
function Api-Esperar($segundos) {
    $deadline = (Get-Date).AddSeconds($segundos)
    while ((Get-Date) -lt $deadline) {
        try { if ((Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$ApiPort/health" -TimeoutSec 2).StatusCode -eq 200) { return $true } } catch { }
        Start-Sleep -Seconds 1
    }
    return $false
}
function Api-Iniciar {
    if ((Api-Escuta) -or @(Api-Vigias).Count) { return 'A API já estava em execução.' }
    if (!(Test-Path -LiteralPath (Join-Path $here 'db-password.dpapi'))) { Fail 'Falta o arquivo db-password.dpapi.' }
    $base = New-LogBase 'api'
    $null = Start-Process powershell.exe -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$(Join-Path $here 'Iniciar-Api.ps1')`"",
        '-BackendDirectory', "`"$backend`"", '-Watch' -WindowStyle Hidden -PassThru -RedirectStandardError "$base.log" -RedirectStandardOutput "$base.out.log"
    if (Api-Esperar 60) { return 'API iniciada com vigia e respondendo.' }
    Fail 'A API foi iniciada, mas não respondeu em 60 s. Veja o registro da API.'
}
function Api-Reiniciar {
    $u = @(Api-Uvicorn)
    if (@(Api-Vigias $u).Count -eq 1 -and $u.Count) {
        # Caminho sem senha: o vigia sobe a API de novo em poucos segundos.
        Stop-All $u
        if (Api-Esperar 60) { return 'API reiniciada pelo vigia.' }
        Fail 'A API não voltou em 60 s. Veja o registro da API.'
    }
    Api-Parar
    return (Api-Iniciar)
}

switch ("$Servico/$Acao") {
    'agente/iniciar' { Agente-Iniciar }
    'agente/parar' { Agente-Parar; 'Agente parado.' }
    'agente/reiniciar' { Agente-Parar; Start-Sleep -Seconds 2; Agente-Iniciar }
    'tunel/iniciar' { Tunel-Iniciar }
    'tunel/parar' { Tunel-Parar; 'Túnel parado.' }
    'tunel/reiniciar' { Tunel-Parar; Start-Sleep -Seconds 2; Tunel-Iniciar }
    'api/iniciar' { Api-Iniciar }
    'api/parar' { Api-Parar; 'API parada.' }
    'api/reiniciar' { Api-Reiniciar }
}
