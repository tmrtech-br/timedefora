param(
    [Parameter(Mandatory)][ValidateSet('agente', 'api', 'tunel')][string]$Servico,
    [Parameter(Mandatory)][ValidateSet('iniciar', 'parar', 'reiniciar')][string]$Acao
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
    foreach ($p in @($procs)) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline -and (@($procs | Where-Object { Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }).Count -gt 0)) { Start-Sleep -Milliseconds 300 }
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
function Api-Vigias { Get-Proc 'powershell*' '*Iniciar-Api.ps1*' }
function Api-Uvicorn {
    Get-Proc 'python*' '*uvicorn*app.main*'
    Get-Proc 'python*' '*uvicorn_egress.py*'
}
function Api-Escuta { [bool](Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) }
function Api-Parar {
    $w = @(Api-Vigias); if ($w.Count) { Stop-All $w }
    $u = @(Api-Uvicorn); if ($u.Count) { Stop-All $u }
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline -and (Api-Escuta)) { Start-Sleep -Milliseconds 400 }
    if (Api-Escuta) { Fail 'A porta 8000 continua em uso por outro processo.' }
}
function Api-Esperar($segundos) {
    $deadline = (Get-Date).AddSeconds($segundos)
    while ((Get-Date) -lt $deadline) {
        try { if ((Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/health -TimeoutSec 2).StatusCode -eq 200) { return $true } } catch { }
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
    if (@(Api-Vigias).Count -eq 1 -and @(Api-Uvicorn).Count) {
        # Caminho sem senha: o vigia sobe a API de novo em poucos segundos.
        Stop-All @(Api-Uvicorn)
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
