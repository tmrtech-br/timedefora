param([Parameter(Mandatory)][string]$BackendDirectory, [int]$ReplaceProcessId, [switch]$Watch)
# Nao sobrescrever o instalado: ele contem mecanismo de chave de pagamento ausente aqui.
# -Watch: se a API cair, sobe de novo (usado pelo início automático). Senha do banco: db-password.dpapi (DPAPI,
# só este usuário nesta máquina lê); sem o arquivo, pede a senha como antes.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Api-Supervisor.ps1')
try {
    Invoke-ApiSupervisor -Watch:$Watch -ReplaceProcessId $ReplaceProcessId -Initialize {
Set-Location -LiteralPath $BackendDirectory
$python = (Resolve-Path (Join-Path $PSScriptRoot 'api-venv/Scripts/python.exe')).Path
$keyPath = Join-Path $PSScriptRoot 'api-app-secret.dpapi'
if (!(Test-Path -LiteralPath $keyPath)) {
    $key = 'import secrets; print(secrets.token_urlsafe(48))' | & $python -
    if ($LASTEXITCODE -ne 0 -or !$key -or $key.Length -lt 32) { throw 'Falha ao gerar a chave.' }
    ConvertTo-SecureString $key -AsPlainText -Force | ConvertFrom-SecureString | Set-Content -LiteralPath $keyPath -Encoding ASCII
    Remove-Variable key
}
$dbPasswordPath = Join-Path $PSScriptRoot 'db-password.dpapi'
if (Test-Path -LiteralPath $dbPasswordPath) {
    $dbPassword = (Get-Content -LiteralPath $dbPasswordPath -Raw).Trim() | ConvertTo-SecureString
} else {
    $dbPassword = Read-Host 'Senha do banco Supabase Timedefora' -AsSecureString
}
if (!$dbPassword.Length) { throw 'Informe a senha do banco.' }
$encoded = [Uri]::EscapeDataString([System.Net.NetworkCredential]::new('', $dbPassword).Password)
$env:DATABASE_URL = "postgresql://postgres.txkqoebezwvseekhbotl:${encoded}@aws-1-sa-east-1.pooler.supabase.com:5432/postgres?sslmode=require"
Remove-Variable dbPassword, encoded
$env:APP_SECRET_KEY = [System.Net.NetworkCredential]::new('', (Get-Content -LiteralPath $keyPath | ConvertTo-SecureString)).Password
$env:APP_ENV = 'staging'
$env:AGENT_ENDPOINT_ALLOWLIST = '{"http://127.0.0.1:8765": ["127.0.0.1/32"]}'
$env:FRONTEND_URL = 'https://timedefora.com.br'
$env:CORS_ORIGINS = $env:FRONTEND_URL
$env:API_PUBLIC_URL = 'https://api.timedefora.com.br'
$env:COOKIE_SECURE = 'true'
$env:REQUIRE_ADMIN_MFA = 'true'
$env:RUN_WORKER = 'true'
$env:ALLOW_DEMO_SALES = 'false'
$env:EMAIL_PROVIDER = 'dev'
# Anexos de suporte: Supabase Storage privado (bucket support-attachments). So ativa se a chave existir.
$storageKeyPath = Join-Path $PSScriptRoot 'supabase-service-role.dpapi'
if (Test-Path -LiteralPath $storageKeyPath) {
    $storageKey = (Get-Content -LiteralPath $storageKeyPath -Raw).Trim() | ConvertTo-SecureString
    $env:SUPABASE_URL = 'https://txkqoebezwvseekhbotl.supabase.co'
    $env:SUPABASE_SERVICE_ROLE_KEY = [System.Net.NetworkCredential]::new('', $storageKey).Password
    $env:SUPABASE_SUPPORT_BUCKET = 'support-attachments'
    Remove-Variable storageKey
}
$smtpKeyPath = Join-Path $PSScriptRoot 'smtp-key.dpapi'
if (Test-Path -LiteralPath $smtpKeyPath) {
    $smtpKey = (Get-Content -LiteralPath $smtpKeyPath -Raw).Trim() | ConvertTo-SecureString
    $env:SMTP_PASSWORD = [System.Net.NetworkCredential]::new('', $smtpKey).Password
    $env:EMAIL_FROM = 'Time de fora <nao-responda@timedefora.com.br>'
    $env:SMTP_HOST = 'smtp-relay.brevo.com'
    $env:SMTP_PORT = '587'
    $env:SMTP_USER = 'c4f967001@smtp-brevo.com'
    $env:EMAIL_PROVIDER = 'smtp'
}
# Destino do aviso de cota de e-mail; arquivo fora do repositorio (sem ele, vai para o superadmin mais antigo).
$env:ALERT_EMAIL = Get-AlertEmail (Join-Path $PSScriptRoot 'alert-email.txt')
$googleIdPath = Join-Path $PSScriptRoot 'google-client-id.txt'
$googleSecretPath = Join-Path $PSScriptRoot 'google-client-secret.dpapi'
if ((Test-Path -LiteralPath $googleIdPath) -and (Test-Path -LiteralPath $googleSecretPath)) {
    $googleSecret = (Get-Content -LiteralPath $googleSecretPath -Raw).Trim() | ConvertTo-SecureString
    $env:GOOGLE_CLIENT_ID = (Get-Content -LiteralPath $googleIdPath -Raw).Trim()
    $env:GOOGLE_CLIENT_SECRET = [System.Net.NetworkCredential]::new('', $googleSecret).Password
}
# Catalogo de titulos PS4/PS5 (MEL-0096): so ativa se id e segredo do IGDB (Twitch) existirem.
$igdbIdPath = Join-Path $PSScriptRoot 'igdb-client-id.txt'
$igdbSecretPath = Join-Path $PSScriptRoot 'igdb-client-secret.dpapi'
if ((Test-Path -LiteralPath $igdbIdPath) -and (Test-Path -LiteralPath $igdbSecretPath)) {
    $igdbSecret = (Get-Content -LiteralPath $igdbSecretPath -Raw).Trim() | ConvertTo-SecureString
    $env:IGDB_CLIENT_ID = (Get-Content -LiteralPath $igdbIdPath -Raw).Trim()
    $env:IGDB_CLIENT_SECRET = [System.Net.NetworkCredential]::new('', $igdbSecret).Password
    $env:TITLE_CATALOG_SOURCE = 'igdb'
}

# TURN da Cloudflare (BUG-0029): so ativa se id da chave e token (DPAPI) existirem.
$turnIdPath = Join-Path $PSScriptRoot 'turn-key-id.txt'
$turnTokenPath = Join-Path $PSScriptRoot 'turn-token.dpapi'
if ((Test-Path -LiteralPath $turnIdPath) -and (Test-Path -LiteralPath $turnTokenPath)) {
    $turnToken = (Get-Content -LiteralPath $turnTokenPath -Raw).Trim() | ConvertTo-SecureString
    $env:CLOUDFLARE_TURN_KEY_ID = (Get-Content -LiteralPath $turnIdPath -Raw).Trim()
    $env:CLOUDFLARE_TURN_API_TOKEN = [System.Net.NetworkCredential]::new('', $turnToken).Password
    $env:TURN_ENABLED = 'true'
    Remove-Variable turnToken
}
# Card 422: chave SO DE LEITURA das estatisticas (uso real do rele). Sem os dois arquivos, vale o calculo por reserva.
$cfAccountPath = Join-Path $PSScriptRoot 'cloudflare-account-id.txt'
$cfAnalyticsPath = Join-Path $PSScriptRoot 'turn-analytics-token.dpapi'
if ((Test-Path -LiteralPath $cfAccountPath) -and (Test-Path -LiteralPath $cfAnalyticsPath)) {
    $cfAnalytics = (Get-Content -LiteralPath $cfAnalyticsPath -Raw).Trim() | ConvertTo-SecureString
    $env:CLOUDFLARE_ACCOUNT_ID = (Get-Content -LiteralPath $cfAccountPath -Raw).Trim()
    $env:CLOUDFLARE_ANALYTICS_API_TOKEN = [System.Net.NetworkCredential]::new('', $cfAnalytics).Password
    Remove-Variable cfAnalytics
}
# BUG-0043: segredo que assina o IP do jogador entre o site (Vercel) e a API; mesmo valor da Vercel.
$ipSecretPath = Join-Path $PSScriptRoot 'client-ip-secret.dpapi'
if (Test-Path -LiteralPath $ipSecretPath) {
    $ipSecret = (Get-Content -LiteralPath $ipSecretPath -Raw).Trim() | ConvertTo-SecureString
    $env:TDF_CLIENT_IP_SECRET = [System.Net.NetworkCredential]::new('', $ipSecret).Password
    Remove-Variable ipSecret
}
# MEL-0105: chave dedicada (HMAC) que impede recadastro de e-mails de contas excluidas. PERMANENTE: nao apagar nem trocar sem manter a versao antiga.
$delKeyPath = Join-Path $PSScriptRoot 'deletion-hmac-key.dpapi'
if (Test-Path -LiteralPath $delKeyPath) {
    $delKey = (Get-Content -LiteralPath $delKeyPath -Raw).Trim() | ConvertTo-SecureString
    $delKeyPlain = [System.Net.NetworkCredential]::new('', $delKey).Password
    $env:DELETION_EMAIL_HMAC_KEYS = (@{ v1 = $delKeyPlain } | ConvertTo-Json -Compress)
    $env:DELETION_EMAIL_HMAC_VERSION = 'v1'
    Remove-Variable delKey, delKeyPlain
}
$env:DB_POOL_MAX_SIZE = '10'
$env:DB_HEARTBEAT_POOL_MAX_SIZE = '1'
$env:DB_POOL_HTTP_503 = 'true'
$env:DB_POOL_TIMEOUT = '5'
$env:DB_POOL_METRICS = 'true'
$env:DB_EGRESS_METRICS = 'true'
$env:TURN_CREDENTIAL_TTL_S = '1800'
$env:PAYMENT_PROVIDER = 'simulated'
$env:MEDIA_DIR = Join-Path $PSScriptRoot 'media'
    # Com -Watch, tenta de novo se a rede ainda nao estiver pronta (boot), em vez de encerrar sem vigia.
    $tentativas = if ($Watch) { 30 } else { 1 }
    for ($t = 1; $t -le $tentativas; $t++) {
        & $python -m app.migrate --status
        if ($LASTEXITCODE -eq 0) { break }
        if ($t -lt $tentativas) { Write-Host "$(Get-Date -Format s) consulta de migracoes falhou (tentativa $t); nova tentativa em 10 s..."; Start-Sleep -Seconds 10 }
    }
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao consultar as migracoes.' }

    } -StartChild {
        Start-Process -FilePath $python -ArgumentList ('"{0}"' -f (Join-Path $PSScriptRoot 'uvicorn_egress.py')) -WorkingDirectory $BackendDirectory -NoNewWindow -PassThru
    }
} finally {
    Remove-Item Env:SMTP_PASSWORD, Env:GOOGLE_CLIENT_SECRET -ErrorAction SilentlyContinue
    Remove-Item Env:DATABASE_URL, Env:APP_SECRET_KEY, Env:SUPABASE_SERVICE_ROLE_KEY -ErrorAction SilentlyContinue
}
