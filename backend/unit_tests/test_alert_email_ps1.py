"""PR 650: alert-email.txt ausente, vazio ou inválido nunca pode impedir a partida da API."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

OPS = Path(__file__).resolve().parents[2] / 'scripts' / 'ops'
SHELLS = [s for s in (shutil.which('pwsh'), shutil.which('powershell')) if s]


def _run(shell, path):
    # Mesmo ErrorActionPreference do Iniciar-Api.ps1; 'BOOT' prova que o script seguiu adiante.
    script = (f"$ErrorActionPreference = 'Stop'; . '{OPS / 'Api-Supervisor.ps1'}'; $env:ALERT_EMAIL = 'herdado@x.com'; "
              f"$env:ALERT_EMAIL = Get-AlertEmail '{path}'; Write-Output \"BOOT=[$env:ALERT_EMAIL]\"")
    env = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}
    return subprocess.run([shell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script],
                          capture_output=True, text=True, errors='replace', timeout=60, env=env)


@pytest.mark.skipif(not SHELLS, reason='sem PowerShell')
@pytest.mark.parametrize('shell', SHELLS)
@pytest.mark.parametrize('content,expected', [
    (None, ''), ('', ''), ('  \r\n', ''), ('sem-arroba', ''), ('a@b.com\r\nc@d.com\r\n', ''),
    ('  alerta@exemplo.com\r\n', 'alerta@exemplo.com')])
def test_arquivo_de_alerta_nunca_derruba_a_partida(shell, content, expected, tmp_path):
    path = tmp_path / 'alert-email.txt'
    if content is not None:
        path.write_bytes(content.encode())
    out = _run(shell, path)
    assert out.returncode == 0, out.stderr
    assert f'BOOT=[{expected}]' in out.stdout
    assert ('alert-email.txt' in out.stdout + out.stderr) == (not expected)     # aviso em log


def test_iniciar_api_usa_a_leitura_protegida():
    text = (OPS / 'Iniciar-Api.ps1').read_text(encoding='utf-8-sig')
    assert "$env:ALERT_EMAIL = Get-AlertEmail (Join-Path $PSScriptRoot 'alert-email.txt')" in text
