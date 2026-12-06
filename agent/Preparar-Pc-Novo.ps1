# Prepara um PC novo para rodar o agente: instala o Python (se faltar), cria o ambiente do agente,
# instala as bibliotecas e abre o Painel Time de Fora, onde o menu "Instalação" termina o resto.
# Uso: depois de clonar o repositorio, dê duplo clique em Preparar-Pc-Novo.cmd (nesta pasta).
# Nao pede senha de administrador. Pode ser executado de novo: so faz o que falta.
$ErrorActionPreference = 'Stop'
$agentDir = $PSScriptRoot
$here = if ($env:PAINEL_HOME) { $env:PAINEL_HOME } else { Join-Path $env:LOCALAPPDATA 'Timedefora' }
$venv = Join-Path $here 'agent-venv'
$versions = '3.11', '3.12', '3.13'

function Step($t) { Write-Host "`n== $t" -ForegroundColor Cyan }
function Stop-Here($m) { Write-Host "`nPAROU: $m" -ForegroundColor Red; Read-Host 'Pressione Enter para fechar'; exit 1 }
function Find-Python {
    $candidates = @()
    foreach ($v in $versions) { $candidates += , @('py', "-$v") }
    foreach ($v in $versions) { $candidates += , @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python$($v.Replace('.', ''))\python.exe")) }
    $candidates += , @('python')
    foreach ($c in $candidates) {
        try {
            $out = & $c[0] @($c[1..($c.Count)] | Where-Object { $_ }) -c "import sys;print(sys.executable);print('%d.%d'%sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out.Count -ge 2 -and $versions -contains $out[-1] -and $out[-2] -notlike '*WindowsApps*') { return $out[-2] }
        } catch { }
    }
    return $null
}

Step '1/4 Conferindo o computador'
if ([Environment]::OSVersion.Version.Build -lt 22000) { Stop-Here 'Este PC nao e Windows 11. O agente foi validado no Windows 11.' }
if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Stop-Here 'winget nao encontrado. Atualize o "Instalador de Aplicativo" na Microsoft Store.' }
Write-Host 'OK'

Step '2/4 Python 3.11 a 3.13'
$py = Find-Python
if (-not $py) {
    Write-Host 'Instalando o Python 3.11 pelo winget (fonte oficial)...'
    winget install --id Python.Python.3.11 --exact --silent --accept-package-agreements --accept-source-agreements
    $py = Find-Python
    if (-not $py) { Stop-Here 'Python instalado, mas nao encontrado. Feche esta janela e rode de novo.' }
}
Write-Host "OK: $py"

Step '3/4 Ambiente e bibliotecas do agente'
if (-not (Test-Path -LiteralPath (Join-Path $venv 'Scripts\python.exe'))) {
    New-Item -ItemType Directory -Force -Path $here | Out-Null
    & $py -m venv $venv
    if ($LASTEXITCODE -ne 0) { Stop-Here 'Nao foi possivel criar o ambiente Python.' }
}
# vgamepad so serve a rota chiaki-ng e abriria o instalador do driver ViGEmBus: fica de fora.
$req = Join-Path $here 'requirements-agente.txt'
Get-Content -LiteralPath (Join-Path $agentDir 'requirements.txt') | Where-Object { $_ -notmatch '^\s*vgamepad' } | Set-Content -LiteralPath $req -Encoding UTF8
& (Join-Path $venv 'Scripts\python.exe') -m pip install --disable-pip-version-check -r $req
if ($LASTEXITCODE -ne 0) { Stop-Here 'Falha ao instalar as bibliotecas (veja a mensagem acima).' }
Write-Host 'OK'

Step '4/4 Atalho e painel'
$desktop = [Environment]::GetFolderPath('Desktop')
$lnk = Join-Path $desktop 'Painel Time de Fora.lnk'
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($lnk)
$s.TargetPath = 'powershell.exe'
$s.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $agentDir 'painel\Abrir-Painel.ps1')`""
$s.WorkingDirectory = $agentDir
$s.Save()
Write-Host 'Atalho "Painel Time de Fora" criado na area de trabalho.'
& (Join-Path $agentDir 'painel\Abrir-Painel.ps1')
Write-Host "`nPronto. No painel, abra o menu Instalacao e clique em Verificar agora." -ForegroundColor Green
