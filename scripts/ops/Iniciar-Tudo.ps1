# Sobe túnel Cloudflare, ConsoleAgent e API do Time de Fora (o que não estiver rodando). Usado no início automático.
# Segredos lidos de arquivos DPAPI desta pasta (só este usuário nesta máquina consegue ler):
#   db-password.dpapi (senha do banco) e tunnel-token.dpapi (token do túnel). Crie com Configurar-Inicio-Automatico.ps1.
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
. (Join-Path $here 'Api-Supervisor.ps1')
$backend = 'E:\LocadoraOnline\locaplay\backend'
$agentDir = 'E:\LocadoraOnline\locaplay\agent'
$log = Join-Path $here 'iniciar-tudo.log'
function Write-Log($msg) { Add-Content -LiteralPath $log -Value "$(Get-Date -Format s) $msg" }

# Aguarda o DNS: no logon a rede pode ainda não estar pronta. Em 11/12/2026 15:27 o túnel e a API
# morreram com 'No DNS servers configured' / 'failed to resolve host' e não voltaram sozinhos.
$dnsOk = $false
for ($i = 0; $i -lt 60; $i++) {
    try { [System.Net.Dns]::GetHostAddresses('aws-1-sa-east-1.pooler.supabase.com') | Out-Null; $dnsOk = $true; break } catch { Start-Sleep -Seconds 5 }
}
if (-not $dnsOk) { Write-Log 'DNS indisponível após 5 min; seguindo assim mesmo' } elseif ($i -gt 0) { Write-Log "DNS disponível após $($i * 5) s" }

function Read-Secret($name) {
    $path = Join-Path $here $name
    if (!(Test-Path -LiteralPath $path)) { return $null }
    $secure = (Get-Content -LiteralPath $path -Raw).Trim() | ConvertTo-SecureString
    return [System.Net.NetworkCredential]::new('', $secure).Password
}

# 1) Túnel (api.timedefora.com.br -> 127.0.0.1:8000)
if (-not (Get-Process -Name cloudflared -ErrorAction SilentlyContinue)) {
    $token = Read-Secret 'tunnel-token.dpapi'
    if ($token) {
        $p = Start-Process -FilePath (Join-Path $here 'cloudflared.exe') -ArgumentList 'tunnel', 'run', '--token', $token `
            -RedirectStandardError (Join-Path $here 'tunnel.log') -WindowStyle Hidden -PassThru
        Remove-Variable token
        Write-Log "túnel iniciado (PID $($p.Id))"
    } else { Write-Log 'túnel NÃO iniciado: falta tunnel-token.dpapi' }
}

# 2) ConsoleAgent (127.0.0.1:8765)
$agentUp = $false
try { $agentUp = (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/ -TimeoutSec 3).StatusCode -eq 200 } catch { }
if (-not $agentUp) {
    # Registro do agente em arquivo, um por inicialização (medições de vídeo e rede). Apaga os com mais de 30 dias.
    $agentLogs = Join-Path $here 'logs'
    $redirect = @{}
    try {
        New-Item -ItemType Directory -Force -Path $agentLogs | Out-Null
        Get-ChildItem -LiteralPath $agentLogs -Filter 'agent-*.log' -File |
            Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } | Remove-Item -Force -ErrorAction SilentlyContinue
        $base = Join-Path $agentLogs "agent-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
        $redirect = @{ RedirectStandardError = "$base.log"; RedirectStandardOutput = "$base.out.log" }
    } catch { Write-Log "registro do agente em arquivo indisponível: $($_.Exception.Message)" }
    $window = if ($redirect.Count) { 'Hidden' } else { 'Minimized' }
    $p = Start-Process -FilePath (Join-Path $here 'agent-venv\Scripts\python.exe') -ArgumentList '-m', 'consoleagent', '--config', '.\config.json' `
        -WorkingDirectory $agentDir -WindowStyle $window -PassThru @redirect
    Write-Log "agente iniciado (PID $($p.Id))"
}

# 3) API (127.0.0.1:8000) com vigia: se cair, sobe de novo
if (Test-ApiSupervisorActive) {
    Write-Log 'API ja possui vigia ativo (inclusive durante recuperacao)'
} elseif (-not (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) {
    if (Test-Path -LiteralPath (Join-Path $here 'db-password.dpapi')) {
        # Sem janela: a saída vai para a pasta logs, arquivo api-AAAAMMDD-HHMMSS.log (um por inicialização; apaga os com mais de 30 dias). O painel mostra esse registro.
        $apiLogs = Join-Path $here 'logs'
        $redirect = @{}
        try {
            New-Item -ItemType Directory -Force -Path $apiLogs | Out-Null
            Get-ChildItem -LiteralPath $apiLogs -Filter 'api-*.log' -File |
                Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } | Remove-Item -Force -ErrorAction SilentlyContinue
            $apiBase = Join-Path $apiLogs "api-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
            $redirect = @{ RedirectStandardError = "$apiBase.log"; RedirectStandardOutput = "$apiBase.out.log" }
        } catch { Write-Log "registro da API em arquivo indisponível: $($_.Exception.Message)" }
        $apiWindow = if ($redirect.Count) { 'Hidden' } else { 'Minimized' }
        $p = Start-Process powershell.exe -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$(Join-Path $here 'Iniciar-Api.ps1')`"",
            '-BackendDirectory', "`"$backend`"", '-Watch' -WindowStyle $apiWindow -PassThru @redirect
        Write-Log "API iniciada com vigia (PID $($p.Id))"
    } else { Write-Log 'API NÃO iniciada: falta db-password.dpapi' }
}

# 4) Painel do computador dos consoles (127.0.0.1:8770): só o servidor leve, sem janela. A janela abre pelo atalho da área de trabalho.
$painelDir = Join-Path $agentDir 'painel'
$pythonw = Join-Path $here 'agent-venv\Scripts\pythonw.exe'
if ((Test-Path -LiteralPath $painelDir) -and (Test-Path -LiteralPath $pythonw) -and
    -not (Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue)) {
    $p = Start-Process -FilePath $pythonw -ArgumentList '-m', 'painel' -WorkingDirectory $agentDir -WindowStyle Hidden -PassThru
    Write-Log "painel iniciado (PID $($p.Id))"
}
