# Sobe túnel Cloudflare, ConsoleAgent e API do Time de Fora (o que não estiver rodando). Usado no início automático.
# Segredos lidos de arquivos DPAPI desta pasta (só este usuário nesta máquina consegue ler):
#   db-password.dpapi (senha do banco) e tunnel-token.dpapi (token do túnel). Crie com Configurar-Inicio-Automatico.ps1.
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
. (Join-Path $here 'Api-Supervisor.ps1')
. (Join-Path $here 'Servicos.ps1')
$backend = 'E:\LocadoraOnline\locaplay\backend'
$agentDir = 'E:\LocadoraOnline\locaplay\agent'
$log = Join-Path $here 'iniciar-tudo.log'
function Write-Log($msg) {
    try { Add-Content -LiteralPath $log -Value "$(Get-Date -Format s) $msg" -ErrorAction Stop }
    catch { try { Write-Warning 'Nao foi possivel gravar o log de inicializacao.' -ErrorAction Continue } catch { } }
}

# 0) Vigia de reinício sem administrador (Pedir-Reinicio.ps1). Instância única por mutex.
# Sobe por último; o trap garante que sobe também se um passo abaixo falhar.
function Start-RestartWatcher {
    $watcher = Join-Path $here 'Vigia-Reinicio.ps1'
    if (!(Test-Path -LiteralPath $watcher)) { return }
    $p = Start-Process powershell.exe -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$watcher`"" -WindowStyle Hidden -PassThru
    Write-Log "vigia de reinício iniciado (PID $($p.Id))"
}
trap { Start-RestartWatcher; break }
$inicio = [System.Diagnostics.Stopwatch]::StartNew()
Write-Log "execucao $PID`: inicio das etapas (tempo contado a partir deste script)"

# Aguarda o DNS: no logon a rede pode ainda não estar pronta. Em 11/12/2026 15:27 o túnel e a API
# morreram com 'No DNS servers configured' / 'failed to resolve host' e não voltaram sozinhos.
$dnsOk = $false
$dnsTempo = [System.Diagnostics.Stopwatch]::StartNew()
Write-Log "execucao $PID`: aguardando resolucao DNS do banco: ate 60 tentativas, intervalo de 5 s apos falha; chamada DNS sem prazo garantido"
for ($i = 0; $i -lt 60; $i++) {
    try { [System.Net.Dns]::GetHostAddresses('aws-1-sa-east-1.pooler.supabase.com') | Out-Null; $dnsOk = $true; break } catch { Start-Sleep -Seconds 5 }
}
$dnsTempo.Stop()
$dnsResultado = if ($dnsOk) { 'disponivel' } else { 'indisponivel; seguindo mesmo assim' }
Write-Log ("execucao ${PID}: DNS do banco: {0}; duracao real {1:N1} s; tentativas {2}" -f $dnsResultado, $dnsTempo.Elapsed.TotalSeconds, $(if ($dnsOk) { $i + 1 } else { $i }))

function Read-Secret($name) {
    $path = Join-Path $here $name
    if (!(Test-Path -LiteralPath $path)) { return $null }
    $secure = (Get-Content -LiteralPath $path -Raw).Trim() | ConvertTo-SecureString
    return [System.Net.NetworkCredential]::new('', $secure).Password
}

# 1) Túnel (api.timedefora.com.br -> 127.0.0.1:8000)
$etapa = [System.Diagnostics.Stopwatch]::StartNew()
if (-not (Get-Process -Name cloudflared -ErrorAction SilentlyContinue)) {
    $token = Read-Secret 'tunnel-token.dpapi'
    if ($token) {
        $p = Start-Process -FilePath (Join-Path $here 'cloudflared.exe') -ArgumentList 'tunnel', 'run', '--token', $token `
            -RedirectStandardError (Join-Path $here 'tunnel.log') -WindowStyle Hidden -PassThru
        Remove-Variable token
        Write-Log "túnel iniciado (PID $($p.Id))"
    } else { Write-Log 'túnel NÃO iniciado: falta tunnel-token.dpapi' }
}
Write-Log ("execucao ${PID}: etapa tunel: {0:N1} s; desde inicio {1:N1} s" -f $etapa.Elapsed.TotalSeconds, $inicio.Elapsed.TotalSeconds)

# 2) ConsoleAgent (127.0.0.1:8765)
$etapa.Restart()
$agentUp = $false
try { $agentUp = (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/ -TimeoutSec 3).StatusCode -eq 200 } catch { }
if (-not $agentUp) {
    $started = Start-TdfAgent -Here $here -AgentDirectory $agentDir
    if ($started.LogError) { Write-Log "registro do agente em arquivo indisponível: $($started.LogError)" }
    Write-Log "agente iniciado (PID $($started.Process.Id))"
}
Write-Log ("execucao ${PID}: etapa acionamento agente: {0:N1} s; desde inicio {1:N1} s; conexao nao verificada" -f $etapa.Elapsed.TotalSeconds, $inicio.Elapsed.TotalSeconds)

# 3) API (127.0.0.1:8000) com vigia: se cair, sobe de novo
$etapa.Restart()
if (Test-ApiSupervisorActive) {
    Write-Log 'API ja possui vigia ativo (inclusive durante recuperacao)'
} elseif (-not (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) {
    if (Test-Path -LiteralPath (Join-Path $here 'db-password.dpapi')) {
        # Sem janela: a saída vai para a pasta logs, arquivo api-AAAAMMDD-HHMMSS.log (um por inicialização; apaga os com mais de 30 dias). O painel mostra esse registro.
        $started = Start-TdfApi -Here $here -BackendDirectory $backend
        if ($started.LogError) { Write-Log "registro da API em arquivo indisponível: $($started.LogError)" }
        Write-Log "API iniciada com vigia (PID $($started.Process.Id))"
    } else { Write-Log 'API NÃO iniciada: falta db-password.dpapi' }
}
Write-Log ("execucao ${PID}: etapa acionamento API: {0:N1} s; desde inicio {1:N1} s; primeiro health nao verificado" -f $etapa.Elapsed.TotalSeconds, $inicio.Elapsed.TotalSeconds)

# 4) Painel do computador dos consoles (127.0.0.1:8770): só o servidor leve, sem janela. A janela abre pelo atalho da área de trabalho.
$painelDir = Join-Path $agentDir 'painel'
$pythonw = Join-Path $here 'agent-venv\Scripts\pythonw.exe'
if ((Test-Path -LiteralPath $painelDir) -and (Test-Path -LiteralPath $pythonw) -and
    -not (Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue)) {
    $p = Start-Process -FilePath $pythonw -ArgumentList '-m', 'painel' -WorkingDirectory $agentDir -WindowStyle Hidden -PassThru
    Write-Log "painel iniciado (PID $($p.Id))"
}

Start-RestartWatcher
