# Cria ou atualiza os atalhos do Painel Time de Fora (Menu Iniciar / Pesquisa do Windows e Área de Trabalho)
# usando o ícone multi-tamanho em agent/painel/assets/painel.ico.
$ErrorActionPreference = 'Stop'
$painelDir = $PSScriptRoot
$agentDir = (Resolve-Path (Join-Path $painelDir '..')).Path
$ico = Join-Path $painelDir 'assets\painel.ico'
$genScript = Join-Path $agentDir 'gerar_icone_painel.py'

if (!(Test-Path -LiteralPath $ico) -and (Test-Path -LiteralPath $genScript)) {
    $here = if ($env:PAINEL_HOME) { $env:PAINEL_HOME } else { Join-Path $env:LOCALAPPDATA 'Timedefora' }
    $py = Join-Path $here 'agent-venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $py)) { $py = Join-Path $agentDir '..\backend\.venv\Scripts\python.exe' }
    if (!(Test-Path -LiteralPath $py)) { $py = 'python' }
    & $py $genScript | Out-Null
}

$abrirScript = Join-Path $painelDir 'Abrir-Painel.ps1'
$shell = New-Object -ComObject WScript.Shell
$destinos = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'Painel Time de Fora.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Painel Time de Fora.lnk')
)

foreach ($lnkPath in $destinos) {
    $dir = Split-Path -Parent $lnkPath
    if ($dir -and !(Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $sc = $shell.CreateShortcut($lnkPath)
    $sc.TargetPath = 'powershell.exe'
    $sc.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$abrirScript`""
    $sc.WorkingDirectory = $agentDir
    $sc.Description = 'Painel do Time de Fora'
    if (Test-Path -LiteralPath $ico) { $sc.IconLocation = "$ico,0" }
    $sc.Save()
}
