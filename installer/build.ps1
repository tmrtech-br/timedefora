param([switch]$SkipTests)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if (!(Test-Path '.venv\Scripts\python.exe')) {
        & py -3.11 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 necessario para compilar.' }
    }
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    & $python -m pip install -r requirements-installer.txt --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw 'Falha nas dependencias do instalador.' }
    if (!$SkipTests) {
        & $python -m pytest tests -q
        if ($LASTEXITCODE -ne 0) { throw 'Testes do instalador falharam.' }
    }
    & $python -m PyInstaller --noconfirm --clean --onefile --windowed --name TimeDeFora-Instalar --paths .. --add-data 'register-startup.ps1:installer' --add-data 'start-system.ps1:installer' --add-data 'firewall.ps1:installer' launch.py
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao gerar executavel.' }
    Get-FileHash -Algorithm SHA256 'dist\TimeDeFora-Instalar.exe'
} finally { Pop-Location }
