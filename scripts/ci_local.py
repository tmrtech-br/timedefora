#!/usr/bin/env python3
"""Ambiente de teste LOCAL equivalente ao .github/workflows/ci.yml (Time de Fora).

Executa no mesmo PC de producao (Windows 11) com isolamento total:
- Sobe PostgreSQL 16 descartavel em porta propria (nunca 8000, 8765, 8770, 5432, 5433) e
  diretorio temporario; encerra apenas os processos que ele proprio iniciou.
- Nunca altera producao (E:\\LocadoraOnline\\locaplay, %LOCALAPPDATA%\\Timedefora),
  nunca le segredos de producao (.env, .dpapi, config.json) e nunca usa banco de producao.
- Verifica sessao de jogo ativa somente por leitura antes de iniciar e entre etapas:
  recusa iniciar ou pausa entre etapas se houver sessao ativa; se nao conseguir verificar,
  avisa e exige confirmacao explicita.
- Usa venv Python 3.12 proprio em %LOCALAPPDATA%\\TimedeforaTest\\venv (versao do CI,
  com pycryptodomex/Cryptodome) sem tocar nos venvs de producao.
- Etapas exclusivas de Linux (ex.: libJerasure / FEC independente) aparecem como
  NAO COBERTA, nunca como PASSOU.

Somente biblioteca padrao Python (3.11+) para bootstrap; os testes rodam no venv 3.12.
"""
from __future__ import annotations

import argparse
import ctypes.util
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

WIN = os.name == 'nt'
if WIN:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass

REPO_ROOT = Path(__file__).resolve().parents[1]
CI_PYTHON_VERSION = '3.12'
CI_NODE_MAJOR = 20
CI_PG_MAJOR = '16'
PORTABLE_PG_VERSION = '16.11-1'
PORTABLE_PG_URL = (
    f'https://get.enterprisedb.com/postgresql/'
    f'postgresql-{PORTABLE_PG_VERSION}-windows-x64-binaries.zip'
)

# Portas de producao e portas padrao de banco local: nunca reutilizadas.
FORBIDDEN_PORTS = frozenset({8000, 8765, 8770, 5432, 5433})
DEFAULT_PG_PORT = 55495
PG_PORT_SEARCH_START = 55495
PG_PORT_SEARCH_END = 55999

# Variaveis de ambiente sensiveis removidas antes de lancar qualquer subprocesso de teste.
SENSITIVE_ENV_PREFIXES = (
    'SUPABASE_', 'MP_', 'MERCADOPAGO_', 'SMTP_', 'RESEND_', 'GOOGLE_CLIENT_',
    'CLOUDFLARE_', 'CF_', 'TRELLO_', 'OPENAI_', 'ANTHROPIC_', 'GEMINI_',
    'TURN_', 'PSN_', 'ADMIN_PASSWORD', 'APP_SECRET_KEY', 'DELETION_EMAIL_HMAC',
)
SENSITIVE_ENV_EXACT = frozenset({
    'DATABASE_URL', 'TEST_DATABASE_URL', 'BUG261_TEST_DATABASE_URL',
    'MEL0133_TEST_DSN', 'DIRECT_DATABASE_URL', 'PROD_DATABASE_URL',
    'GH_TOKEN', 'GITHUB_TOKEN',
})

STREAMING_PROC_HINTS = ('chiaki', 'remoteplay', 'psremote', 'ffmpeg')
AGENT_PROC_HINT = 'consoleagent'

EXIT_OK = 0
EXIT_TEST_FAILED = 1
EXIT_ENV_ERROR = 2
EXIT_ACTIVE_SESSION = 20
EXIT_UNVERIFIED_SESSION = 21

STATUS_PASS = 'PASSOU'
STATUS_FAIL = 'FALHOU'
STATUS_NOT_COVERED = 'NAO COBERTA'
STATUS_CANCELLED = 'CANCELADA'


@dataclass
class SessionCheckResult:
    status: str  # 'idle', 'active', 'unknown'
    reasons: list[str] = field(default_factory=list)
    prod_running: bool = False
    details: dict = field(default_factory=dict)


@dataclass
class StageResult:
    key: str
    name: str
    status: str
    duration_s: float = 0.0
    detail: str = ''
    tests_total: int | None = None
    tests_failed: int | None = None
    tests_skipped: int | None = None


def log(msg: str) -> None:
    stamp = time.strftime('%H:%M:%S')
    print(f'[{stamp}] {msg}', flush=True)


def default_test_home() -> Path:
    override = os.environ.get('TDF_TEST_HOME', '').strip()
    if override:
        return Path(override)
    if WIN:
        local = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
        return Path(local) / 'TimedeforaTest'
    return Path.home() / '.local' / 'share' / 'timedefora-test'


def _norm_path(p: Path) -> str:
    try:
        return str(p.resolve()).casefold()
    except OSError:
        return str(p).casefold()


def assert_safe_paths(repo_root: Path, test_home: Path) -> None:
    """Recusa executar dentro da pasta de producao ou gravar no diretorio de producao."""
    repo_norm = _norm_path(repo_root)
    home_norm = _norm_path(test_home)
    prod_repo = _norm_path(Path(r'E:\LocadoraOnline\locaplay'))
    if repo_norm == prod_repo or repo_norm.endswith(r'\locaplay'):
        raise RuntimeError(
            f'Execucao recusada em pasta de producao ({repo_root}). '
            'Use um git worktree isolado sob E:\\LocadoraOnline\\_worktrees.'
        )
    local_app = os.environ.get('LOCALAPPDATA', '')
    if local_app:
        prod_tdf = _norm_path(Path(local_app) / 'Timedefora')
        if home_norm == prod_tdf or home_norm.startswith(prod_tdf + os.sep):
            raise RuntimeError(
                f'TDF_TEST_HOME ({test_home}) nao pode coincidir com o diretorio de producao ({prod_tdf}).'
            )
    if home_norm == prod_repo or home_norm.startswith(prod_repo + os.sep):
        raise RuntimeError(f'TDF_TEST_HOME ({test_home}) nao pode ficar dentro da pasta de producao.')


def validate_port(port: int) -> int:
    if port in FORBIDDEN_PORTS:
        raise ValueError(f'Porta {port} proibida (reservada a producao ou PostgreSQL padrao).')
    if not (1024 <= port <= 65535):
        raise ValueError(f'Porta {port} fora da faixa valida (1024..65535).')
    return port


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(('127.0.0.1', port)) == 0


def choose_pg_port(preferred: int | None = None) -> int:
    if preferred is not None:
        validate_port(preferred)
        if port_in_use(preferred):
            raise RuntimeError(f'Porta PostgreSQL {preferred} ja esta em uso.')
        return preferred
    for port in range(PG_PORT_SEARCH_START, PG_PORT_SEARCH_END + 1):
        if port in FORBIDDEN_PORTS:
            continue
        if not port_in_use(port):
            return port
    raise RuntimeError('Nenhuma porta livre encontrada para o PostgreSQL descartavel.')


def sanitized_base_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Cria ambiente limpo sem herdar segredos ou DSNs de producao."""
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if ku in SENSITIVE_ENV_EXACT:
            continue
        if any(ku.startswith(prefix) for prefix in SENSITIVE_ENV_PREFIXES):
            continue
        env[k] = v
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['APP_ENV'] = 'test'
    env['PAYMENT_PROVIDER'] = 'simulated'
    env['EMAIL_PROVIDER'] = 'dev'
    env['RUN_WORKER'] = 'false'
    env['APP_SECRET_KEY'] = 'local-ci-disposable-secret-key-not-production-0000'
    env['SUPABASE_URL'] = ''
    env['SUPABASE_SERVICE_ROLE_KEY'] = ''
    if extra:
        env.update(extra)
    return env


# ------------------------------------------------------------------ Verificacao somente leitura de sessao ativa

def _probe_http_alive(url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except urllib.error.HTTPError as exc:
        return 200 <= exc.code < 500
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _probe_nvidia_smi(runner=subprocess.run) -> dict:
    if not shutil.which('nvidia-smi'):
        return {'available': False, 'nvenc_sessions': None, 'nvenc_util_pct': None, 'reason': 'nvidia-smi ausente'}
    try:
        res = runner(
            [
                'nvidia-smi',
                '--query-gpu=encoder.stats.sessionCount,utilization.encoder',
                '--format=csv,noheader,nounits',
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=4,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return {'available': False, 'nvenc_sessions': None, 'nvenc_util_pct': None, 'reason': 'nvidia-smi falhou'}
        sessions_total = 0
        util_max = 0.0
        parsed_any = False
        for line in res.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(',')]
            if len(parts) < 2:
                continue
            try:
                sessions_total += int(float(parts[0]))
                parsed_any = True
            except ValueError:
                pass
            try:
                util_max = max(util_max, float(parts[1]))
            except ValueError:
                pass
        if not parsed_any:
            return {'available': False, 'nvenc_sessions': None, 'nvenc_util_pct': None, 'reason': 'nvidia-smi sem contagem NVENC'}
        return {'available': True, 'nvenc_sessions': sessions_total, 'nvenc_util_pct': util_max}
    except Exception as exc:
        return {'available': False, 'nvenc_sessions': None, 'nvenc_util_pct': None, 'reason': f'nvidia-smi erro: {exc}'}


def _probe_processes_readonly(runner=subprocess.run) -> dict:
    """Inspecao somente leitura de processos de streaming e sockets UDP do ConsoleAgent."""
    try:
        import psutil  # type: ignore
    except ImportError:
        psutil = None

    if psutil is not None:
        streaming = []
        agent_pids = []
        agent_udp = 0
        try:
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    name = (proc.info.get('name') or '').lower()
                    cmd = ' '.join(proc.info.get('cmdline') or []).lower()
                    if any(h in name or h in cmd for h in STREAMING_PROC_HINTS):
                        streaming.append({'pid': proc.info['pid'], 'name': proc.info.get('name')})
                    if AGENT_PROC_HINT in cmd:
                        agent_pids.append(proc.info['pid'])
                        try:
                            conns = proc.net_connections(kind='udp')
                            agent_udp += sum(
                                1 for cn in conns
                                if cn.raddr or (cn.laddr and cn.laddr.port not in (0, 8765, 8770))
                            )
                        except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                            pass
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
            return {
                'available': True,
                'streaming_processes': streaming,
                'agent_pids': agent_pids,
                'consoleagent_udp_sockets': agent_udp,
            }
        except Exception as exc:
            return {'available': False, 'reason': f'psutil falhou: {exc}'}

    if not WIN:
        try:
            res = runner(['ps', '-eo', 'pid,comm,args'], capture_output=True, text=True, timeout=5)
            if res.returncode != 0:
                return {'available': False, 'reason': 'ps falhou'}
            streaming = []
            agent_pids = []
            for line in res.stdout.splitlines()[1:]:
                low = line.lower()
                parts = line.split(None, 2)
                if len(parts) < 2 or not parts[0].isdigit():
                    continue
                pid = int(parts[0])
                if any(h in low for h in STREAMING_PROC_HINTS):
                    streaming.append({'pid': pid, 'name': parts[1]})
                if AGENT_PROC_HINT in low:
                    agent_pids.append(pid)
            return {
                'available': True,
                'streaming_processes': streaming,
                'agent_pids': agent_pids,
                'consoleagent_udp_sockets': 0,
            }
        except Exception as exc:
            return {'available': False, 'reason': f'ps erro: {exc}'}

    # Fallback Windows somente leitura sem psutil: CIM + netstat
    try:
        ps_cmd = (
            'Get-CimInstance Win32_Process | '
            'Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress'
        )
        res = runner(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', ps_cmd],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if res.returncode != 0 or not res.stdout.strip():
            return {'available': False, 'reason': 'Get-CimInstance Win32_Process falhou'}
        raw = json.loads(res.stdout)
        items = raw if isinstance(raw, list) else [raw]
        streaming = []
        agent_pids: set[int] = set()
        for item in items:
            pid = item.get('ProcessId')
            name = (item.get('Name') or '').lower()
            cmd = (item.get('CommandLine') or '').lower()
            if any(h in name or h in cmd for h in STREAMING_PROC_HINTS):
                streaming.append({'pid': pid, 'name': item.get('Name')})
            if AGENT_PROC_HINT in cmd and isinstance(pid, int):
                agent_pids.add(pid)
        agent_udp = 0
        if agent_pids:
            ns = runner(
                ['netstat', '-ano', '-p', 'UDP'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=5,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            if ns.returncode == 0:
                for line in ns.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 4 and parts[0].upper() == 'UDP' and parts[-1].isdigit():
                        if int(parts[-1]) in agent_pids:
                            port_str = parts[1].rsplit(':', 1)[-1]
                            if port_str.isdigit() and int(port_str) not in (0, 8765, 8770):
                                agent_udp += 1
        return {
            'available': True,
            'streaming_processes': streaming,
            'agent_pids': sorted(agent_pids),
            'consoleagent_udp_sockets': agent_udp,
        }
    except Exception as exc:
        return {'available': False, 'reason': f'inspecao Windows falhou: {exc}'}


def _probe_agent_logs_readonly(log_dir: Path | None = None, fresh_seconds: int = 180) -> dict:
    """Leitura somente leitura da cauda do log mais recente do ConsoleAgent (sem segredos)."""
    if log_dir is None:
        base = os.environ.get('LOCALAPPDATA', '')
        log_dir = Path(base) / 'Timedefora' / 'logs' if base else None
    if not log_dir or not log_dir.is_dir():
        return {'available': False, 'active_log_sessions': 0, 'reason': 'pasta de logs do agente ausente'}
    try:
        candidates = [
            p for p in log_dir.glob('agent-*.log')
            if not p.name.endswith(('.out.log', '.err.log')) and p.is_file()
        ]
        # Preferir o log nao vazio mais recente; se todos estiverem vazios, usar o mais recente.
        non_empty = [p for p in candidates if p.stat().st_size > 0]
        ordered = sorted(non_empty or candidates, key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError as exc:
        return {'available': False, 'active_log_sessions': 0, 'reason': f'erro ao listar logs: {exc}'}
    if not ordered:
        return {'available': False, 'active_log_sessions': 0, 'reason': 'nenhum agent-*.log encontrado'}
    latest = ordered[0]
    try:
        st = latest.stat()
        age = time.time() - st.st_mtime
        if age > fresh_seconds or st.st_size == 0:
            return {'available': True, 'log_file': latest.name, 'log_age_s': round(age, 1), 'active_log_sessions': 0}
        with latest.open('rb') as fh:
            fh.seek(max(0, st.st_size - 65536))
            tail = fh.read().decode('utf-8', errors='replace')
    except OSError as exc:
        return {'available': False, 'active_log_sessions': 0, 'reason': f'erro ao ler log: {exc}'}

    active = 0
    for line in tail.splitlines()[-300:]:
        low = line.lower()
        if (
            'event=remoteplay.session_start' in low
            or 'event=webrtc.session_start' in low
            or 'event=stream.started' in low
        ):
            active += 1
        elif (
            'event=remoteplay.session_stop' in low
            or 'event=connection.stop_finished' in low
            or 'event=stop.finished' in low
        ):
            active = max(0, active - 1)
    return {
        'available': True,
        'log_file': latest.name,
        'log_age_s': round(age, 1),
        'active_log_sessions': active,
    }


def check_active_game_session(
    *,
    http_probe=_probe_http_alive,
    nvidia_probe=_probe_nvidia_smi,
    proc_probe=_probe_processes_readonly,
    log_probe=_probe_agent_logs_readonly,
) -> SessionCheckResult:
    """Verifica somente por leitura se ha sessao de jogo ativa no host.

    Fail-closed: se nao for possivel verificar com confianca, retorna status='unknown'.
    """
    api_up = bool(http_probe('http://127.0.0.1:8000/health'))
    agent_up = bool(http_probe('http://127.0.0.1:8765/'))
    gpu = nvidia_probe()
    procs = proc_probe()
    logs = log_probe()

    prod_running = api_up or agent_up or bool(procs.get('agent_pids'))
    details = {
        'api_8000_up': api_up,
        'agent_8765_up': agent_up,
        'gpu': gpu,
        'procs': procs,
        'logs': logs,
    }

    active_reasons: list[str] = []
    if gpu.get('available') and (gpu.get('nvenc_sessions') or 0) > 0:
        active_reasons.append(f"NVENC ativo ({gpu['nvenc_sessions']} sessao(oes))")
    if procs.get('available') and procs.get('streaming_processes'):
        names = ', '.join(str(p.get('name')) for p in procs['streaming_processes'][:5])
        active_reasons.append(f'processo(s) de streaming ativo(s): {names}')
    if procs.get('available') and int(procs.get('consoleagent_udp_sockets') or 0) >= 2:
        active_reasons.append(f"ConsoleAgent com {procs['consoleagent_udp_sockets']} sockets UDP de midia")
    if logs.get('available') and int(logs.get('active_log_sessions') or 0) > 0:
        active_reasons.append(f"log do ConsoleAgent indica {logs['active_log_sessions']} sessao(oes) ativa(s)")

    if active_reasons:
        return SessionCheckResult(status='active', reasons=active_reasons, prod_running=prod_running, details=details)

    unknown_reasons: list[str] = []
    if not procs.get('available'):
        unknown_reasons.append(f"inspecao de processos indisponivel ({procs.get('reason', 'sem detalhe')})")
    if prod_running and not gpu.get('available') and not logs.get('available'):
        unknown_reasons.append(
            f"producao ativa mas NVENC ({gpu.get('reason', '?')}) e logs do agente ({logs.get('reason', '?')}) indisponiveis"
        )
    if unknown_reasons:
        return SessionCheckResult(status='unknown', reasons=unknown_reasons, prod_running=prod_running, details=details)

    return SessionCheckResult(status='idle', reasons=[], prod_running=prod_running, details=details)


def enforce_session_guard(
    *,
    stage_label: str,
    before_start: bool,
    confirm_unverified: bool,
    allow_pause: bool,
    pause_poll_seconds: int = 15,
    pause_timeout_seconds: int = 1800,
    checker=check_active_game_session,
    input_fn=input,
    is_tty: bool | None = None,
    sleep_fn=time.sleep,
) -> tuple[bool, bool]:
    """Aplica protecao de sessao ativa.

    Retorna (pode_prosseguir, confirm_unverified_atualizado).
    """
    if is_tty is None:
        is_tty = bool(sys.stdin and sys.stdin.isatty())

    res = checker()
    if res.status == 'idle':
        return True, confirm_unverified

    if res.status == 'unknown':
        reason_text = '; '.join(res.reasons)
        log(f'AVISO [{stage_label}]: nao foi possivel verificar se ha sessao de jogo ativa ({reason_text}).')
        if confirm_unverified:
            log('Prosseguindo por confirmacao explicita (--confirm-unverified-session).')
            return True, True
        if is_tty:
            ans = input_fn(
                'Digite CONFIRMAR para prosseguir sem verificacao completa de sessao ativa (qualquer outra entrada cancela): '
            ).strip()
            if ans == 'CONFIRMAR':
                log('Confirmacao explicita recebida no terminal.')
                return True, True
        log('Execucao recusada por seguranca. Passe --confirm-unverified-session apenas se tiver certeza de que nao ha jogador ativo.')
        return False, confirm_unverified

    # status == 'active'
    reason_text = '; '.join(res.reasons)
    if before_start or not allow_pause:
        log(f'BLOQUEADO [{stage_label}]: sessao de jogo ativa detectada ({reason_text}). Nao iniciando testes.')
        return False, confirm_unverified

    log(f'PAUSADO antes de [{stage_label}]: sessao de jogo ativa detectada ({reason_text}). Aguardando encerrar...')
    deadline = time.monotonic() + max(1, pause_timeout_seconds)
    while time.monotonic() < deadline:
        sleep_fn(max(1, pause_poll_seconds))
        res = checker()
        if res.status == 'idle':
            log(f'Sessao encerrada; retomando [{stage_label}].')
            return True, confirm_unverified
        if res.status == 'unknown':
            log(f'AVISO durante pausa: verificacao ficou indisponivel ({"; ".join(res.reasons)}).')
            if confirm_unverified:
                return True, True
            return False, confirm_unverified
        log(f'Ainda ha sessao ativa ({"; ".join(res.reasons)}); aguardando...')

    log(f'Tempo limite de pausa ({pause_timeout_seconds}s) atingido com sessao ativa; cancelando etapas restantes.')
    return False, confirm_unverified


# ------------------------------------------------------------------ Descoberta e preparo de Python 3.12 e PostgreSQL 16

def _python_version_of(exe: Path) -> tuple[int, int, int] | None:
    if not exe.is_file():
        return None
    try:
        r = subprocess.run(
            [str(exe), '-c', 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}")'],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        if r.returncode != 0:
            return None
        parts = r.stdout.strip().split('.')
        return int(parts[0]), int(parts[1]), int(parts[2])
    except Exception:
        return None


def find_ci_python(explicit: str | None = None, config: dict | None = None) -> tuple[Path, str]:
    """Localiza Python 3.12 (versao do CI), evitando worktrees temporarios e venvs de producao."""
    want = tuple(int(x) for x in CI_PYTHON_VERSION.split('.'))
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get('TDF_TEST_PYTHON'):
        candidates.append(Path(os.environ['TDF_TEST_PYTHON']))
    if config and config.get('python_exe'):
        candidates.append(Path(config['python_exe']))

    if WIN:
        # Primeiro caminhos oficiais instalados no usuario/sistema (estaveis, fora de _worktrees)
        local_app = os.environ.get('LOCALAPPDATA', '')
        if local_app:
            candidates.append(Path(local_app) / 'Programs' / 'Python' / 'Python312' / 'python.exe')
        candidates.append(Path(r'C:\Program Files\Python312\python.exe'))
        # py launcher (-3.12)
        if shutil.which('py'):
            try:
                r = subprocess.run(
                    ['py', f'-{CI_PYTHON_VERSION}', '-c', 'import sys; print(sys.executable)'],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
                if r.returncode == 0 and r.stdout.strip():
                    found = Path(r.stdout.strip())
                    if '_worktrees' not in str(found).lower():
                        candidates.append(found)
            except Exception:
                pass
    else:
        for name in (f'python{CI_PYTHON_VERSION}', 'python3', 'python'):
            w = shutil.which(name)
            if w:
                candidates.append(Path(w))

    seen: set[str] = set()
    for cand in candidates:
        key = _norm_path(cand)
        if key in seen:
            continue
        seen.add(key)
        ver = _python_version_of(cand)
        if ver and ver[:2] == want:
            return cand, f'{ver[0]}.{ver[1]}.{ver[2]}'

    raise RuntimeError(
        f'Python {CI_PYTHON_VERSION} (versao do CI) nao encontrado. '
        'Instale sem alterar o PATH de producao:\n'
        '  winget install --id Python.Python.3.12 -e --silent --override '
        '"/quiet InstallAllUsers=0 PrependPath=0 Include_launcher=0 Include_test=0"'
    )


def _is_valid_pg_bin(directory: Path) -> bool:
    suffix = '.exe' if WIN else ''
    return all((directory / f'{tool}{suffix}').is_file() for tool in ('initdb', 'pg_ctl', 'postgres', 'psql', 'pg_isready'))


def _pg_version_of(pg_bin: Path) -> str:
    suffix = '.exe' if WIN else ''
    try:
        r = subprocess.run(
            [str(pg_bin / f'postgres{suffix}'), '--version'],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return 'desconhecida'


def download_portable_postgres(test_home: Path) -> Path:
    """Baixa binarios portateis oficiais do PostgreSQL 16 (sem admin e sem servico Windows)."""
    if not WIN:
        raise RuntimeError('Download automatico portatil suportado apenas no Windows. Instale postgresql-16 no sistema.')
    target_dir = test_home / 'pgsql'
    bin_dir = target_dir / 'bin'
    if _is_valid_pg_bin(bin_dir):
        return bin_dir

    dl_dir = test_home / '_download'
    dl_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dl_dir / f'postgresql-{PORTABLE_PG_VERSION}-windows-x64-binaries.zip'
    stage_dir = dl_dir / 'extract'
    try:
        log(f'Baixando PostgreSQL {PORTABLE_PG_VERSION} portatil (EDB oficial, sem servico Windows)...')
        req = urllib.request.Request(PORTABLE_PG_URL, headers={'User-Agent': 'TimeDeFora-LocalCI/1.0'})
        with urllib.request.urlopen(req, timeout=300) as resp, zip_path.open('wb') as out:
            shutil.copyfileobj(resp, out, 1024 * 1024)
        log('Extraindo binarios portateis do PostgreSQL...')
        if stage_dir.exists():
            shutil.rmtree(stage_dir)
        stage_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            stage_resolved = stage_dir.resolve()
            for info in zf.infolist():
                dest = (stage_dir / info.filename).resolve()
                if not dest.is_relative_to(stage_resolved):
                    raise RuntimeError('Arquivo zip do PostgreSQL contem caminho invalido.')
            zf.extractall(stage_dir)
        extracted_pgsql = stage_dir / 'pgsql'
        if not _is_valid_pg_bin(extracted_pgsql / 'bin'):
            raise RuntimeError('Binarios do PostgreSQL nao encontrados apos extracao.')
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.move(str(extracted_pgsql), str(target_dir))
        log(f'PostgreSQL portatil pronto em {bin_dir}')
        return bin_dir
    finally:
        shutil.rmtree(dl_dir, ignore_errors=True)


def find_or_install_pg_bin(
    test_home: Path,
    explicit: str | None = None,
    config: dict | None = None,
    allow_download: bool = True,
) -> tuple[Path, str]:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    for var in ('TDF_TEST_PG_BIN', 'PG_BIN'):
        if os.environ.get(var):
            candidates.append(Path(os.environ[var]))
    if config and config.get('pg_bin'):
        candidates.append(Path(config['pg_bin']))
    candidates.append(test_home / 'pgsql' / 'bin')

    if WIN:
        pf = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'PostgreSQL'
        # Preferir PostgreSQL 16 (versao do CI), depois outras versoes instaladas
        candidates.append(pf / CI_PG_MAJOR / 'bin')
        if pf.is_dir():
            candidates += sorted(pf.glob('*/bin'), reverse=True)
    else:
        for root in (Path('/usr/lib/postgresql'), Path('/usr/pgsql')):
            if root.is_dir():
                candidates.append(root / CI_PG_MAJOR / 'bin')
                candidates += sorted(root.glob('*/bin'), reverse=True)

    for tool in ('pg_ctl', 'initdb'):
        found = shutil.which(tool)
        if found:
            candidates.append(Path(found).parent)

    for cand in candidates:
        if _is_valid_pg_bin(cand):
            return cand, _pg_version_of(cand)

    if allow_download and WIN:
        bin_dir = download_portable_postgres(test_home)
        return bin_dir, _pg_version_of(bin_dir)

    raise RuntimeError(
        'PostgreSQL 16 nao encontrado. Execute com --setup-only para baixar os binarios portateis '
        'ou defina TDF_TEST_PG_BIN / PG_BIN.'
    )


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ''


def filter_agent_requirements(source: Path) -> str:
    """Replica o filtro do ci.yml: remove vgamepad e pycaw."""
    lines = []
    for line in source.read_text(encoding='utf-8-sig').splitlines():
        if re.match(r'^\s*(vgamepad|pycaw)\b', line):
            continue
        lines.append(line)
    return '\n'.join(lines) + '\n'


def sanitize_pip_freeze(raw: str) -> str:
    """Salva somente linhas `pacote==versao` ordenadas (sem URLs ou credenciais)."""
    found: dict[str, str] = {}
    for line in raw.splitlines():
        m = re.match(r'\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9.+!_-]+)', line)
        if m:
            norm = re.sub(r'[-_.]+', '-', m.group(1)).lower()
            found[norm] = m.group(2)
    return ''.join(f'{name}=={ver}\n' for name, ver in sorted(found.items()))


def ensure_test_venv(
    repo_root: Path,
    test_home: Path,
    base_python: Path,
    reinstall: bool = False,
) -> Path:
    """Cria/atualiza venv Python 3.12 proprio do ambiente de teste (nunca toca venvs de producao)."""
    venv_dir = test_home / 'venv'
    venv_py = venv_dir / ('Scripts/python.exe' if WIN else 'bin/python')
    want_ver = tuple(int(x) for x in CI_PYTHON_VERSION.split('.'))

    if venv_py.is_file():
        cur_ver = _python_version_of(venv_py)
        if cur_ver is None or cur_ver[:2] != want_ver:
            log(f'Recriando venv de teste (versao atual {cur_ver}, esperada {CI_PYTHON_VERSION})...')
            shutil.rmtree(venv_dir, ignore_errors=True)

    if not venv_py.is_file():
        log(f'Criando venv Python {CI_PYTHON_VERSION} em {venv_dir}...')
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(base_python), '-m', 'venv', str(venv_dir)], check=True)

    backend_req = repo_root / 'backend' / 'requirements.txt'
    backend_dev = repo_root / 'backend' / 'requirements-dev.txt'
    agent_req = repo_root / 'agent' / 'requirements.txt'
    filtered_agent = filter_agent_requirements(agent_req)

    want_hash = hashlib.sha256(
        (
            CI_PYTHON_VERSION + '\n'
            + file_sha256(backend_req) + '\n'
            + file_sha256(backend_dev) + '\n'
            + hashlib.sha256(filtered_agent.encode('utf-8')).hexdigest()
        ).encode('utf-8')
    ).hexdigest()
    mark = venv_dir / '.req_hash'

    # Verificar tambem se Cryptodome e pytest estao importaveis
    deps_ok = False
    if mark.is_file() and mark.read_text(encoding='utf-8').strip() == want_hash and not reinstall:
        chk = subprocess.run(
            [str(venv_py), '-c', 'import pytest, psycopg, Cryptodome.Cipher.AES, psutil'],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        deps_ok = chk.returncode == 0

    if not deps_ok:
        log('Instalando dependencias de teste no venv proprio (backend + agent, sem vgamepad/pycaw)...')
        with tempfile.NamedTemporaryFile('w', suffix='.txt', encoding='utf-8', delete=False) as tmp:
            tmp.write(filtered_agent)
            tmp_agent_req = Path(tmp.name)
        try:
            subprocess.run(
                [
                    str(venv_py), '-m', 'pip', 'install', '--disable-pip-version-check',
                    '-r', str(backend_dev),
                    '-r', str(tmp_agent_req),
                ],
                cwd=repo_root,
                check=True,
            )
        finally:
            tmp_agent_req.unlink(missing_ok=True)
        # Validar import critico (Cryptodome + pytest + psycopg)
        subprocess.run(
            [str(venv_py), '-c', 'import pytest, psycopg, Cryptodome.Cipher.AES, psutil'],
            check=True,
            capture_output=True,
            text=True,
        )
        mark.write_text(want_hash, encoding='utf-8')
        log('Dependencias do venv de teste prontas (inclui Cryptodome/pycryptodomex).')

    return venv_py


def _cmd_version(args: list[str]) -> str:
    try:
        r = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        if r.returncode == 0:
            return r.stdout.strip().splitlines()[0]
    except Exception:
        pass
    return 'indisponivel'


def npm_executable() -> str:
    if WIN:
        found = shutil.which('npm.cmd') or shutil.which('npm')
    else:
        found = shutil.which('npm')
    if not found:
        raise RuntimeError('npm nao encontrado no PATH. Instale Node.js 20+.')
    return found


def node_executable() -> str:
    found = shutil.which('node')
    if not found:
        raise RuntimeError('node nao encontrado no PATH. Instale Node.js 20+.')
    return found


def write_test_home_metadata(
    *,
    test_home: Path,
    repo_root: Path,
    python_exe: Path,
    python_version: str,
    venv_py: Path,
    pg_bin: Path,
    pg_version: str,
    preferred_pg_port: int,
) -> None:
    """Grava configuracao, lista de dependencias/versoes e script auxiliar para backup/PC novo.

    Nao grava nenhum segredo nem dados de banco descartavel.
    """
    test_home.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat(timespec='seconds')

    config_path = test_home / 'config.json'
    existing = {}
    if config_path.is_file():
        try:
            existing = json.loads(config_path.read_text(encoding='utf-8'))
        except Exception:
            existing = {}

    config = {
        'schema_version': 1,
        'ci_python_version': CI_PYTHON_VERSION,
        'ci_node_major': CI_NODE_MAJOR,
        'ci_pg_major': CI_PG_MAJOR,
        'preferred_pg_port': preferred_pg_port,
        'forbidden_ports': sorted(FORBIDDEN_PORTS),
        'python_exe': str(python_exe),
        'pg_bin': str(pg_bin),
        'default_repo_hint': str(repo_root),
        'created_at': existing.get('created_at', now_iso),
        'updated_at': now_iso,
    }
    config_path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

    freeze_out = subprocess.run(
        [str(venv_py), '-m', 'pip', 'freeze', '--disable-pip-version-check'],
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
    )
    sanitized_freeze = sanitize_pip_freeze(freeze_out.stdout if freeze_out.returncode == 0 else '')
    (test_home / 'freeze-test.txt').write_text(sanitized_freeze, encoding='utf-8')

    manifest = {
        'schema_version': 1,
        'updated_at': now_iso,
        'python': {
            'ci_target': CI_PYTHON_VERSION,
            'installed_version': python_version,
            'winget_id': 'Python.Python.3.12',
        },
        'postgresql': {
            'ci_target_major': CI_PG_MAJOR,
            'installed_version': pg_version,
            'portable_version': PORTABLE_PG_VERSION,
            'portable_url': PORTABLE_PG_URL,
        },
        'node': {
            'ci_target_major': CI_NODE_MAJOR,
            'node_version': _cmd_version([node_executable(), '-v']) if shutil.which('node') else 'indisponivel',
            'npm_version': _cmd_version([npm_executable(), '-v']) if (shutil.which('npm.cmd') or shutil.which('npm')) else 'indisponivel',
        },
        'requirements': {
            'backend/requirements.txt': file_sha256(repo_root / 'backend' / 'requirements.txt'),
            'backend/requirements-dev.txt': file_sha256(repo_root / 'backend' / 'requirements-dev.txt'),
            'agent/requirements.txt': file_sha256(repo_root / 'agent' / 'requirements.txt'),
            'agent_excluded': ['vgamepad', 'pycaw'],
            'frontend/package-lock.json': file_sha256(repo_root / 'frontend' / 'package-lock.json'),
            'pip_package_count': len([ln for ln in sanitized_freeze.splitlines() if ln.strip()]),
        },
        'recreate_steps': [
            '1. Instalar Python 3.12 (sem alterar PATH de producao): winget install --id Python.Python.3.12 -e --silent --override "/quiet InstallAllUsers=0 PrependPath=0 Include_launcher=0 Include_test=0"',
            '2. Instalar Node.js 20+ (LTS) se ausente.',
            '3. Dentro de um git worktree isolado, rodar: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\\ci-local.ps1 -SetupOnly',
            '4. O comando acima baixa o PostgreSQL 16 portatil, cria o venv Python 3.12 proprio e instala dependencias de backend/agente.',
        ],
    }
    (test_home / 'deps-manifest.json').write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + '\n',
        encoding='utf-8',
    )

    # Script auxiliar no diretorio do ambiente de teste (tambem entra no backup e e remapeado no PC novo)
    scripts_dir = test_home / 'scripts'
    scripts_dir.mkdir(parents=True, exist_ok=True)
    helper = scripts_dir / 'Rodar-CI-Local.ps1'
    helper.write_text(
        '# Atalho do ambiente de teste local Time de Fora (sempre aponte para um worktree, nunca producao).\n'
        'param(\n'
        '    [Parameter(Mandatory = $true)][string]$Worktree,\n'
        '    [Parameter(ValueFromRemainingArguments = $true)][string[]]$ArgsExtras\n'
        ')\n'
        '$ErrorActionPreference = "Stop"\n'
        '$script = Join-Path $Worktree "scripts\\ci-local.ps1"\n'
        'if (!(Test-Path $script)) { throw "Script nao encontrado: $script" }\n'
        '& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script @ArgsExtras\n'
        'exit $LASTEXITCODE\n',
        encoding='utf-8-sig',
    )


# ------------------------------------------------------------------ Rastreamento de processos e PostgreSQL descartavel

class ProcessTracker:
    """Rastreia exclusivamente os processos iniciados por este script (nunca mata por nome)."""

    def __init__(self) -> None:
        self._procs: list[subprocess.Popen] = []

    def register(self, proc: subprocess.Popen) -> subprocess.Popen:
        self._procs.append(proc)
        return proc

    def unregister(self, proc: subprocess.Popen) -> None:
        if proc in self._procs:
            self._procs.remove(proc)

    def terminate_pid_tree(self, proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        if WIN:
            # Somente o PID exato criado por este script (nunca por nome de imagem)
            subprocess.run(
                ['taskkill', '/T', '/F', '/PID', str(proc.pid)],
                capture_output=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    def terminate_all(self) -> None:
        for proc in list(self._procs):
            self.terminate_pid_tree(proc)
        self._procs.clear()


class DisposablePostgres:
    """Cluster PostgreSQL descartavel em pasta temporaria e porta propria."""

    def __init__(self, pg_bin: Path, run_dir: Path, port: int, tracker: ProcessTracker) -> None:
        self.pg_bin = pg_bin
        self.run_dir = run_dir
        self.pgdata = run_dir / 'pgdata'
        self.pglog = run_dir / 'postgres.log'
        self.port = validate_port(port)
        self.tracker = tracker
        self.proc: subprocess.Popen | None = None
        self._log_fh = None

    def _exe(self, name: str) -> str:
        return str(self.pg_bin / (f'{name}.exe' if WIN else name))

    def _ready(self) -> bool:
        r = subprocess.run(
            [self._exe('pg_isready'), '-h', '127.0.0.1', '-p', str(self.port), '-q'],
            capture_output=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        return r.returncode == 0

    def start(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        log(f'Inicializando cluster PostgreSQL descartavel em {self.pgdata} (porta 127.0.0.1:{self.port})...')
        init_res = subprocess.run(
            [self._exe('initdb'), '-D', str(self.pgdata), '-U', 'postgres', '-A', 'trust', '-E', 'UTF8', '--no-locale'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        if init_res.returncode != 0:
            raise RuntimeError(f'initdb falhou:\n{init_res.stdout}\n{init_res.stderr}')

        cmd = [
            self._exe('postgres'),
            '-D', str(self.pgdata),
            '-h', '127.0.0.1',
            '-p', str(self.port),
            '-c', 'listen_addresses=127.0.0.1',
            '-c', 'shared_buffers=128MB',
            '-c', 'max_connections=60',
            '-c', 'fsync=off',
            '-c', 'synchronous_commit=off',
            '-c', 'full_page_writes=off',
            '-c', 'timezone=America/Fortaleza',
        ]
        if not WIN:
            cmd += ['-k', str(self.run_dir)]

        self._log_fh = self.pglog.open('w', encoding='utf-8')
        flags = (subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, 'CREATE_NO_WINDOW', 0)) if WIN else 0
        self.proc = self.tracker.register(
            subprocess.Popen(
                cmd,
                stdout=self._log_fh,
                stderr=subprocess.STDOUT,
                creationflags=flags,
                start_new_session=not WIN,
            )
        )
        for _ in range(60):
            if self._ready():
                log(f'PostgreSQL descartavel pronto (PID {self.proc.pid}, porta 127.0.0.1:{self.port}).')
                return
            if self.proc.poll() is not None:
                self._close_log()
                txt = self.pglog.read_text(encoding='utf-8', errors='replace') if self.pglog.is_file() else ''
                raise RuntimeError(f'PostgreSQL descartavel encerrou ao iniciar:\n{txt[-2000:]}')
            time.sleep(0.5)
        self.stop()
        raise RuntimeError('PostgreSQL descartavel nao respondeu em 30s.')

    def create_database(self, dbname: str) -> str:
        if not re.fullmatch(r'[a-z0-9_]+', dbname) or 'test' not in dbname:
            raise ValueError(f'Nome de banco de teste invalido: {dbname}')
        res = subprocess.run(
            [
                self._exe('psql'), '-X', '-h', '127.0.0.1', '-p', str(self.port),
                '-U', 'postgres', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1',
                '-c', f'DROP DATABASE IF EXISTS {dbname};',
                '-c', f'CREATE DATABASE {dbname};',
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        if res.returncode != 0:
            raise RuntimeError(f'Falha ao criar banco descartavel {dbname}:\n{res.stderr}')
        return f'postgresql://postgres:postgres@127.0.0.1:{self.port}/{dbname}'

    def _close_log(self) -> None:
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except OSError:
                pass
            self._log_fh = None

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            log(f'Encerrando PostgreSQL descartavel (PID {self.proc.pid}, porta {self.port})...')
            # Encerra somente o cluster em self.pgdata
            for mode in ('fast', 'immediate'):
                with tempfile.TemporaryFile() as sink:
                    subprocess.run(
                        [self._exe('pg_ctl'), '-D', str(self.pgdata), '-m', mode, '-w', '-t', '15', 'stop'],
                        stdin=subprocess.DEVNULL,
                        stdout=sink,
                        stderr=sink,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
                    )
                try:
                    self.proc.wait(timeout=10)
                    break
                except subprocess.TimeoutExpired:
                    continue
            if self.proc.poll() is None:
                self.tracker.terminate_pid_tree(self.proc)
        if self.proc is not None:
            self.tracker.unregister(self.proc)
            self.proc = None
        self._close_log()


# ------------------------------------------------------------------ Execucao de etapas e JUnit

def parse_junit_counts(xml_path: Path) -> tuple[int, int, int] | None:
    """Retorna (total, falhas_ou_erros, pulados) de um JUnit XML do pytest."""
    if not xml_path.is_file():
        return None
    try:
        root = ET.parse(xml_path).getroot()
    except ET.ParseError:
        return None
    suites = [root] if root.tag == 'testsuite' else list(root.findall('testsuite'))
    total = failed = skipped = 0
    for s in suites:
        total += int(s.attrib.get('tests', 0))
        failed += int(s.attrib.get('failures', 0)) + int(s.attrib.get('errors', 0))
        skipped += int(s.attrib.get('skipped', 0))
    return total, failed, skipped


def select_integration_shards(repo_root: Path, shard: int, total_shards: int = 3) -> list[str]:
    """Replica exatamente a divisao de blocos (shards) do .github/workflows/ci.yml."""
    files = sorted((repo_root / 'backend' / 'tests').glob('test_*.py'), key=lambda p: p.name)
    selected = [
        str(p.relative_to(repo_root).as_posix())
        for idx, p in enumerate(files, start=1)
        if idx % total_shards == shard % total_shards
    ]
    return selected


def run_tracked(cmd: list[str], cwd: Path, env: dict[str, str], tracker: ProcessTracker) -> int:
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if WIN else 0
    proc = tracker.register(
        subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            creationflags=flags,
            start_new_session=not WIN,
        )
    )
    try:
        return proc.wait()
    finally:
        if proc.poll() is None:
            tracker.terminate_pid_tree(proc)
        tracker.unregister(proc)


def ensure_frontend_deps(repo_root: Path, tracker: ProcessTracker) -> None:
    frontend = repo_root / 'frontend'
    lock = frontend / 'package-lock.json'
    nm = frontend / 'node_modules'
    mark = nm / '.ci_local_lock_hash'
    want = file_sha256(lock)
    if nm.is_dir() and mark.is_file() and mark.read_text(encoding='utf-8').strip() == want:
        return
    log('Instalando dependencias do frontend neste worktree (npm ci)...')
    rc = run_tracked([npm_executable(), 'ci', '--no-audit', '--no-fund'], frontend, sanitized_base_env(), tracker)
    if rc != 0:
        raise RuntimeError(f'npm ci falhou com codigo {rc}.')
    nm.mkdir(parents=True, exist_ok=True)
    mark.write_text(want, encoding='utf-8')


def has_libjerasure() -> bool:
    if WIN:
        return False
    return bool(ctypes.util.find_library('Jerasure') or ctypes.util.find_library('jerasure'))


def print_summary(results: list[StageResult], total_elapsed_s: float, pg_port: int | None) -> int:
    print()
    print('=' * 78)
    print('RESUMO DO AMBIENTE DE TESTE LOCAL (equivalente ao .github/workflows/ci.yml)')
    print('=' * 78)
    for r in results:
        counts = ''
        if r.tests_total is not None:
            counts = f' ({r.tests_total} testes, {r.tests_failed} falhas, {r.tests_skipped} pulados)'
        extra = f' — {r.detail}' if r.detail else ''
        print(f'  [{r.status:11s}] {r.name} ({r.duration_s:5.1f}s){counts}{extra}')
    print('-' * 78)
    failed = [r for r in results if r.status == STATUS_FAIL]
    cancelled = [r for r in results if r.status == STATUS_CANCELLED]
    not_covered = [r for r in results if r.status == STATUS_NOT_COVERED]
    passed = [r for r in results if r.status == STATUS_PASS]

    if pg_port is not None:
        print(f'  PostgreSQL descartavel usado: 127.0.0.1:{pg_port} (encerrado e removido)')
    print(f'  Tempo total: {total_elapsed_s:.1f}s | Passou: {len(passed)} | Falhou: {len(failed)} | '
          f'Nao coberta: {len(not_covered)} | Cancelada: {len(cancelled)}')
    if not_covered:
        print('  NAO COBERTO LOCALMENTE (validado no CI Linux / GitHub Actions):')
        for r in not_covered:
            print(f'    - {r.name}: {r.detail}')
    if failed:
        print('  RESULTADO FINAL: FALHOU')
        print('=' * 78)
        return EXIT_TEST_FAILED
    if cancelled:
        print('  RESULTADO FINAL: INTERROMPIDO (sessao de jogo ativa)')
        print('=' * 78)
        return EXIT_ACTIVE_SESSION
    if not_covered:
        print('  RESULTADO FINAL: PASSOU (com etapa(s) NAO COBERTA(s) no Windows — validar no CI Linux)')
    else:
        print('  RESULTADO FINAL: PASSOU')
    print('=' * 78)
    return EXIT_OK


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description='Executa a suite equivalente ao .github/workflows/ci.yml localmente com isolamento de producao.'
    )
    ap.add_argument('--setup-only', action='store_true',
                    help='Prepara venv Python 3.12, PostgreSQL 16 portatil e metadados de backup, sem rodar testes.')
    ap.add_argument('--only', default='',
                    help='Lista separada por virgula de grupos a rodar: unit,integration,spectator,frontend')
    ap.add_argument('--pg-port', type=int, default=None,
                    help=f'Porta TCP para PostgreSQL descartavel (padrao: livre a partir de {DEFAULT_PG_PORT}).')
    ap.add_argument('--pg-bin', default=None, help='Pasta bin do PostgreSQL 16.')
    ap.add_argument('--python', dest='python_exe', default=None, help='Executavel Python 3.12.')
    ap.add_argument('--test-home', default=None, help='Diretorio do ambiente de teste (padrao: %%LOCALAPPDATA%%\\TimedeforaTest).')
    ap.add_argument('--reinstall-deps', action='store_true', help='Reinstala dependencias Python no venv de teste.')
    ap.add_argument('--no-download-pg', action='store_true', help='Nao baixa PostgreSQL portatil automaticamente.')
    ap.add_argument('--no-pause', action='store_true',
                    help='Em vez de pausar entre etapas se uma sessao de jogo comecar, cancela imediatamente.')
    ap.add_argument('--pause-poll-seconds', type=int, default=15, help='Intervalo de checagem durante pausa (s).')
    ap.add_argument('--pause-timeout-seconds', type=int, default=1800, help='Tempo maximo de pausa aguardando sessao (s).')
    ap.add_argument('--confirm-unverified-session', action='store_true',
                    help='Confirmacao explicita quando nao e possivel verificar sessao ativa.')
    ap.add_argument('--json-report', default=None, help='Caminho opcional para gravar relatorio JSON da execucao.')
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    t_global = time.monotonic()

    test_home = Path(args.test_home) if args.test_home else default_test_home()
    try:
        assert_safe_paths(REPO_ROOT, test_home)
    except RuntimeError as exc:
        log(f'ERRO DE SEGURANCA: {exc}')
        return EXIT_ENV_ERROR

    selected_groups = (
        {g.strip().lower() for g in args.only.split(',') if g.strip()}
        if args.only else {'unit', 'integration', 'spectator', 'frontend'}
    )
    valid_groups = {'unit', 'integration', 'spectator', 'frontend'}
    unknown_groups = selected_groups - valid_groups
    if unknown_groups:
        log(f'ERRO: grupo(s) invalido(s) em --only: {", ".join(sorted(unknown_groups))}')
        return EXIT_ENV_ERROR

    confirm_unverified = bool(args.confirm_unverified_session)
    if not args.setup_only:
        ok, confirm_unverified = enforce_session_guard(
            stage_label='inicio',
            before_start=True,
            confirm_unverified=confirm_unverified,
            allow_pause=False,
        )
        if not ok:
            res = check_active_game_session()
            return EXIT_ACTIVE_SESSION if res.status == 'active' else EXIT_UNVERIFIED_SESSION

    config: dict = {}
    config_path = test_home / 'config.json'
    if config_path.is_file():
        try:
            config = json.loads(config_path.read_text(encoding='utf-8'))
        except Exception:
            config = {}

    try:
        base_python, py_ver = find_ci_python(args.python_exe, config)
        log(f'Python CI encontrado: {base_python} (v{py_ver})')
        venv_py = ensure_test_venv(REPO_ROOT, test_home, base_python, reinstall=args.reinstall_deps)
        pg_bin, pg_ver = find_or_install_pg_bin(
            test_home,
            explicit=args.pg_bin,
            config=config,
            allow_download=not args.no_download_pg,
        )
        log(f'PostgreSQL encontrado: {pg_bin} ({pg_ver})')
        preferred_port = args.pg_port if args.pg_port is not None else int(config.get('preferred_pg_port', DEFAULT_PG_PORT))
        validate_port(preferred_port)
        write_test_home_metadata(
            test_home=test_home,
            repo_root=REPO_ROOT,
            python_exe=base_python,
            python_version=py_ver,
            venv_py=venv_py,
            pg_bin=pg_bin,
            pg_version=pg_ver,
            preferred_pg_port=preferred_port,
        )
    except Exception as exc:
        log(f'ERRO ao preparar ambiente de teste: {exc}')
        return EXIT_ENV_ERROR

    if args.setup_only:
        log(f'Ambiente de teste local preparado com sucesso em {test_home} ({time.monotonic() - t_global:.1f}s).')
        return EXIT_OK

    needs_pg = bool(selected_groups & {'unit', 'integration', 'spectator'})
    tracker = ProcessTracker()
    run_dir = test_home / 'runs' / f'run-{time.strftime("%Y%m%d-%H%M%S")}-{os.getpid()}'
    junit_dir = run_dir / 'junit'
    pg: DisposablePostgres | None = None
    pg_port: int | None = None
    results: list[StageResult] = []
    py_path = os.pathsep.join([str(REPO_ROOT / 'backend'), str(REPO_ROOT / 'agent')])

    def _on_signal(signum, _frame):
        raise KeyboardInterrupt(f'sinal {signum}')

    signal.signal(signal.SIGINT, _on_signal)
    if WIN and hasattr(signal, 'SIGBREAK'):
        signal.signal(signal.SIGBREAK, _on_signal)

    try:
        junit_dir.mkdir(parents=True, exist_ok=True)
        if needs_pg:
            pg_port = choose_pg_port(args.pg_port)
            pg = DisposablePostgres(pg_bin, run_dir, pg_port, tracker)
            pg.start()

        def guard_between(label: str) -> bool:
            nonlocal confirm_unverified
            ok_next, confirm_unverified = enforce_session_guard(
                stage_label=label,
                before_start=False,
                confirm_unverified=confirm_unverified,
                allow_pause=not args.no_pause,
                pause_poll_seconds=args.pause_poll_seconds,
                pause_timeout_seconds=args.pause_timeout_seconds,
            )
            return ok_next

        # 1) Testes unitarios (backend + agent + installer media)
        if 'unit' in selected_groups:
            if not guard_between('Testes unitarios'):
                results.append(StageResult('unit', 'Testes unitarios', STATUS_CANCELLED, detail='sessao ativa'))
            else:
                assert pg is not None
                t0 = time.monotonic()
                dsn = pg.create_database('bug261_test')
                xml = junit_dir / 'unit.xml'
                env = sanitized_base_env({
                    'PYTHONPATH': py_path,
                    'DATABASE_URL': dsn,
                    'BUG261_TEST_DATABASE_URL': dsn,
                    'PG_BIN': str(pg_bin),
                    'PGTZ': 'America/Fortaleza',
                })
                log('Executando: Testes unitarios (backend/unit_tests, agent/tests, installer/tests/test_media_requirements.py)...')
                rc = run_tracked(
                    [
                        str(venv_py), '-m', 'pytest', '-q', '--tb=short',
                        'backend/unit_tests', 'agent/tests', 'installer/tests/test_media_requirements.py',
                        f'--junitxml={xml}',
                    ],
                    REPO_ROOT,
                    env,
                    tracker,
                )
                counts = parse_junit_counts(xml)
                results.append(StageResult(
                    key='unit',
                    name='Testes unitarios (backend + agente + media)',
                    status=STATUS_PASS if rc == 0 else STATUS_FAIL,
                    duration_s=time.monotonic() - t0,
                    tests_total=counts[0] if counts else None,
                    tests_failed=counts[1] if counts else None,
                    tests_skipped=counts[2] if counts else None,
                ))

            # Etapa Linux-only do job unit: libJerasure
            if has_libjerasure():
                t0 = time.monotonic()
                env = sanitized_base_env({'PYTHONPATH': py_path, 'REQUIRE_JERASURE': '1'})
                rc = run_tracked(
                    [str(venv_py), '-m', 'pytest', '-q', '--tb=short', 'agent/tests/test_fec.py', '-k', 'jerasure'],
                    REPO_ROOT,
                    env,
                    tracker,
                )
                results.append(StageResult(
                    key='fec_jerasure',
                    name='Referencia independente FEC (libJerasure)',
                    status=STATUS_PASS if rc == 0 else STATUS_FAIL,
                    duration_s=time.monotonic() - t0,
                ))
            else:
                results.append(StageResult(
                    key='fec_jerasure',
                    name='Referencia independente FEC (libJerasure)',
                    status=STATUS_NOT_COVERED,
                    duration_s=0.0,
                    detail='requer libjerasure-dev em Linux (test_ctypes_jerasure e test_ctypes_jerasure_stream rodam no CI Linux)',
                ))

        # 2) Testes de integracao (3 shards como no ci.yml)
        if 'integration' in selected_groups:
            assert pg is not None
            for shard in (1, 2, 3):
                label = f'Testes de integracao ({shard}/3)'
                if not guard_between(label):
                    results.append(StageResult(f'integration_{shard}', label, STATUS_CANCELLED, detail='sessao ativa'))
                    break
                t0 = time.monotonic()
                shard_files = select_integration_shards(REPO_ROOT, shard, 3)
                dsn = pg.create_database(f'locaplay_test_s{shard}')
                xml = junit_dir / f'integration-{shard}.xml'
                env = sanitized_base_env({
                    'PYTHONPATH': py_path,
                    'TEST_DATABASE_URL': dsn,
                    'PGTZ': 'America/Fortaleza',
                })
                log(f'Executando: {label} ({len(shard_files)} arquivos)...')
                rc = run_tracked(
                    [str(venv_py), '-m', 'pytest', '-q', '--tb=short', *shard_files, f'--junitxml={xml}'],
                    REPO_ROOT,
                    env,
                    tracker,
                )
                counts = parse_junit_counts(xml)
                results.append(StageResult(
                    key=f'integration_{shard}',
                    name=label,
                    status=STATUS_PASS if rc == 0 else STATUS_FAIL,
                    duration_s=time.monotonic() - t0,
                    tests_total=counts[0] if counts else None,
                    tests_failed=counts[1] if counts else None,
                    tests_skipped=counts[2] if counts else None,
                ))

        # 3) Autoridade distribuida de espectadores (MEL-0133)
        if 'spectator' in selected_groups:
            label = 'Autoridade distribuida de espectadores (MEL-0133)'
            if not guard_between(label):
                results.append(StageResult('spectator_database', label, STATUS_CANCELLED, detail='sessao ativa'))
            else:
                assert pg is not None
                t0 = time.monotonic()
                dsn = pg.create_database('mel0133_local_test')
                env = sanitized_base_env({
                    'PYTHONPATH': py_path,
                    'MEL0133_TEST_DSN': dsn,
                    'PGTZ': 'America/Fortaleza',
                })
                log(f'Executando: {label}...')
                rc = run_tracked(
                    [str(venv_py), '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_mel0133_database.py', '-v'],
                    REPO_ROOT,
                    env,
                    tracker,
                )
                results.append(StageResult(
                    key='spectator_database',
                    name=label,
                    status=STATUS_PASS if rc == 0 else STATUS_FAIL,
                    duration_s=time.monotonic() - t0,
                ))

        # 4) Frontend: lint, testes e build
        if 'frontend' in selected_groups:
            frontend_dir = REPO_ROOT / 'frontend'
            if not guard_between('Frontend (dependencias e lint)'):
                results.append(StageResult('frontend_lint', 'Frontend: lint', STATUS_CANCELLED, detail='sessao ativa'))
            else:
                ensure_frontend_deps(REPO_ROOT, tracker)
                t0 = time.monotonic()
                log('Executando: Frontend lint (npm run lint)...')
                rc = run_tracked([npm_executable(), 'run', 'lint'], frontend_dir, sanitized_base_env(), tracker)
                results.append(StageResult(
                    key='frontend_lint',
                    name='Frontend: lint (tsc --noEmit)',
                    status=STATUS_PASS if rc == 0 else STATUS_FAIL,
                    duration_s=time.monotonic() - t0,
                ))

                if not guard_between('Frontend (testes)'):
                    results.append(StageResult('frontend_test', 'Frontend: testes', STATUS_CANCELLED, detail='sessao ativa'))
                else:
                    t0 = time.monotonic()
                    log('Executando: Frontend testes (test:features + spectator-session.test.cjs)...')
                    rc1 = run_tracked([npm_executable(), 'run', 'test:features'], frontend_dir, sanitized_base_env(), tracker)
                    rc2 = run_tracked([node_executable(), '--test', 'tests/spectator-session.test.cjs'], frontend_dir, sanitized_base_env(), tracker)
                    results.append(StageResult(
                        key='frontend_test',
                        name='Frontend: testes (features + spectator lease)',
                        status=STATUS_PASS if (rc1 == 0 and rc2 == 0) else STATUS_FAIL,
                        duration_s=time.monotonic() - t0,
                    ))

                if not guard_between('Frontend (build)'):
                    results.append(StageResult('frontend_build', 'Frontend: build', STATUS_CANCELLED, detail='sessao ativa'))
                else:
                    t0 = time.monotonic()
                    log('Executando: Frontend build (npm run build)...')
                    rc = run_tracked([npm_executable(), 'run', 'build'], frontend_dir, sanitized_base_env(), tracker)
                    results.append(StageResult(
                        key='frontend_build',
                        name='Frontend: build (next build)',
                        status=STATUS_PASS if rc == 0 else STATUS_FAIL,
                        duration_s=time.monotonic() - t0,
                    ))

    except KeyboardInterrupt:
        log('Interrupcao recebida; encerrando apenas os processos iniciados por este script...')
        results.append(StageResult('interrupted', 'Execucao interrompida pelo usuario', STATUS_CANCELLED))
    finally:
        tracker.terminate_all()
        if pg is not None:
            pg.stop()
        if run_dir.exists():
            shutil.rmtree(run_dir, ignore_errors=True)

    total_elapsed = time.monotonic() - t_global
    if args.json_report:
        report_path = Path(args.json_report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            'timestamp': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'repo_root': str(REPO_ROOT),
            'test_home': str(test_home),
            'python_version': py_ver,
            'pg_version': pg_ver,
            'pg_port': pg_port,
            'total_elapsed_s': round(total_elapsed, 2),
            'stages': [r.__dict__ for r in results],
        }
        report_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

    return print_summary(results, total_elapsed, pg_port)


if __name__ == '__main__':
    raise SystemExit(main())
