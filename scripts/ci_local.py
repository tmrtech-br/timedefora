#!/usr/bin/env python3
"""Ambiente de teste LOCAL equivalente ao .github/workflows/ci.yml (Time de Fora).

Executa no mesmo PC de producao (Windows 11) com isolamento total:
- Sobe PostgreSQL 16 descartavel em porta propria (nunca 8000, 8765, 8770, 5432, 5433) e
  diretorio temporario; verifica identidade do cluster (PID + data_directory) antes de usar
  e encerra apenas os processos que ele proprio iniciou.
- Nunca altera producao (E:\\LocadoraOnline\\locaplay, %LOCALAPPDATA%\\Timedefora),
  redireciona LOCALAPPDATA/APPDATA/TEMP/TMP dos subprocessos de teste para a pasta da rodada,
  nunca le segredos de producao e nunca usa banco de producao.
- Verifica sessao de jogo ativa somente por leitura (eventos reais do agente, sockets UDP,
  processos de streaming e NVENC) ANTES de iniciar, ENTRE etapas e DURANTE cada etapa:
  falha FECHADO quando nao consegue verificar com seguranca, e interrompe imediatamente
  somente os proprios subprocessos se uma sessao comecar no meio de uma etapa.
- Usa venv Python 3.12 proprio em %LOCALAPPDATA%\\TimedeforaTest\\venv e PostgreSQL 16
  (com validacao obrigatoria de versao 16 e SHA-256 do ZIP portatil).
- Etapas exclusivas de Linux (ex.: libJerasure / FEC independente) aparecem como
  NAO COBERTA, nunca como PASSOU.

Somente biblioteca padrao Python (3.11+) para bootstrap; os testes rodam no venv 3.12.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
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
CI_PG_MAJOR = 16
PORTABLE_PG_VERSION = '16.11-1'
PORTABLE_PG_URL = (
    f'https://get.enterprisedb.com/postgresql/'
    f'postgresql-{PORTABLE_PG_VERSION}-windows-x64-binaries.zip'
)
# SHA-256 verificado do pacote oficial EDB postgresql-16.11-1-windows-x64-binaries.zip (324.093.756 bytes).
PORTABLE_PG_SHA256 = '3761aee1252a2083679020b5dc79c75df2d567eea708a2cbb9f6ff5402e27101'

# Portas de producao e portas padrao de banco local: nunca reutilizadas.
FORBIDDEN_PORTS = frozenset({8000, 8765, 8770, 5432, 5433})
DEFAULT_PG_PORT = 55495
PG_PORT_SEARCH_START = 55495
PG_PORT_SEARCH_END = 55999

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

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

# Eventos reais emitidos por agent/consoleagent/runtime.py e server.py (telemetry.event)
AGENT_OPEN_EVENTS = frozenset({
    'session.started',
    'connection.requested',
    'prepare.requested',
    'recognize.requested',
})
AGENT_CLOSE_EVENTS = frozenset({
    'stop.finished',
    'connection.stop_finished',
    'standby.finished',
})

EXIT_OK = 0
EXIT_TEST_FAILED = 1
EXIT_ENV_ERROR = 2
EXIT_ACTIVE_SESSION = 20
EXIT_UNVERIFIED_SESSION = 21
EXIT_INTERRUPTED = 130

STATUS_PASS = 'PASSOU'
STATUS_FAIL = 'FALHOU'
STATUS_NOT_COVERED = 'NAO COBERTA'
STATUS_CANCELLED = 'CANCELADA'
STATUS_INTERRUPTED = 'INTERROMPIDA'


@dataclass
class SessionCheckResult:
    status: str  # 'idle', 'active', 'unknown'
    reasons: list[str] = field(default_factory=list)
    prod_running: bool = False
    details: dict = field(default_factory=dict)


@dataclass
class RunOutcome:
    returncode: int | None
    interrupted_reason: str | None = None  # 'active', 'unknown', None
    details: list[str] = field(default_factory=list)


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


def _canonical_path_str(path: Path | str) -> str:
    """Normaliza caminho de forma portatil entre Windows e Linux (sem depender de os.sep)."""
    raw = str(path).strip()
    is_win_abs = bool(re.match(r'^[A-Za-z]:[\\/]', raw)) or raw.startswith('\\\\')
    if is_win_abs and not WIN:
        norm = raw.replace('\\', '/')
    else:
        try:
            norm = str(Path(raw).resolve()).replace('\\', '/')
        except OSError:
            norm = raw.replace('\\', '/')
    norm = re.sub(r'/+', '/', norm).rstrip('/')
    return norm.casefold()


def assert_safe_paths(repo_root: Path | str, test_home: Path | str) -> None:
    """Recusa executar dentro da pasta de producao ou gravar no diretorio de producao."""
    repo_norm = _canonical_path_str(repo_root)
    home_norm = _canonical_path_str(test_home)
    prod_repo = _canonical_path_str(r'E:\LocadoraOnline\locaplay')

    if repo_norm == prod_repo or repo_norm.endswith('/locaplay'):
        raise RuntimeError(
            f'Execucao recusada em pasta de producao ({repo_root}). '
            'Use um git worktree isolado sob E:\\LocadoraOnline\\_worktrees.'
        )

    local_app = os.environ.get('LOCALAPPDATA', '').strip()
    if local_app:
        prod_tdf = _canonical_path_str(local_app.rstrip('\\/') + '/Timedefora')
        if home_norm == prod_tdf or home_norm.startswith(prod_tdf + '/'):
            raise RuntimeError(
                f'TDF_TEST_HOME ({test_home}) nao pode coincidir com o diretorio de producao ({prod_tdf}).'
            )

    if home_norm == prod_repo or home_norm.startswith(prod_repo + '/'):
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


def choose_pg_port(preferred: int | None = None, exclude: set[int] | None = None) -> int:
    blocked = set(FORBIDDEN_PORTS) | (exclude or set())
    if preferred is not None:
        validate_port(preferred)
        if port_in_use(preferred):
            raise RuntimeError(f'Porta PostgreSQL {preferred} ja esta em uso.')
        return preferred
    for port in range(PG_PORT_SEARCH_START, PG_PORT_SEARCH_END + 1):
        if port in blocked:
            continue
        if not port_in_use(port):
            return port
    raise RuntimeError('Nenhuma porta livre encontrada para o PostgreSQL descartavel.')


def sanitized_base_env(
    extra: dict[str, str] | None = None,
    *,
    run_env_dir: Path | None = None,
) -> dict[str, str]:
    """Cria ambiente limpo sem segredos de producao e com caminhos de escrita isolados.

    Quando run_env_dir e informado, redireciona LOCALAPPDATA, APPDATA, TEMP, TMP e XDG_*
    para dentro da pasta da rodada, impedindo gravacao em %LOCALAPPDATA%\\Timedefora\\diag.
    """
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

    if run_env_dir is not None:
        local_app = run_env_dir / 'localappdata'
        roaming_app = run_env_dir / 'appdata'
        tmp_dir = run_env_dir / 'tmp'
        xdg_cfg = run_env_dir / 'xdg_config'
        xdg_data = run_env_dir / 'xdg_data'
        xdg_cache = run_env_dir / 'xdg_cache'
        for d in (local_app, roaming_app, tmp_dir, xdg_cfg, xdg_data, xdg_cache):
            d.mkdir(parents=True, exist_ok=True)
        env['LOCALAPPDATA'] = str(local_app)
        env['APPDATA'] = str(roaming_app)
        env['TEMP'] = str(tmp_dir)
        env['TMP'] = str(tmp_dir)
        env['XDG_CONFIG_HOME'] = str(xdg_cfg)
        env['XDG_DATA_HOME'] = str(xdg_data)
        env['XDG_CACHE_HOME'] = str(xdg_cache)

    if extra:
        env.update(extra)
    return env


@contextmanager
def windows_high_res_timer():
    """Ajusta o timer do Windows para 1ms apenas durante a execucao da etapa (restaura em finally)."""
    if not WIN:
        yield
        return
    enabled = False
    winmm = None
    try:
        winmm = ctypes.WinDLL('winmm')
        if winmm.timeBeginPeriod(1) == 0:
            enabled = True
    except Exception:
        enabled = False
    try:
        yield
    finally:
        if enabled and winmm is not None:
            try:
                winmm.timeEndPeriod(1)
            except Exception:
                pass


# ------------------------------------------------------------------ Verificacao somente leitura de sessao ativa

def _probe_http_alive(url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except urllib.error.HTTPError as exc:
        return 200 <= exc.code < 500
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _probe_agent_identity() -> bool:
    try:
        with urllib.request.urlopen('http://127.0.0.1:8765/', timeout=1.5) as response:
            if response.status != 200:
                return False
            payload = json.loads(response.read(65537))
            return isinstance(payload, dict) and payload.get('service') == 'LocaPlay ConsoleAgent'
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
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


def _windows_agent_sockets(runner=subprocess.run) -> dict:
    """Identifica o dono da porta do agente e seus sockets sem ler CommandLine."""
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        tcp = runner(['netstat', '-ano', '-p', 'TCP'], capture_output=True, text=True,
                     encoding='utf-8', errors='replace', timeout=5, creationflags=flags)
        udp = runner(['netstat', '-ano', '-p', 'UDP'], capture_output=True, text=True,
                     encoding='utf-8', errors='replace', timeout=5, creationflags=flags)
        if tcp.returncode != 0 or udp.returncode != 0:
            return {'available': False}
        owners = set()
        for line in tcp.stdout.splitlines():
            parts = line.split()
            if (len(parts) >= 5 and parts[0].upper() == 'TCP' and parts[-1].isdigit()
                    and parts[-2].upper() == 'LISTENING'
                    and parts[1].rsplit(':', 1)[-1] == '8765'):
                owners.add(int(parts[-1]))
        if len(owners) != 1:
            return {'available': False}
        pid = owners.pop()
        count = 0
        for line in udp.stdout.splitlines():
            parts = line.split()
            if (len(parts) >= 4 and parts[0].upper() == 'UDP' and parts[-1].isdigit()
                    and int(parts[-1]) == pid):
                port = parts[1].rsplit(':', 1)[-1]
                if not port.isdigit():
                    return {'available': False}
                if int(port) not in (0, 8765, 8770):
                    count += 1
        return {'available': True, 'pid': pid, 'udp': count}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {'available': False}


def _probe_processes_readonly(runner=subprocess.run) -> dict:
    """Inspecao somente leitura de processos de streaming, PID e sockets UDP do ConsoleAgent."""
    try:
        import psutil  # type: ignore
    except ImportError:
        psutil = None

    if psutil is not None:
        streaming = []
        agent_pids = []
        agent_udp = 0
        cmdline_unreadable = 0
        udp_failed = 0
        try:
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    name = (proc.info.get('name') or '').lower()
                    cmdline_list = proc.info.get('cmdline')
                    if cmdline_list is None and 'python' in name:
                        cmdline_unreadable += 1
                    cmd = ' '.join(cmdline_list or []).lower()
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
                            udp_failed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    if 'python' in (proc.info.get('name') or '').lower():
                        cmdline_unreadable += 1
                    continue
            if WIN and not agent_pids:
                sockets = _windows_agent_sockets(runner)
                if sockets.get('available'):
                    agent_pids.append(sockets['pid'])
                    agent_udp = sockets['udp']
                    udp_failed = 0
                    source = 'listener'
                else:
                    source = 'commandline'
            else:
                source = 'commandline'
            return {
                'available': True,
                'streaming_processes': streaming,
                'agent_pids': agent_pids,
                'consoleagent_udp_sockets': agent_udp,
                'cmdline_readable': cmdline_unreadable == 0,
                'udp_inspected': udp_failed == 0,
                'agent_pid_source': source,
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
                'cmdline_readable': True,
                'udp_inspected': not agent_pids,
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
        cmdline_unreadable = 0
        for item in items:
            pid = item.get('ProcessId')
            name = (item.get('Name') or '').lower()
            cmd_raw = item.get('CommandLine')
            if cmd_raw is None and 'python' in name:
                cmdline_unreadable += 1
            cmd = (cmd_raw or '').lower()
            if any(h in name or h in cmd for h in STREAMING_PROC_HINTS):
                streaming.append({'pid': pid, 'name': item.get('Name')})
            if AGENT_PROC_HINT in cmd and isinstance(pid, int):
                agent_pids.add(pid)
        agent_udp = 0
        udp_inspected = True
        source = 'commandline'
        if not agent_pids:
            sockets = _windows_agent_sockets(runner)
            if sockets.get('available'):
                agent_pids.add(sockets['pid'])
                source = 'listener'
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
            if ns.returncode != 0:
                udp_inspected = False
            else:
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
            'cmdline_readable': cmdline_unreadable == 0,
            'udp_inspected': udp_inspected,
            'agent_pid_source': source,
        }
    except Exception as exc:
        return {'available': False, 'reason': f'inspecao Windows falhou: {exc}'}


def _parse_agent_log_lines(lines, *, time_only_date=None) -> tuple[set[str], bool]:
    """Interpreta eventos reais do ConsoleAgent (telemetry.event) varrendo todas as linhas.

    Retorna (consoles_ativos, video_metrics_recente_ou_sem_horario). Sem corte de janela de linhas para nao
    perder session.started antigo em sessoes longas.
    """
    active: dict[str, set[str]] = {}
    has_video_metrics = False
    event_re = re.compile(r'\bevent=([A-Za-z0-9_.-]+)')
    console_re = re.compile(r'\bconsole_id=([^\s]+)')
    result_re = re.compile(r'\bresult=([^\s]+)')
    session_re = re.compile(r'\bsession=([^\s]+)')

    for line in lines:
        if '"video_metrics"' in line or 'video_metrics' in line:
            timestamp = re.match(r'^\s*(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})', line)
            if not timestamp and time_only_date is not None:
                clock = re.match(r'^\s*(\d{2}:\d{2}:\d{2})\s', line)
                if clock:
                    timestamp_parts = (time_only_date.isoformat(), clock.group(1))
                else:
                    timestamp_parts = None
            else:
                timestamp_parts = timestamp.groups() if timestamp else None
            if not timestamp_parts:
                has_video_metrics = True
            else:
                try:
                    when = datetime.strptime(' '.join(timestamp_parts), '%Y-%m-%d %H:%M:%S').timestamp()
                    if time.time() - when <= 30:
                        has_video_metrics = True
                except (ValueError, OverflowError, OSError):
                    has_video_metrics = True
        m_ev = event_re.search(line)
        if not m_ev:
            continue
        ev = m_ev.group(1).lower()
        m_cid = console_re.search(line)
        cid = (m_cid.group(1).strip() if m_cid else '') or '_global'
        m_res = result_re.search(line)
        res = (m_res.group(1).strip().lower() if m_res else '')
        m_sid = session_re.search(line)
        sid = m_sid.group(1) if m_sid else '-'

        def opened():
            sessions = active.setdefault(cid, set())
            if sid != '-':
                sessions.discard('-')
            sessions.add(sid)

        def closed():
            sessions = active.get(cid)
            if not sessions:
                return
            if sid == '-':
                sessions.discard('-')
            else:
                sessions.discard(sid)
            if not sessions:
                active.pop(cid, None)

        if ev in AGENT_OPEN_EVENTS:
            if res not in ('failed', 'refused', 'cancelled'):
                opened()
        elif ev == 'connection.finished':
            if res == 'connected':
                opened()
            elif res in ('failed', 'cancelled', 'refused'):
                closed()
        elif ev in AGENT_CLOSE_EVENTS:
            if res != 'refused':
                closed()
        elif ev == 'job.finished' and res in ('failed', 'cancelled'):
            closed()

    return set(active), has_video_metrics


def _parse_agent_log_events(tail: str) -> tuple[set[str], bool]:
    """Atalho em memoria para interpretar texto completo de log do ConsoleAgent."""
    return _parse_agent_log_lines(tail.splitlines())


def _rotated_log_chain(latest: Path) -> list[Path]:
    """Retorna a cadeia cronologica do log atual incluindo backups rotacionados (.N .. .1, atual)."""
    rotated: list[tuple[int, Path]] = []
    prefix = latest.name + '.'
    for sibling in latest.parent.glob(latest.name + '.*'):
        if not sibling.is_file():
            continue
        suffix = sibling.name[len(prefix):]
        if suffix.isdigit():
            rotated.append((int(suffix), sibling))
    # Maior numero = rotacao mais antiga -> ler do mais antigo para o mais recente
    rotated.sort(key=lambda pair: pair[0], reverse=True)
    return [p for _, p in rotated] + [latest]


def _probe_agent_logs_readonly(log_dir: Path | None = None) -> dict:
    """Leitura somente leitura do log inteiro mais recente do ConsoleAgent (e rotacionados)."""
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
        ordered = sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError as exc:
        return {'available': False, 'active_log_sessions': 0, 'reason': f'erro ao listar logs: {exc}'}
    if not ordered:
        return {'available': False, 'active_log_sessions': 0, 'reason': 'nenhum agent-*.log encontrado'}

    latest = ordered[0]
    try:
        st = latest.stat()
        age = time.time() - st.st_mtime
        chain = _rotated_log_chain(latest)

        def _iter_chain_lines():
            for log_path in chain:
                with log_path.open('r', encoding='utf-8', errors='replace') as fh:
                    for line in fh:
                        yield line

        # Logs de console usam apenas HH:MM:SS; a data no nome da rodada só é
        # inequívoca quando coincide com hoje. Horário futuro permanece ativo.
        today = datetime.now().date()
        log_date = re.match(r'^agent-(\d{8})-', latest.name)
        time_only_date = today if log_date and log_date.group(1) == today.strftime('%Y%m%d') else None
        active_consoles, has_vm = _parse_agent_log_lines(_iter_chain_lines(), time_only_date=time_only_date)
    except OSError as exc:
        return {'available': False, 'active_log_sessions': 0, 'reason': f'erro ao ler log: {exc}'}

    recent_video_metrics = bool(has_vm)
    return {
        'available': True,
        'log_file': latest.name,
        'log_files_scanned': [p.name for p in chain],
        'log_age_s': round(age, 1),
        'active_log_sessions': len(active_consoles),
        'active_consoles': sorted(active_consoles),
        'recent_video_metrics': recent_video_metrics,
    }


def check_active_game_session(
    *,
    http_probe=_probe_http_alive,
    nvidia_probe=_probe_nvidia_smi,
    proc_probe=_probe_processes_readonly,
    log_probe=_probe_agent_logs_readonly,
    identity_probe=_probe_agent_identity,
) -> SessionCheckResult:
    """Verifica somente por leitura se ha sessao de jogo ativa no host.

    Fail-closed: se nao for possivel confirmar ociosidade com confianca (ex.: CommandLine do
    agente ilegivel, sockets UDP nao inspecionados ou logs do agente indisponiveis enquanto o
    agente esta ativo — lembrando que passthrough usa 0 sessoes NVENC), retorna status='unknown'.
    """
    api_up = bool(http_probe('http://127.0.0.1:8000/health'))
    agent_up = bool(http_probe('http://127.0.0.1:8765/'))
    gpu = nvidia_probe()
    procs = proc_probe()
    logs = log_probe()

    agent_pids = procs.get('agent_pids') or []
    prod_running = api_up or agent_up or bool(agent_pids)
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
        consoles = ', '.join(logs.get('active_consoles') or []) or 'desconhecido'
        active_reasons.append(
            f"log do ConsoleAgent indica {logs['active_log_sessions']} sessao(oes) aberta(s) ({consoles})"
        )
    if logs.get('available') and logs.get('recent_video_metrics'):
        active_reasons.append('log do ConsoleAgent registra video_metrics recente (<=30s)')

    if active_reasons:
        return SessionCheckResult(status='active', reasons=active_reasons, prod_running=prod_running, details=details)

    unknown_reasons: list[str] = []
    if not procs.get('available'):
        unknown_reasons.append(f"inspecao de processos indisponivel ({procs.get('reason', 'sem detalhe')})")
    else:
        if procs.get('agent_pid_source') == 'listener' and not identity_probe():
            unknown_reasons.append('identidade do processo na porta do agente nao confirmada')
        if agent_up and not agent_pids:
            unknown_reasons.append('ConsoleAgent responde em 127.0.0.1:8765 mas o PID/CommandLine do processo nao foi legivel')
        if agent_pids and not procs.get('udp_inspected', False):
            unknown_reasons.append('nao foi possivel inspecionar sockets UDP do processo do ConsoleAgent')
        if not procs.get('cmdline_readable', True) and prod_running and not agent_pids:
            unknown_reasons.append('CommandLine de processos Python nao legivel (permissao insuficiente)')
    if (agent_up or agent_pids) and not logs.get('available'):
        unknown_reasons.append(
            f"ConsoleAgent ativo mas logs indisponiveis ({logs.get('reason', 'sem detalhe')}); NVENC sozinho nao detecta passthrough"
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
) -> tuple[bool, bool, str]:
    """Aplica protecao de sessao ativa antes ou entre etapas.

    Retorna (pode_prosseguir, confirm_unverified_atualizado, ultimo_status).
    """
    if is_tty is None:
        is_tty = bool(sys.stdin and sys.stdin.isatty())

    res = checker()
    if res.status == 'idle':
        return True, confirm_unverified, 'idle'

    if res.status == 'unknown':
        reason_text = '; '.join(res.reasons)
        log(f'AVISO [{stage_label}]: nao foi possivel verificar se ha sessao de jogo ativa ({reason_text}).')
        if confirm_unverified:
            log('Prosseguindo por confirmacao explicita (--confirm-unverified-session).')
            return True, True, 'unknown'
        if is_tty:
            ans = input_fn(
                'Digite CONFIRMAR para prosseguir sem verificacao completa de sessao ativa (qualquer outra entrada cancela): '
            ).strip()
            if ans == 'CONFIRMAR':
                log('Confirmacao explicita recebida no terminal.')
                return True, True, 'unknown'
        log('Execucao recusada por seguranca. Passe --confirm-unverified-session apenas se tiver certeza de que nao ha jogador ativo.')
        return False, confirm_unverified, 'unknown'

    # status == 'active'
    reason_text = '; '.join(res.reasons)
    if before_start or not allow_pause:
        log(f'BLOQUEADO [{stage_label}]: sessao de jogo ativa detectada ({reason_text}). Nao iniciando testes.')
        return False, confirm_unverified, 'active'

    log(f'PAUSADO antes de [{stage_label}]: sessao de jogo ativa detectada ({reason_text}). Aguardando encerrar...')
    deadline = time.monotonic() + max(1, pause_timeout_seconds)
    while time.monotonic() < deadline:
        sleep_fn(max(1, pause_poll_seconds))
        res = checker()
        if res.status == 'idle':
            log(f'Sessao encerrada; retomando [{stage_label}].')
            return True, confirm_unverified, 'idle'
        if res.status == 'unknown':
            log(f'AVISO durante pausa: verificacao ficou indisponivel ({"; ".join(res.reasons)}).')
            if confirm_unverified:
                return True, True, 'unknown'
            return False, confirm_unverified, 'unknown'
        log(f'Ainda ha sessao ativa ({"; ".join(res.reasons)}); aguardando...')

    log(f'Tempo limite de pausa ({pause_timeout_seconds}s) atingido com sessao ativa; cancelando etapas restantes.')
    return False, confirm_unverified, 'active'


# ------------------------------------------------------------------ Descoberta e preparo de Python 3.12, Node 20+ e PostgreSQL 16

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
        local_app = os.environ.get('LOCALAPPDATA', '')
        if local_app:
            candidates.append(Path(local_app) / 'Programs' / 'Python' / 'Python312' / 'python.exe')
        candidates.append(Path(r'C:\Program Files\Python312\python.exe'))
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
        key = _canonical_path_str(cand)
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


def parse_pg_major(version_text: str) -> int | None:
    m = re.search(r'(\d+)(?:\.\d+)?', version_text)
    return int(m.group(1)) if m else None


def verify_sha256_file(path: Path, expected_sha256: str) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    actual = h.hexdigest().lower()
    if actual != expected_sha256.strip().lower():
        raise RuntimeError(
            f'SHA-256 divergente para {path.name}: esperado {expected_sha256.lower()}, obtido {actual}. '
            'Download recusado por seguranca.'
        )
    return actual


def download_portable_postgres(test_home: Path, expected_sha256: str = PORTABLE_PG_SHA256) -> Path:
    """Baixa binarios portateis oficiais do PostgreSQL 16 (sem admin/servico) e confere SHA-256."""
    if not WIN:
        raise RuntimeError('Download automatico portatil suportado apenas no Windows. Instale postgresql-16 no sistema.')
    target_dir = test_home / 'pgsql'
    bin_dir = target_dir / 'bin'
    if _is_valid_pg_bin(bin_dir) and parse_pg_major(_pg_version_of(bin_dir)) == CI_PG_MAJOR:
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
        log('Conferindo integridade SHA-256 do pacote PostgreSQL 16...')
        verify_sha256_file(zip_path, expected_sha256)
        log('Extraindo binarios portateis do PostgreSQL 16...')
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
        if parse_pg_major(_pg_version_of(extracted_pgsql / 'bin')) != CI_PG_MAJOR:
            raise RuntimeError(f'Pacote extraido nao corresponde ao PostgreSQL {CI_PG_MAJOR}.')
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.move(str(extracted_pgsql), str(target_dir))
        log(f'PostgreSQL {CI_PG_MAJOR} portatil pronto em {bin_dir}')
        return bin_dir
    finally:
        shutil.rmtree(dl_dir, ignore_errors=True)


def find_or_install_pg_bin(
    test_home: Path,
    explicit: str | None = None,
    config: dict | None = None,
    allow_download: bool = True,
) -> tuple[Path, str]:
    """Localiza obrigatoriamente PostgreSQL 16 (versao do CI); recusa outras versoes."""
    explicit_sources: list[Path] = []
    if explicit:
        explicit_sources.append(Path(explicit))
    for var in ('TDF_TEST_PG_BIN', 'PG_BIN'):
        if os.environ.get(var):
            explicit_sources.append(Path(os.environ[var]))

    for cand in explicit_sources:
        if not _is_valid_pg_bin(cand):
            raise RuntimeError(f'PG_BIN/TDF_TEST_PG_BIN invalido ({cand}): binarios PostgreSQL ausentes.')
        ver = _pg_version_of(cand)
        if parse_pg_major(ver) != CI_PG_MAJOR:
            raise RuntimeError(
                f'PostgreSQL {CI_PG_MAJOR} obrigatorio (CI usa postgres:{CI_PG_MAJOR}); '
                f'caminho informado aponta para: {ver} ({cand}).'
            )
        return cand, ver

    candidates: list[Path] = []
    if config and config.get('pg_bin'):
        candidates.append(Path(config['pg_bin']))
    candidates.append(test_home / 'pgsql' / 'bin')

    if WIN:
        pf = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'PostgreSQL'
        candidates.append(pf / str(CI_PG_MAJOR) / 'bin')
    else:
        for root in (Path('/usr/lib/postgresql'), Path('/usr/pgsql')):
            candidates.append(root / str(CI_PG_MAJOR) / 'bin')

    for tool in ('pg_ctl', 'initdb'):
        found = shutil.which(tool)
        if found:
            candidates.append(Path(found).parent)

    rejected_versions: list[str] = []
    for cand in candidates:
        if _is_valid_pg_bin(cand):
            ver = _pg_version_of(cand)
            if parse_pg_major(ver) == CI_PG_MAJOR:
                return cand, ver
            rejected_versions.append(f'{cand} ({ver})')

    if allow_download and WIN:
        bin_dir = download_portable_postgres(test_home)
        return bin_dir, _pg_version_of(bin_dir)

    extra = f' Versoes ignoradas (nao sao PG {CI_PG_MAJOR}): {", ".join(rejected_versions)}.' if rejected_versions else ''
    raise RuntimeError(
        f'PostgreSQL {CI_PG_MAJOR} nao encontrado.{extra} Execute com --setup-only para baixar os '
        f'binarios portateis ou defina TDF_TEST_PG_BIN / PG_BIN apontando para PostgreSQL {CI_PG_MAJOR}.'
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
    found = (shutil.which('npm.cmd') or shutil.which('npm')) if WIN else shutil.which('npm')
    if not found:
        raise RuntimeError(f'npm nao encontrado no PATH. Instale Node.js {CI_NODE_MAJOR}+.')
    return found


def node_executable() -> str:
    found = shutil.which('node')
    if not found:
        raise RuntimeError(f'node nao encontrado no PATH. Instale Node.js {CI_NODE_MAJOR}+.')
    return found


def check_node_version() -> str:
    ver = _cmd_version([node_executable(), '-v'])
    m = re.match(r'^v?(\d+)\.', ver)
    if not m or int(m.group(1)) < CI_NODE_MAJOR:
        raise RuntimeError(f'Node.js {CI_NODE_MAJOR}+ obrigatorio (CI usa {CI_NODE_MAJOR}); encontrado: {ver}.')
    return ver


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
        'ci_pg_major': str(CI_PG_MAJOR),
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
            'ci_target_major': str(CI_PG_MAJOR),
            'installed_version': pg_version,
            'portable_version': PORTABLE_PG_VERSION,
            'portable_url': PORTABLE_PG_URL,
            'portable_sha256': PORTABLE_PG_SHA256,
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
            '4. O comando acima baixa e confere o SHA-256 do PostgreSQL 16 portatil, cria o venv Python 3.12 proprio e instala dependencias de backend/agente.',
        ],
    }
    (test_home / 'deps-manifest.json').write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + '\n',
        encoding='utf-8',
    )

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
    """Cluster PostgreSQL 16 descartavel em pasta temporaria e porta propria.

    Previne corrida de porta: verifica proc.poll(), postmaster.pid e SHOW data_directory
    antes de aceitar conexoes ou criar bancos.
    """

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

    def _pidfile_matches(self) -> bool:
        if self.proc is None:
            return False
        pidfile = self.pgdata / 'postmaster.pid'
        if not pidfile.is_file():
            return False
        try:
            lines = pidfile.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return False
        if len(lines) < 4:
            return False
        return lines[0].strip() == str(self.proc.pid) and lines[3].strip() == str(self.port)

    def _verify_cluster_identity(self) -> bool:
        """Confirma que o servidor na porta 127.0.0.1:self.port e exatamente o nosso self.pgdata."""
        r = subprocess.run(
            [
                self._exe('psql'), '-X', '-h', '127.0.0.1', '-p', str(self.port),
                '-U', 'postgres', '-d', 'postgres', '-Atc', 'SHOW data_directory;',
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if WIN else 0,
        )
        if r.returncode != 0:
            return False
        reported = r.stdout.strip()
        return bool(reported) and _canonical_path_str(reported) == _canonical_path_str(self.pgdata)

    def start(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        if not (self.pgdata / 'PG_VERSION').is_file():
            log(f'Inicializando cluster PostgreSQL 16 descartavel em {self.pgdata} (porta 127.0.0.1:{self.port})...')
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
        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            | BELOW_NORMAL_PRIORITY_CLASS
        ) if WIN else 0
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
            # Conferir sempre se o nosso processo morreu ANTES de sondar a porta (evita corrida de porta).
            if self.proc.poll() is not None:
                self._close_log()
                txt = self.pglog.read_text(encoding='utf-8', errors='replace') if self.pglog.is_file() else ''
                raise RuntimeError(f'PostgreSQL descartavel encerrou ao iniciar (porta {self.port}):\n{txt[-2000:]}')
            if self._pidfile_matches() and self._ready():
                if not self._verify_cluster_identity():
                    self.stop()
                    raise RuntimeError(
                        f'Identidade do PostgreSQL na porta {self.port} nao corresponde ao cluster descartavel '
                        f'desta execucao ({self.pgdata}). Recusado para evitar colisao entre execucoes.'
                    )
                log(f'PostgreSQL 16 descartavel pronto e verificado (PID {self.proc.pid}, porta 127.0.0.1:{self.port}).')
                return
            time.sleep(0.5)
        self.stop()
        raise RuntimeError('PostgreSQL descartavel nao respondeu em 30s.')

    def create_database(self, dbname: str) -> str:
        if not re.fullmatch(r'[a-z0-9_]+', dbname) or 'test' not in dbname:
            raise ValueError(f'Nome de banco de teste invalido: {dbname}')
        if self.proc is None or self.proc.poll() is not None or not self._verify_cluster_identity():
            raise RuntimeError('Cluster PostgreSQL descartavel indisponivel ou identidade divergente.')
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
    """Divide backend/tests em blocos seriais. Mesmos arquivos do ci.yml (que roda a pasta toda com pytest-xdist)."""
    files = sorted((repo_root / 'backend' / 'tests').glob('test_*.py'), key=lambda p: p.name)
    return [
        str(p.relative_to(repo_root).as_posix())
        for idx, p in enumerate(files, start=1)
        if idx % total_shards == shard % total_shards
    ]


def run_tracked(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    tracker: ProcessTracker,
    *,
    stage_label: str = '',
    checker=None,
    confirm_unverified: bool = False,
    during_poll_seconds: float = 5.0,
) -> RunOutcome:
    """Executa subprocesso em prioridade reduzida monitorando sessao ativa DURANTE a etapa."""
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | BELOW_NORMAL_PRIORITY_CLASS) if WIN else 0
    proc = tracker.register(
        subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            creationflags=flags,
            start_new_session=not WIN,
        )
    )
    next_check = time.monotonic() + max(0.2, during_poll_seconds)
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                return RunOutcome(returncode=rc)
            if checker is not None and time.monotonic() >= next_check:
                next_check = time.monotonic() + max(0.2, during_poll_seconds)
                res = checker()
                if res.status == 'active':
                    log(
                        f'SESSAO ATIVA DURANTE [{stage_label}] ({"; ".join(res.reasons)}): '
                        f'interrompendo somente o subprocesso de teste PID {proc.pid}.'
                    )
                    tracker.terminate_pid_tree(proc)
                    return RunOutcome(returncode=None, interrupted_reason='active', details=res.reasons)
                if res.status == 'unknown' and not confirm_unverified:
                    log(
                        f'VERIFICACAO INDISPONIVEL DURANTE [{stage_label}] ({"; ".join(res.reasons)}): '
                        f'interrompendo fail-closed o subprocesso de teste PID {proc.pid}.'
                    )
                    tracker.terminate_pid_tree(proc)
                    return RunOutcome(returncode=None, interrupted_reason='unknown', details=res.reasons)
            time.sleep(0.25)
    finally:
        if proc.poll() is None:
            tracker.terminate_pid_tree(proc)
        tracker.unregister(proc)


def ensure_frontend_deps(
    repo_root: Path,
    test_home: Path,
    run_env_dir: Path,
    tracker: ProcessTracker,
    *,
    checker=None,
    confirm_unverified: bool = False,
    during_poll_seconds: float = 5.0,
) -> RunOutcome:
    frontend = repo_root / 'frontend'
    lock = frontend / 'package-lock.json'
    nm = frontend / 'node_modules'
    mark = nm / '.ci_local_lock_hash'
    want = file_sha256(lock)
    if nm.is_dir() and mark.is_file() and mark.read_text(encoding='utf-8').strip() == want:
        return RunOutcome(returncode=0)
    log('Instalando dependencias do frontend neste worktree (npm ci)...')
    npm_cache = test_home / 'npm-cache'
    npm_cache.mkdir(parents=True, exist_ok=True)
    env = sanitized_base_env({'npm_config_cache': str(npm_cache)}, run_env_dir=run_env_dir)
    out = run_tracked(
        [npm_executable(), 'ci', '--no-audit', '--no-fund'],
        frontend,
        env,
        tracker,
        stage_label='Frontend (npm ci)',
        checker=checker,
        confirm_unverified=confirm_unverified,
        during_poll_seconds=during_poll_seconds,
    )
    if out.interrupted_reason:
        return out
    if out.returncode != 0:
        raise RuntimeError(f'npm ci falhou com codigo {out.returncode}.')
    nm.mkdir(parents=True, exist_ok=True)
    mark.write_text(want, encoding='utf-8')
    return out


def has_libjerasure() -> bool:
    if WIN:
        return False
    return bool(ctypes.util.find_library('Jerasure') or ctypes.util.find_library('jerasure'))


def parse_only_groups(only_arg: str) -> set[str]:
    valid_groups = {'unit', 'integration', 'spectator', 'frontend'}
    if not only_arg:
        return set(valid_groups)
    selected = {g.strip().lower() for g in only_arg.split(',') if g.strip()}
    if not selected:
        raise ValueError('--only informado sem nenhum grupo valido (use: unit,integration,spectator,frontend).')
    unknown = selected - valid_groups
    if unknown:
        raise ValueError(f'grupo(s) invalido(s) em --only: {", ".join(sorted(unknown))}')
    return selected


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
        print(f'  [{r.status:12s}] {r.name} ({r.duration_s:5.1f}s){counts}{extra}')
    print('-' * 78)
    failed = [r for r in results if r.status == STATUS_FAIL]
    cancelled = [r for r in results if r.status == STATUS_CANCELLED]
    interrupted = [r for r in results if r.status == STATUS_INTERRUPTED]
    not_covered = [r for r in results if r.status == STATUS_NOT_COVERED]
    passed = [r for r in results if r.status == STATUS_PASS]

    if pg_port is not None:
        print(f'  PostgreSQL 16 descartavel usado: 127.0.0.1:{pg_port} (encerrado e removido)')
    print(f'  Tempo total: {total_elapsed_s:.1f}s | Passou: {len(passed)} | Falhou: {len(failed)} | '
          f'Nao coberta: {len(not_covered)} | Cancelada: {len(cancelled)} | Interrompida: {len(interrupted)}')
    if not_covered:
        print('  NAO COBERTO LOCALMENTE (validado no CI Linux / GitHub Actions):')
        for r in not_covered:
            print(f'    - {r.name}: {r.detail}')
    if interrupted:
        print('  RESULTADO FINAL: INTERROMPIDO PELO USUARIO')
        print('=' * 78)
        return EXIT_INTERRUPTED
    if failed:
        print('  RESULTADO FINAL: FALHOU')
        print('=' * 78)
        return EXIT_TEST_FAILED
    if cancelled:
        unverified = any('verificacao indisponivel' in r.detail.lower() for r in cancelled)
        if unverified:
            print('  RESULTADO FINAL: CANCELADO (verificacao de sessao indisponivel — fail-closed)')
            print('=' * 78)
            return EXIT_UNVERIFIED_SESSION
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
                    help=f'Porta TCP para PostgreSQL 16 descartavel (padrao: livre a partir de {DEFAULT_PG_PORT}).')
    ap.add_argument('--pg-bin', default=None, help='Pasta bin do PostgreSQL 16.')
    ap.add_argument('--python', dest='python_exe', default=None, help='Executavel Python 3.12.')
    ap.add_argument('--test-home', default=None, help='Diretorio do ambiente de teste (padrao: %%LOCALAPPDATA%%\\TimedeforaTest).')
    ap.add_argument('--reinstall-deps', action='store_true', help='Reinstala dependencias Python no venv de teste.')
    ap.add_argument('--no-download-pg', action='store_true', help='Nao baixa PostgreSQL portatil automaticamente.')
    ap.add_argument('--no-pause', action='store_true',
                    help='Em vez de pausar entre etapas se uma sessao de jogo comecar, cancela imediatamente.')
    ap.add_argument('--pause-poll-seconds', type=int, default=15, help='Intervalo de checagem durante pausa (s).')
    ap.add_argument('--pause-timeout-seconds', type=int, default=1800, help='Tempo maximo de pausa aguardando sessao (s).')
    ap.add_argument('--during-poll-seconds', type=float, default=5.0,
                    help='Intervalo de checagem de sessao ativa DURANTE cada etapa em execucao (s).')
    ap.add_argument('--confirm-unverified-session', action='store_true',
                    help='Confirmacao explicita quando nao e possivel verificar sessao ativa.')
    ap.add_argument('--json-report', default=None, help='Caminho opcional para gravar relatorio JSON da execucao.')
    return ap.parse_args(argv)


def _start_disposable_pg_with_retry(
    pg_bin: Path,
    run_dir: Path,
    requested_port: int | None,
    tracker: ProcessTracker,
) -> tuple[DisposablePostgres, int]:
    tried: set[int] = set()
    attempts = 1 if requested_port is not None else 3
    last_err: Exception | None = None
    for attempt in range(attempts):
        port = choose_pg_port(requested_port, exclude=tried)
        tried.add(port)
        pg = DisposablePostgres(pg_bin, run_dir, port, tracker)
        try:
            pg.start()
            return pg, port
        except RuntimeError as exc:
            last_err = exc
            pg.stop()
            if attempt + 1 < attempts:
                log(f'Colisao/falha na porta {port}; tentando outra porta descartavel...')
    raise RuntimeError(f'Nao foi possivel subir PostgreSQL 16 descartavel: {last_err}')


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    t_global = time.monotonic()

    test_home = Path(args.test_home) if args.test_home else default_test_home()
    try:
        assert_safe_paths(REPO_ROOT, test_home)
        selected_groups = parse_only_groups(args.only)
    except (RuntimeError, ValueError) as exc:
        log(f'ERRO: {exc}')
        return EXIT_ENV_ERROR

    confirm_unverified = bool(args.confirm_unverified_session)
    if not args.setup_only:
        ok, confirm_unverified, last_status = enforce_session_guard(
            stage_label='inicio',
            before_start=True,
            confirm_unverified=confirm_unverified,
            allow_pause=False,
        )
        if not ok:
            return EXIT_ACTIVE_SESSION if last_status == 'active' else EXIT_UNVERIFIED_SESSION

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
        log(f'PostgreSQL {CI_PG_MAJOR} encontrado: {pg_bin} ({pg_ver})')
        if 'frontend' in selected_groups and not args.setup_only:
            node_ver = check_node_version()
            log(f'Node.js encontrado: {node_ver}')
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
    run_env_dir = run_dir / 'env'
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

    def _record_interruption(key: str, name: str, elapsed: float, outcome: RunOutcome) -> None:
        if outcome.interrupted_reason == 'unknown':
            detail = f'verificacao indisponivel durante etapa: {"; ".join(outcome.details)}'
        else:
            detail = f'sessao ativa durante etapa: {"; ".join(outcome.details)}'
        results.append(StageResult(key, name, STATUS_CANCELLED, duration_s=elapsed, detail=detail))

    try:
        junit_dir.mkdir(parents=True, exist_ok=True)
        run_env_dir.mkdir(parents=True, exist_ok=True)
        if needs_pg:
            pg, pg_port = _start_disposable_pg_with_retry(pg_bin, run_dir, args.pg_port, tracker)

        def guard_between(label: str) -> tuple[bool, str]:
            nonlocal confirm_unverified
            ok_next, confirm_unverified, status_next = enforce_session_guard(
                stage_label=label,
                before_start=False,
                confirm_unverified=confirm_unverified,
                allow_pause=not args.no_pause,
                pause_poll_seconds=args.pause_poll_seconds,
                pause_timeout_seconds=args.pause_timeout_seconds,
            )
            return ok_next, status_next

        aborted = False

        # 1) Testes unitarios (backend + agent + installer media)
        if 'unit' in selected_groups and not aborted:
            ok_next, status_next = guard_between('Testes unitarios')
            if not ok_next:
                detail = 'verificacao indisponivel' if status_next == 'unknown' else 'sessao ativa'
                results.append(StageResult('unit', 'Testes unitarios', STATUS_CANCELLED, detail=detail))
                aborted = True
            else:
                assert pg is not None
                t0 = time.monotonic()
                dsn = pg.create_database('bug261_test')
                xml = junit_dir / 'unit.xml'
                env = sanitized_base_env({
                    'PYTHONPATH': py_path,
                    'DATABASE_URL': dsn,
                    'BUG261_TEST_DATABASE_URL': dsn,
                    'PAYMENT_PROVIDER': 'simulated',
                    'PG_BIN': str(pg_bin),
                    'PGTZ': 'America/Fortaleza',
                }, run_env_dir=run_env_dir)
                log('Executando: Testes unitarios (backend/unit_tests, agent/tests, installer/tests/test_media_requirements.py)...')
                with windows_high_res_timer():
                    out = run_tracked(
                        [
                            str(venv_py), '-m', 'pytest', '-q', '--tb=short',
                            'backend/unit_tests', 'agent/tests', 'installer/tests/test_media_requirements.py',
                            f'--junitxml={xml}',
                        ],
                        REPO_ROOT,
                        env,
                        tracker,
                        stage_label='Testes unitarios',
                        checker=check_active_game_session,
                        confirm_unverified=confirm_unverified,
                        during_poll_seconds=args.during_poll_seconds,
                    )
                if out.interrupted_reason:
                    _record_interruption('unit', 'Testes unitarios (backend + agente + media)', time.monotonic() - t0, out)
                    aborted = True
                else:
                    counts = parse_junit_counts(xml)
                    results.append(StageResult(
                        key='unit',
                        name='Testes unitarios (backend + agente + media)',
                        status=STATUS_PASS if out.returncode == 0 else STATUS_FAIL,
                        duration_s=time.monotonic() - t0,
                        tests_total=counts[0] if counts else None,
                        tests_failed=counts[1] if counts else None,
                        tests_skipped=counts[2] if counts else None,
                    ))

            # Etapa Linux-only do job unit: libJerasure
            if not aborted:
                if has_libjerasure():
                    t0 = time.monotonic()
                    env = sanitized_base_env(
                        {'PYTHONPATH': py_path, 'REQUIRE_JERASURE': '1'},
                        run_env_dir=run_env_dir,
                    )
                    out = run_tracked(
                        [str(venv_py), '-m', 'pytest', '-q', '--tb=short', 'agent/tests/test_fec.py', '-k', 'jerasure'],
                        REPO_ROOT,
                        env,
                        tracker,
                        stage_label='FEC libJerasure',
                        checker=check_active_game_session,
                        confirm_unverified=confirm_unverified,
                        during_poll_seconds=args.during_poll_seconds,
                    )
                    if out.interrupted_reason:
                        _record_interruption('fec_jerasure', 'Referencia independente FEC (libJerasure)', time.monotonic() - t0, out)
                        aborted = True
                    else:
                        results.append(StageResult(
                            key='fec_jerasure',
                            name='Referencia independente FEC (libJerasure)',
                            status=STATUS_PASS if out.returncode == 0 else STATUS_FAIL,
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
        if 'integration' in selected_groups and not aborted:
            assert pg is not None
            for shard in (1, 2, 3):
                label = f'Testes de integracao ({shard}/3)'
                ok_next, status_next = guard_between(label)
                if not ok_next:
                    detail = 'verificacao indisponivel' if status_next == 'unknown' else 'sessao ativa'
                    results.append(StageResult(f'integration_{shard}', label, STATUS_CANCELLED, detail=detail))
                    aborted = True
                    break
                t0 = time.monotonic()
                shard_files = select_integration_shards(REPO_ROOT, shard, 3)
                dsn = pg.create_database(f'locaplay_test_s{shard}')
                xml = junit_dir / f'integration-{shard}.xml'
                env = sanitized_base_env({
                    'PYTHONPATH': py_path,
                    'TEST_DATABASE_URL': dsn,
                    'PGTZ': 'America/Fortaleza',
                }, run_env_dir=run_env_dir)
                log(f'Executando: {label} ({len(shard_files)} arquivos)...')
                out = run_tracked(
                    [str(venv_py), '-m', 'pytest', '-q', '--tb=short', *shard_files, f'--junitxml={xml}'],
                    REPO_ROOT,
                    env,
                    tracker,
                    stage_label=label,
                    checker=check_active_game_session,
                    confirm_unverified=confirm_unverified,
                    during_poll_seconds=args.during_poll_seconds,
                )
                if out.interrupted_reason:
                    _record_interruption(f'integration_{shard}', label, time.monotonic() - t0, out)
                    aborted = True
                    break
                counts = parse_junit_counts(xml)
                results.append(StageResult(
                    key=f'integration_{shard}',
                    name=label,
                    status=STATUS_PASS if out.returncode == 0 else STATUS_FAIL,
                    duration_s=time.monotonic() - t0,
                    tests_total=counts[0] if counts else None,
                    tests_failed=counts[1] if counts else None,
                    tests_skipped=counts[2] if counts else None,
                ))

        # 3) Autoridade distribuida de espectadores (MEL-0133)
        if 'spectator' in selected_groups and not aborted:
            label = 'Autoridade distribuida de espectadores (MEL-0133)'
            ok_next, status_next = guard_between(label)
            if not ok_next:
                detail = 'verificacao indisponivel' if status_next == 'unknown' else 'sessao ativa'
                results.append(StageResult('spectator_database', label, STATUS_CANCELLED, detail=detail))
                aborted = True
            else:
                assert pg is not None
                t0 = time.monotonic()
                dsn = pg.create_database('mel0133_local_test')
                env = sanitized_base_env({
                    'PYTHONPATH': py_path,
                    'MEL0133_TEST_DSN': dsn,
                    'PGTZ': 'America/Fortaleza',
                }, run_env_dir=run_env_dir)
                log(f'Executando: {label}...')
                out = run_tracked(
                    [str(venv_py), '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_mel0133_database.py', '-v'],
                    REPO_ROOT,
                    env,
                    tracker,
                    stage_label=label,
                    checker=check_active_game_session,
                    confirm_unverified=confirm_unverified,
                    during_poll_seconds=args.during_poll_seconds,
                )
                if out.interrupted_reason:
                    _record_interruption('spectator_database', label, time.monotonic() - t0, out)
                    aborted = True
                else:
                    results.append(StageResult(
                        key='spectator_database',
                        name=label,
                        status=STATUS_PASS if out.returncode == 0 else STATUS_FAIL,
                        duration_s=time.monotonic() - t0,
                    ))

        # 4) Frontend: lint, testes e build
        if 'frontend' in selected_groups and not aborted:
            frontend_dir = REPO_ROOT / 'frontend'
            npm_cache = test_home / 'npm-cache'
            npm_cache.mkdir(parents=True, exist_ok=True)
            fe_env = sanitized_base_env({'npm_config_cache': str(npm_cache)}, run_env_dir=run_env_dir)

            ok_next, status_next = guard_between('Frontend (dependencias e lint)')
            if not ok_next:
                detail = 'verificacao indisponivel' if status_next == 'unknown' else 'sessao ativa'
                results.append(StageResult('frontend_lint', 'Frontend: lint', STATUS_CANCELLED, detail=detail))
                aborted = True
            else:
                deps_out = ensure_frontend_deps(
                    REPO_ROOT, test_home, run_env_dir, tracker,
                    checker=check_active_game_session,
                    confirm_unverified=confirm_unverified,
                    during_poll_seconds=args.during_poll_seconds,
                )
                if deps_out.interrupted_reason:
                    _record_interruption('frontend_lint', 'Frontend: dependencias (npm ci)', 0.0, deps_out)
                    aborted = True

            if not aborted:
                t0 = time.monotonic()
                log('Executando: Frontend lint (npm run lint)...')
                out = run_tracked(
                    [npm_executable(), 'run', 'lint'], frontend_dir, fe_env, tracker,
                    stage_label='Frontend lint', checker=check_active_game_session,
                    confirm_unverified=confirm_unverified, during_poll_seconds=args.during_poll_seconds,
                )
                if out.interrupted_reason:
                    _record_interruption('frontend_lint', 'Frontend: lint (tsc --noEmit)', time.monotonic() - t0, out)
                    aborted = True
                else:
                    results.append(StageResult(
                        key='frontend_lint',
                        name='Frontend: lint (tsc --noEmit)',
                        status=STATUS_PASS if out.returncode == 0 else STATUS_FAIL,
                        duration_s=time.monotonic() - t0,
                    ))

            if not aborted:
                ok_next, status_next = guard_between('Frontend (testes)')
                if not ok_next:
                    detail = 'verificacao indisponivel' if status_next == 'unknown' else 'sessao ativa'
                    results.append(StageResult('frontend_test', 'Frontend: testes', STATUS_CANCELLED, detail=detail))
                    aborted = True
                else:
                    t0 = time.monotonic()
                    log('Executando: Frontend testes (test:features + spectator-session.test.cjs)...')
                    out1 = run_tracked(
                        [npm_executable(), 'run', 'test:features'], frontend_dir, fe_env, tracker,
                        stage_label='Frontend test:features', checker=check_active_game_session,
                        confirm_unverified=confirm_unverified, during_poll_seconds=args.during_poll_seconds,
                    )
                    if out1.interrupted_reason:
                        _record_interruption('frontend_test', 'Frontend: testes (features + spectator lease)', time.monotonic() - t0, out1)
                        aborted = True
                    else:
                        out2 = run_tracked(
                            [node_executable(), '--test', 'tests/spectator-session.test.cjs'], frontend_dir, fe_env, tracker,
                            stage_label='Frontend spectator-session', checker=check_active_game_session,
                            confirm_unverified=confirm_unverified, during_poll_seconds=args.during_poll_seconds,
                        )
                        if out2.interrupted_reason:
                            _record_interruption('frontend_test', 'Frontend: testes (features + spectator lease)', time.monotonic() - t0, out2)
                            aborted = True
                        else:
                            results.append(StageResult(
                                key='frontend_test',
                                name='Frontend: testes (features + spectator lease)',
                                status=STATUS_PASS if (out1.returncode == 0 and out2.returncode == 0) else STATUS_FAIL,
                                duration_s=time.monotonic() - t0,
                            ))

            if not aborted:
                ok_next, status_next = guard_between('Frontend (build)')
                if not ok_next:
                    detail = 'verificacao indisponivel' if status_next == 'unknown' else 'sessao ativa'
                    results.append(StageResult('frontend_build', 'Frontend: build', STATUS_CANCELLED, detail=detail))
                    aborted = True
                else:
                    t0 = time.monotonic()
                    log('Executando: Frontend build (npm run build)...')
                    out = run_tracked(
                        [npm_executable(), 'run', 'build'], frontend_dir, fe_env, tracker,
                        stage_label='Frontend build', checker=check_active_game_session,
                        confirm_unverified=confirm_unverified, during_poll_seconds=args.during_poll_seconds,
                    )
                    if out.interrupted_reason:
                        _record_interruption('frontend_build', 'Frontend: build (next build)', time.monotonic() - t0, out)
                        aborted = True
                    else:
                        results.append(StageResult(
                            key='frontend_build',
                            name='Frontend: build (next build)',
                            status=STATUS_PASS if out.returncode == 0 else STATUS_FAIL,
                            duration_s=time.monotonic() - t0,
                        ))

    except KeyboardInterrupt:
        log('Interrupcao recebida (Ctrl+C); encerrando apenas os processos iniciados por este script...')
        results.append(StageResult('interrupted', 'Execucao interrompida pelo usuario', STATUS_INTERRUPTED))
    except Exception as exc:
        log(f'ERRO inesperado durante execucao: {exc}')
        results.append(StageResult('error', 'Erro interno do runner local', STATUS_FAIL, detail=str(exc)))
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
