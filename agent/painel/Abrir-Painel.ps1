# Abre o painel do Time de Fora: sobe o servidor do painel (se preciso, sem janela) e abre a janela dele.
# O servidor é leve e só trabalha quando a janela está aberta consultando. Fechar a janela não para nenhum serviço.
$ErrorActionPreference = 'Stop'
$here = if ($env:PAINEL_HOME) { $env:PAINEL_HOME } else { Join-Path $env:LOCALAPPDATA 'Timedefora' }
$agentDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pythonw = Join-Path $here 'agent-venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $pythonw)) { $pythonw = Join-Path $here 'agent-venv\Scripts\python.exe' }
$null = Start-Process -FilePath $pythonw -ArgumentList '-m', 'painel', '--abrir' -WorkingDirectory $agentDir -WindowStyle Hidden
