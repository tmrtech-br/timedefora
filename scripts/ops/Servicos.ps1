# Como subir o ConsoleAgent e a API, sem janela. Usado pelo Iniciar-Tudo.ps1 e pelo vigia de reinício.
# Aqui não se lê segredo: a API lê os dela dentro do próprio Iniciar-Api.ps1.

# Arquivos de registro da execução (apaga os com mais de 30 dias). Devolve @{} se não der para criar.
function New-TdfRedirect {
    param([string]$Here, [string]$Prefix)
    $directory = Join-Path $Here 'logs'
    New-Item -ItemType Directory -Force -Path $directory | Out-Null
    Get-ChildItem -LiteralPath $directory -Filter "$Prefix-*.log" -File |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } | Remove-Item -Force -ErrorAction SilentlyContinue
    $base = Join-Path $directory "$Prefix-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    return @{ RedirectStandardError = "$base.log"; RedirectStandardOutput = "$base.out.log" }
}

# Devolve @{ Process; LogError }. Anota PID e instante de criação para o vigia de reinício conferir depois.
function Start-TdfAgent {
    param([string]$Here, [string]$AgentDirectory, [string]$Module = 'consoleagent',
        [string]$Python = (Join-Path $Here 'agent-venv\Scripts\python.exe'))
    $redirect = @{}
    $logError = $null
    try { $redirect = New-TdfRedirect $Here 'agent' } catch { $logError = $_.Exception.Message }
    $window = if ($redirect.Count) { 'Hidden' } else { 'Minimized' }
    $p = Start-Process -FilePath $Python -ArgumentList '-m', $Module, '--config', '.\config.json' `
        -WorkingDirectory $AgentDirectory -WindowStyle $window -PassThru @redirect
    try {
        $state = @{ pid = $p.Id; ticks = $p.StartTime.ToUniversalTime().Ticks }
        [IO.File]::WriteAllText((Join-Path $Here 'agente-estado.json'), ($state | ConvertTo-Json -Compress))
    } catch { }   # Sem o estado, o vigia ainda acha o agente pela porta.
    return @{ Process = $p; LogError = $logError }
}

# Sobe o Iniciar-Api.ps1 com vigia. O chamador garante que não há outro vigia nem a porta em uso.
function Start-TdfApi {
    param([string]$Here, [string]$BackendDirectory)
    $redirect = @{}
    $logError = $null
    try { $redirect = New-TdfRedirect $Here 'api' } catch { $logError = $_.Exception.Message }
    $window = if ($redirect.Count) { 'Hidden' } else { 'Minimized' }
    $p = Start-Process powershell.exe -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$(Join-Path $Here 'Iniciar-Api.ps1')`"",
        '-BackendDirectory', "`"$BackendDirectory`"", '-Watch' -WindowStyle $window -PassThru @redirect
    return @{ Process = $p; LogError = $logError }
}
