"""MEL-0136: conexões do banco direto do painel local, para quando o site e o painel web estiverem fora do ar.

Não passa pela API: abre uma conexão própria (pooler em modo transação, porta 6543, que não disputa as
15 vagas do modo sessão) com a senha guardada em db-password.dpapi, usando o Python da API.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from .services import HOME

WORKER = Path(__file__).with_name('banco_worker.py')
TIMEOUT_S = 40
_URL_LINE = re.compile(r'\$env:DATABASE_URL\s*=\s*"postgresql://([^:]+):\$\{encoded\}@([^:/]+):\d+/([^"?]+)')
_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def _python() -> Path:
    return HOME / 'api-venv' / 'Scripts' / 'python.exe'


def parse_launcher(text: str) -> tuple[str, str, str] | None:
    """Usuário, host e banco do Iniciar-Api.ps1, para não duplicar a configuração."""
    found = _URL_LINE.search(text)
    return (found.group(1), found.group(2), found.group(3)) if found else None


def build_url(user: str, host: str, database: str, password: str) -> str:
    return f'postgresql://{user}:{quote(password, safe="")}@{host}:6543/{database}?sslmode=require'


def _password() -> str:
    path = HOME / 'db-password.dpapi'
    command = ("(Get-Content -LiteralPath $env:DPAPI_FILE -Raw).Trim() | ConvertTo-SecureString | "
               "ForEach-Object { [System.Net.NetworkCredential]::new('', $_).Password }")
    out = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', command], capture_output=True,
                         text=True, timeout=20, env={**os.environ, 'DPAPI_FILE': str(path)}, creationflags=_NO_WINDOW)
    value = out.stdout.strip()
    if out.returncode or not value:
        raise RuntimeError('Não foi possível ler a senha do banco (db-password.dpapi).')
    return value


def _run(action: str, minutes: int | None = None) -> dict:
    python, launcher = _python(), HOME / 'Iniciar-Api.ps1'
    if not python.is_file() or not launcher.is_file():
        return {'ok': False, 'erro': 'Instalação da API não encontrada neste computador.'}
    parsed = parse_launcher(launcher.read_text(encoding='utf-8-sig', errors='replace'))
    if parsed is None:
        return {'ok': False, 'erro': 'Não encontrei o endereço do banco no Iniciar-Api.ps1.'}
    try:
        url = build_url(*parsed, _password())
    except (RuntimeError, subprocess.SubprocessError) as error:
        return {'ok': False, 'erro': str(error)}
    args = [str(python), '-I', str(WORKER), action] + ([str(int(minutes))] if minutes is not None else [])
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT_S, creationflags=_NO_WINDOW,
                             env={**os.environ, 'DATABASE_URL': url})
        return json.loads(out.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {'ok': False, 'erro': 'O banco não respondeu a tempo.'}
    except (ValueError, IndexError):
        return {'ok': False, 'erro': 'Resposta inesperada ao consultar o banco.'}


def consultar() -> dict:
    return _run('status')


def liberar(minutos) -> dict:
    try:
        minutes = int(minutos)
    except (TypeError, ValueError):
        minutes = 10
    return _run('release', max(2, min(120, minutes)))
