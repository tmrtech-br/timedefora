# Vigia de reinício sem administrador. Sobe pelo Iniciar-Tudo.ps1, dentro da tarefa do boot, e por isso tem permissão
# sobre os processos que a tarefa criou. Atende somente a dois arquivos VAZIOS na pasta pedidos-reinicio:
#   api.pedido e agente.pedido (crie com Pedir-Reinicio.ps1).
# O conteúdo nunca é lido; o nome só é comparado com essa lista fixa. Painel e túnel não são tocados.
# Os parâmetros abaixo existem para os testes; em produção valem os padrões.
param(
    [int]$ApiPort = 8000,
    [int]$AgentPort = 8765,
    [string]$AgentModule = 'consoleagent',
    [string]$AgentDirectory = 'E:\LocadoraOnline\locaplay\agent',
    [string]$AgentPython = (Join-Path $PSScriptRoot 'agent-venv\Scripts\python.exe'),
    [string]$BackendDirectory = 'E:\LocadoraOnline\locaplay\backend',
    [string]$MutexName = 'Global\Timedefora.Reinicio',
    [string]$ApiMutexName = 'Global\Timedefora.Api.8000',
    [int]$PollMilliseconds = 1000,
    [int]$MaxAgeSeconds = 120,
    [int]$CooldownSeconds = 60
)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
# Aberto a partir do pwsh, o Windows PowerShell herda módulos errados e o ConvertTo-SecureString do Iniciar-Api quebra.
$env:PSModulePath = @([Environment]::GetEnvironmentVariable('PSModulePath', 'User'),
    (Join-Path $env:ProgramFiles 'WindowsPowerShell\Modules'),
    [Environment]::GetEnvironmentVariable('PSModulePath', 'Machine') | Where-Object { $_ }) -join ';'
. (Join-Path $here 'Api-Supervisor.ps1')
. (Join-Path $here 'Servicos.ps1')

$targets = @('api', 'agente')   # Lista fixa: nada vindo de fora vira caminho ou argumento.
$requests = Join-Path $here 'pedidos-reinicio'
$logPath = Join-Path $here 'logs\reinicio.log'

# Só recebe textos fixos, alvos da lista e PIDs: nada de linha de comando, conteúdo de arquivo ou mensagem de exceção.
function Write-RestartLog($message) {
    try {
        New-Item -ItemType Directory -Force -Path (Split-Path $logPath) | Out-Null
        if ((Test-Path -LiteralPath $logPath) -and (Get-Item -LiteralPath $logPath).Length -ge 1MB) {
            Move-Item -LiteralPath $logPath -Destination "$logPath.1" -Force
        }
        Add-Content -LiteralPath $logPath -Value "$(Get-Date -Format s) $message" -Encoding UTF8
    } catch { }
}

# Pasta de pedidos com acesso somente do próprio usuário, sem herdar permissões.
function Initialize-RequestDirectory {
    $directory = [IO.Directory]::CreateDirectory($requests)
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Pasta de pedidos redirecionada.' }
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.WindowsIdentity]::GetCurrent().User, 'FullControl',
            'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    $directory.SetAccessControl($acl)
}

# O handle é aberto ANTES de conferir: enquanto ele existir, o Windows não reaproveita o PID.
# $null = não existe mais. Erro de acesso sobe para o chamador.
function Open-TdfProcess([int]$Id) {
    if ($Id -le 0 -or $Id -eq $PID) { return $null }
    $process = Get-Process -Id $Id -ErrorAction SilentlyContinue
    if (-not $process) { return $null }
    $null = $process.Handle
    if ($process.HasExited) { return $null }
    return $process
}

function Get-ProcessRow([int]$Id) { Get-CimInstance Win32_Process -Filter "ProcessId=$Id" }

# Abre o processo de uma linha do CIM e relê a linha com o handle já aberto: se o PID foi reaproveitado entre a
# consulta e a abertura, o instante de criação não bate e nada é devolvido.
function Open-TdfRow($row) {
    $process = Open-TdfProcess $row.ProcessId
    if (-not $process) { return $null }
    $now = Get-ProcessRow $process.Id
    if (-not $now -or $now.CreationDate -ne $row.CreationDate) { return $null }
    return $process
}

function Stop-TdfProcess($process) {
    if (-not $process.HasExited) {
        try { $process.Kill() } catch { if (-not $process.HasExited) { throw } }
    }
    if (-not $process.WaitForExit(15000)) { throw 'Processo nao encerrou.' }
}

function Wait-PortFree([int]$Port) {
    $deadline = (Get-Date).AddSeconds(15)
    while (Test-ApiPortBusy $Port) {
        if ((Get-Date) -ge $deadline) { return $false }
        Start-Sleep -Milliseconds 200
    }
    return $true
}

function Read-State($path) {
    try { return Get-Content -LiteralPath $path -Raw -ErrorAction Stop | ConvertFrom-Json } catch { return $null }
}

# ---- API: vigia (Iniciar-Api.ps1) primeiro, depois a API dele ------------------------------------
function Restart-Api {
    $statePath = Join-Path $here 'supervisor-state\owner.json'
    $launcher = Join-Path $here 'Iniciar-Api.ps1'
    $state = Read-State $statePath
    $supervisor = $null
    if ($state) {
        $candidate = Open-TdfProcess $state.supervisor_pid
        if ($candidate) {
            $row = Get-ProcessRow $candidate.Id
            if ($row -and $row.CommandLine -and $row.CommandLine.IndexOf($launcher, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                $supervisor = $candidate
            }
        }
    }
    if (-not $supervisor -and (Test-ApiSupervisorActive -Name $ApiMutexName)) { return 'vigia_desconhecido' }

    if ($supervisor) {
        $since = $supervisor.StartTime
        Stop-TdfProcess $supervisor
        Write-RestartLog "api: vigia encerrado (PID $($supervisor.Id))"
        # Filhos diretos do vigia conferido (API ou consulta de migrações), mesmo que o estado ainda não os cite.
        foreach ($row in @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($supervisor.Id)")) {
            if ($row.Name -eq 'conhost.exe' -or $row.CreationDate -lt $since) { continue }
            $child = Open-TdfRow $row
            if ($child) { Stop-TdfProcess $child; Write-RestartLog "api: processo filho encerrado (PID $($child.Id))" }
        }
    }
    # API órfã (vigia morto antes): só a que o estado identifica por PID e instante de criação.
    $state = Read-State $statePath
    if ($state -and $state.api_pid) {
        $child = Open-TdfProcess $state.api_pid
        if ($child -and $child.StartTime.ToUniversalTime().Ticks -eq $state.child_ticks) {
            Stop-TdfProcess $child
            Write-RestartLog "api: processo da API encerrado (PID $($child.Id))"
        }
    }
    if (-not (Wait-PortFree $ApiPort)) { return 'porta_ocupada' }
    if (Test-ApiSupervisorActive -Name $ApiMutexName) { return 'vigia_desconhecido' }

    $started = Start-TdfApi -Here $here -BackendDirectory $BackendDirectory
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline) {
        $state = Read-State $statePath
        if ($state -and $state.supervisor_pid -eq $started.Process.Id) {
            Write-RestartLog "api: vigia iniciado (PID $($started.Process.Id))"
            return 'iniciado'
        }
        if ($started.Process.HasExited) { break }
        Start-Sleep -Milliseconds 200
    }
    return 'falha_ao_iniciar'
}

# ---- agente --------------------------------------------------------------------------------------
# Processos que são o servidor do agente (os comandos avulsos, como --discover, ficam de fora).
function Test-AgentRow($row) {
    return [bool]($row -and $row.CommandLine -and
        $row.CommandLine -match ('\s-m\s+"?' + [regex]::Escape($AgentModule) + '"?(\s|$)') -and
        $row.CommandLine -notmatch '\s--(discover|list|pair|check|psn-login)\b')
}

function Get-AgentRows { Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object { Test-AgentRow $_ } }

function Restart-Agent {
    $ids = @()
    $listener = @(Get-NetTCPConnection -LocalPort $AgentPort -State Listen -ErrorAction SilentlyContinue)
    foreach ($id in @($listener | Select-Object -ExpandProperty OwningProcess -Unique)) {
        if (-not (Test-AgentRow (Get-ProcessRow $id))) { return 'porta_ocupada_por_outro' }
        $ids += [int]$id
    }
    # Agente travado pode não estar escutando: vale também o PID anotado na subida, com o instante de criação.
    $state = Read-State (Join-Path $here 'agente-estado.json')
    if ($state) {
        $noted = Open-TdfProcess $state.pid
        if ($noted -and $noted.StartTime.ToUniversalTime().Ticks -eq $state.ticks -and (Test-AgentRow (Get-ProcessRow $noted.Id))) {
            $ids += $noted.Id
        }
    }
    # O python do venv é um lançador: sobe até a raiz e desce nos filhos, sempre conferindo a linha de comando.
    $tree = @{}
    foreach ($id in @($ids | Select-Object -Unique)) {
        $row = Get-ProcessRow $id
        while (Test-AgentRow $row) {
            $parent = Get-ProcessRow $row.ParentProcessId
            if (-not (Test-AgentRow $parent) -or $parent.CreationDate -gt $row.CreationDate) { break }
            $row = $parent
        }
        $queue = [Collections.Queue]::new()
        $queue.Enqueue($row)
        while ($queue.Count) {
            $row = $queue.Dequeue()
            if (-not (Test-AgentRow $row) -or $tree.ContainsKey([int]$row.ProcessId)) { continue }
            $process = Open-TdfRow $row
            if (-not $process) { continue }
            $tree[[int]$row.ProcessId] = $process
            foreach ($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($row.ProcessId)")) {
                if ($child.CreationDate -ge $row.CreationDate) { $queue.Enqueue($child) }
            }
        }
    }
    # Conferido ANTES de encerrar: com outro agente fora da árvore não daria para subir depois sem duplicar,
    # então nada é encerrado e o agente atual continua no ar.
    if (@(Get-AgentRows | Where-Object { -not $tree.ContainsKey([int]$_.ProcessId) }).Count) { return 'outra_instancia' }
    foreach ($process in $tree.Values) {
        Stop-TdfProcess $process
        Write-RestartLog "agente: processo encerrado (PID $($process.Id))"
    }
    if (-not (Wait-PortFree $AgentPort)) { return 'porta_ocupada' }
    # Outro agente pode ter surgido enquanto este encerrava (painel): não sobe um segundo.
    Start-Sleep -Milliseconds 300
    if (@(Get-AgentRows).Count) { return 'outra_instancia' }
    $started = Start-TdfAgent -Here $here -AgentDirectory $AgentDirectory -Module $AgentModule -Python $AgentPython
    if ($started.Process.WaitForExit(1000)) { return 'falha_ao_iniciar' }
    Write-RestartLog "agente: iniciado (PID $($started.Process.Id))"
    return 'iniciado'
}

# ---- laço ----------------------------------------------------------------------------------------
function Write-Result($target, [long]$ticks, $reason) {
    $result = @{ pedido_ticks = $ticks; ok = ($reason -eq 'iniciado'); motivo = $reason }
    $temp = Join-Path $requests "$target.resultado.tmp"
    [IO.File]::WriteAllText($temp, ($result | ConvertTo-Json -Compress))
    Move-Item -LiteralPath $temp -Destination (Join-Path $requests "$target.resultado") -Force
}

$mutex = $null
try {
    $mutex = [Threading.Mutex]::new($false, $MutexName)
    try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
} catch [UnauthorizedAccessException] { $owned = $false }   # Já existe um vigia em outra sessão.
if (-not $owned) { if ($mutex) { $mutex.Dispose() }; return }

try {
    Initialize-RequestDirectory
    $startedAt = [DateTime]::UtcNow
    $last = @{}
    Write-RestartLog "vigia de reinicio ativo (PID $PID)"
    while ($true) {
        try {
            foreach ($file in @(Get-ChildItem -LiteralPath $requests -File -Force)) {
                $now = [DateTime]::UtcNow
                if ($file.Extension -eq '.resultado') { continue }
                if ($file.Extension -eq '.tmp') {
                    if (($now - $file.LastWriteTimeUtc).TotalSeconds -gt $MaxAgeSeconds) { Remove-Item -LiteralPath $file.FullName -Force }
                    continue
                }
                $target = $targets | Where-Object { $file.Name -eq "$_.pedido" }
                $written = $file.LastWriteTimeUtc
                $length = $file.Length
                # O pedido é apagado antes de agir: se não der para apagar, nada é reiniciado.
                Remove-Item -LiteralPath $file.FullName -Force
                $age = ($now - $written).TotalSeconds
                if (-not $target -or $length -ne 0) { Write-RestartLog 'pedido invalido descartado'; continue }
                if ($written -lt $startedAt -or $age -gt $MaxAgeSeconds -or $age -lt -60) {
                    Write-RestartLog "${target}: pedido antigo descartado"; continue
                }
                if ($last[$target] -and ($now - $last[$target]).TotalSeconds -lt $CooldownSeconds) {
                    Write-RestartLog "${target}: recusado, intervalo minimo entre reinicios"
                    Write-Result $target $written.Ticks 'intervalo_minimo'
                    continue
                }
                Write-RestartLog "${target}: reinicio pedido"
                try {
                    $reason = if ($target -eq 'api') { Restart-Api } else { Restart-Agent }
                } catch {
                    $reason = 'erro'
                    Write-RestartLog "${target}: erro $($_.Exception.GetType().Name)"
                }
                $last[$target] = [DateTime]::UtcNow   # Uma tentativa por pedido; nunca repete sozinho.
                Write-RestartLog "${target}: resultado $reason"
                Write-Result $target $written.Ticks $reason
            }
        } catch {
            Write-RestartLog "vigia: erro $($_.Exception.GetType().Name)"
            Start-Sleep -Seconds 5
        }
        Start-Sleep -Milliseconds $PollMilliseconds
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
