<#
.SYNOPSIS
    Executa o ambiente de teste LOCAL equivalente ao .github/workflows/ci.yml.
.DESCRIPTION
    Atalho Windows para scripts/ci_local.py. Usa Python 3.12 (ou fallback 3.11/3.14 apenas
    para bootstrap — o script cria e executa os testes no venv 3.12 proprio).
    Nunca toca producao (E:\LocadoraOnline\locaplay, %LOCALAPPDATA%\Timedefora),
    nunca usa portas 8000/8765/5432/5433 e recusa/pausa com sessao de jogo ativa.
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1 -SetupOnly
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci-local.ps1 -Only unit,frontend
#>
param(
    [switch]$SetupOnly,
    [string]$Only,
    [int]$PgPort,
    [string]$PgBin,
    [string]$PythonExe,
    [string]$TestHome,
    [switch]$ReinstallDeps,
    [switch]$NoDownloadPg,
    [switch]$NoPause,
    [double]$DuringPollSeconds,
    [switch]$ConfirmUnverifiedSession,
    [string]$JsonReport
)

$ErrorActionPreference = 'Stop'
$scriptPy = Join-Path $PSScriptRoot 'ci_local.py'

$pyArgs = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    $launcher = 'py'
    $null = & py -3.12 -c "import sys" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pyArgs += '-3.12'
    }
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $launcher = 'python'
} else {
    throw 'Python nao encontrado. Instale Python 3.12 (winget install --id Python.Python.3.12 -e).'
}

$pyArgs += $scriptPy
if ($SetupOnly) { $pyArgs += '--setup-only' }
if ($Only) { $pyArgs += @('--only', $Only) }
if ($PSBoundParameters.ContainsKey('PgPort')) { $pyArgs += @('--pg-port', "$PgPort") }
if ($PgBin) { $pyArgs += @('--pg-bin', $PgBin) }
if ($PythonExe) { $pyArgs += @('--python', $PythonExe) }
if ($TestHome) { $pyArgs += @('--test-home', $TestHome) }
if ($ReinstallDeps) { $pyArgs += '--reinstall-deps' }
if ($NoDownloadPg) { $pyArgs += '--no-download-pg' }
if ($NoPause) { $pyArgs += '--no-pause' }
if ($PSBoundParameters.ContainsKey('DuringPollSeconds')) { $pyArgs += @('--during-poll-seconds', "$DuringPollSeconds") }
if ($ConfirmUnverifiedSession) { $pyArgs += '--confirm-unverified-session' }
if ($JsonReport) { $pyArgs += @('--json-report', $JsonReport) }

& $launcher @pyArgs
exit $LASTEXITCODE
