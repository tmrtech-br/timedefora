"""Supervisor de testes locais do painel (card 451).

Regras de segurança:
- Uma única execução por vez (lock exclusivo + proteção contra duplo clique).
- Argumentos fixos para `scripts/ci_local.py`, sem entrada livre de linha de comando.
- Nunca expõe nem passa `--confirm-unverified-session` ou `--no-pause`.
- Bloqueia início, retomada e etapas quando houver sessão ativa ou verificação indisponível (fail-closed).
- Pausa cooperativa somente entre etapas (não promete suspensão imediata de subprocessos).
- Parar encerra exclusivamente a árvore de processos iniciada por esta execução (nunca por nome).
- Saída em streaming com limite de linhas e redação de segredos (`painel.logs.redact`).
- Tempo medido com relógio monotônico e recuperação explícita após reinício do painel.
"""
from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import psutil

from . import logs

logger = logging.getLogger(__name__)

_URL_CREDS_RE = re.compile(r'([A-Za-z][A-Za-z0-9+.-]*://)[^\s/]+@')
_URL_QUERY_RE = re.compile(r'([A-Za-z][A-Za-z0-9+.-]*://[^\s"\'?]+)\?[^\s"\']+')
_AUTH_HEADER_RE = re.compile(r'(?i)(\bauthorization["\']?\s*[:=]\s*["\']?)(?:bearer|basic)\s+[^\s"\',}]+')
_USER_DIR_WITH_SEP_RE = re.compile(r'(?i)(\busers(?:\\+|/+)|/home/)[^/\\"\'<>|:;=*?\r\n]+(?=[/\\])')
_USER_DIR_QUOTED_RE = re.compile(r'(?i)(["\'][^"\'\r\n]*\busers(?:\\+|/+)|["\']/home/)[^/\\"\'\r\n]+(?=["\'])')
_USER_DIR_FALLBACK_RE = re.compile(r'(?i)(\busers(?:\\+|/+)|/home/)[^/\\\s"\'<>|]+')

WIN = os.name == 'nt'
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

EXIT_OK = 0
EXIT_TEST_FAILED = 1
EXIT_ENV_ERROR = 2
EXIT_ACTIVE_SESSION = 20
EXIT_UNVERIFIED_SESSION = 21
EXIT_INTERRUPTED = 130

MAX_LOG_LINES = 800
MAX_LINE_LEN = 600
MAX_HISTORY = 30

STAGES: tuple[tuple[str, str], ...] = (
    ('unit', 'Testes unitários'),
    ('integration', 'Testes de integração'),
    ('spectator', 'Espectadores (MEL-0133)'),
    ('frontend', 'Frontend (lint, testes e build)'),
)

ACTIVE_STATES = frozenset({'rodando', 'pausando'})
RESUMABLE_STATES = frozenset({'pausado', 'interrompido_sessao', 'interrompido_indisponivel'})
_TRUSTED_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WORKTREES_ROOT = Path(os.environ.get('TDF_WORKTREES_ROOT') or r'E:\LocadoraOnline\_worktrees')

_TRUSTED_CHECKER_LOCK = threading.Lock()
_TRUSTED_CHECKER_CACHE: dict[tuple[str, int], Callable[[], object]] = {}


@dataclass
class GuardResult:
    status: str  # 'idle', 'active', 'unknown'
    reasons: list[str] = field(default_factory=list)
    prod_running: bool = False


def _canonical_path_str(path: Path | str) -> str:
    raw = str(path).strip()
    if not raw:
        return ''
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = os.path.abspath(raw)
    norm = resolved.replace('\\', '/')
    norm = re.sub(r'/+', '/', norm).rstrip('/')
    return norm.casefold()


def _is_link_or_junction(path: Path) -> bool:
    """Detecta symlink ou junction/reparse point do Windows."""
    try:
        if path.is_symlink():
            return True
        st = path.lstat()
        return bool(getattr(st, 'st_file_attributes', 0) & 0x400)
    except OSError:
        return False


def _is_remote_or_unc(text: str) -> bool:
    if text.startswith(('\\\\', '//')):
        return True
    if WIN:
        drive = os.path.splitdrive(text)[0]
        if drive:
            try:
                return ctypes.windll.kernel32.GetDriveTypeW(drive + '\\') == 4
            except Exception:
                return False
    return False


def validate_worktree(repo_root: Path | str, *, allowed_root: Path | str | None = None) -> Path:
    """Valida que o diretório está dentro da pasta permitida de worktrees (sem traversal, UNC, junction ou produção)."""
    text = str(repo_root or '').strip()
    if not text:
        raise ValueError('Informe o diretório do worktree de desenvolvimento.')
    if _is_remote_or_unc(text):
        raise ValueError('Caminhos de rede (UNC ou unidade mapeada) não são permitidos como worktree.')
    candidate = Path(text)
    if not candidate.is_absolute():
        raise ValueError('O caminho do worktree deve ser absoluto.')
    if '..' in candidate.parts:
        raise ValueError('Traversal de diretório ("..") não é permitido no caminho do worktree.')
    if any(part.casefold() == 'locaplay' for part in candidate.parts):
        raise ValueError('Execução recusada em caminho de produção (locaplay). Use um worktree isolado.')

    base_root = Path(allowed_root) if allowed_root is not None else DEFAULT_WORKTREES_ROOT
    if _is_link_or_junction(base_root):
        raise ValueError('A pasta raiz de worktrees não pode ser link simbólico ou junction.')
    try:
        allowed_resolved = base_root.resolve(strict=True)
    except OSError:
        raise ValueError('Pasta permitida de worktrees indisponível.') from None
    if not allowed_resolved.is_dir():
        raise ValueError('Pasta permitida de worktrees inválida.')

    # Recusa symlinks e junctions em qualquer componente do caminho informado antes de resolver
    cur = candidate
    for _ in range(len(candidate.parts)):
        if _is_link_or_junction(cur):
            raise ValueError('Links simbólicos e junctions não são aceitos no caminho do worktree.')
        if cur.parent == cur:
            break
        cur = cur.parent

    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        raise ValueError('Worktree não encontrado.') from None
    if not resolved.is_dir():
        raise ValueError('O caminho do worktree deve ser uma pasta.')

    if any(part.casefold() == 'locaplay' for part in resolved.parts):
        raise ValueError('Execução recusada em caminho de produção (locaplay). Use um worktree isolado.')
    if resolved == allowed_resolved or not resolved.is_relative_to(allowed_resolved):
        raise ValueError(f'Worktree fora da pasta permitida ({allowed_resolved}).')

    git_entry = resolved / '.git'
    if not git_entry.exists() or _is_link_or_junction(git_entry):
        raise ValueError('A pasta informada não é um repositório ou worktree Git válido.')
    scripts_dir = resolved / 'scripts'
    script = scripts_dir / 'ci_local.py'
    if _is_link_or_junction(scripts_dir) or not script.is_file() or _is_link_or_junction(script):
        raise ValueError('scripts/ci_local.py não encontrado no worktree informado.')
    return resolved


def default_state_dir() -> Path:
    base = Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir())
    return base / 'TimedeforaTest' / 'painel-supervisor'


def _sanitize_error_reason(exc: BaseException) -> str:
    """Formata o motivo da exceção em linha única sem dados sensíveis."""
    exc_type = type(exc).__name__
    detail = ' '.join(str(exc).split())
    detail = _AUTH_HEADER_RE.sub(r'\1***', detail)
    detail = logs.redact(detail)
    detail = _URL_CREDS_RE.sub(r'\1***@', detail)
    detail = _URL_QUERY_RE.sub(r'\1?[redigido]', detail)
    detail = _USER_DIR_WITH_SEP_RE.sub(r'\1***', detail)
    detail = _USER_DIR_QUOTED_RE.sub(r'\1***', detail)
    detail = _USER_DIR_FALLBACK_RE.sub(r'\1***', detail)
    detail = detail[:240]
    return f'{exc_type}: {detail}' if detail else exc_type


def load_trusted_session_checker(trusted_repo_root: Path | None = None):
    """Carrega check_active_game_session apenas do repositório confiável do painel, nunca do worktree sob teste."""
    base = (trusted_repo_root or _TRUSTED_REPO_ROOT).resolve(strict=True)
    scripts_dir = base / 'scripts'
    script = scripts_dir / 'ci_local.py'
    if _is_link_or_junction(scripts_dir) or not script.is_file() or _is_link_or_junction(script):
        raise RuntimeError('Verificador confiável de sessão (scripts/ci_local.py) indisponível.')
    key = (str(script), script.stat().st_mtime_ns)
    with _TRUSTED_CHECKER_LOCK:
        cached = _TRUSTED_CHECKER_CACHE.get(key)
        if cached is not None:
            return cached
        mod_id = hashlib.sha256(str(script).encode('utf-8')).hexdigest()[:12]
        mod_name = f'_painel_trusted_guard_{mod_id}'
        spec = importlib.util.spec_from_file_location(mod_name, script)
        if spec is None or spec.loader is None:
            raise RuntimeError('Não foi possível carregar o verificador confiável de sessão.')
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        try:
            spec.loader.exec_module(mod)
            fn = getattr(mod, 'check_active_game_session', None)
            if not callable(fn):
                raise RuntimeError('check_active_game_session ausente no verificador confiável de sessão.')
        except BaseException:
            if sys.modules.get(mod_name) is mod:
                sys.modules.pop(mod_name, None)
            raise
        _TRUSTED_CHECKER_CACHE[key] = fn
        return fn


def _check_trusted_game_session(trusted_repo_root: Path | None = None) -> tuple[GuardResult, str]:
    try:
        checker = load_trusted_session_checker(trusted_repo_root)
        return _normalize_guard(checker()), ''
    except Exception as exc:
        reason = _sanitize_error_reason(exc)
        logger.warning('Falha ao consultar sinais de sessão ativa: %s', reason)
        return GuardResult(status='unknown', reasons=['Falha ao consultar sinais de sessão ativa.']), reason


def check_trusted_game_session(trusted_repo_root: Path | None = None) -> GuardResult:
    """Consulta somente leitura de sessão ativa usando exclusivamente o repositório confiável (sem estado em disco)."""
    res, _ = _check_trusted_game_session(trusted_repo_root)
    return res


_DEFAULT_CHECK_TRUSTED_GAME_SESSION = check_trusted_game_session


def _normalize_guard(raw) -> GuardResult:
    status = getattr(raw, 'status', None)
    reasons = getattr(raw, 'reasons', None)
    prod_running = bool(getattr(raw, 'prod_running', False))
    if isinstance(raw, dict):
        status = raw.get('status')
        reasons = raw.get('reasons')
        prod_running = bool(raw.get('prod_running', False))
    if status not in ('idle', 'active', 'unknown'):
        return GuardResult(status='unknown', reasons=['resposta inválida do verificador de sessão'])
    clean_reasons = [logs.redact(str(r))[:240] for r in (reasons or []) if str(r).strip()]
    return GuardResult(status=status, reasons=clean_reasons, prod_running=prod_running)


def _git_head(repo_root: Path) -> str:
    try:
        res = subprocess.run(
            ['git', '-C', str(repo_root), 'rev-parse', 'HEAD'],
            capture_output=True, text=True, timeout=5,
            encoding='utf-8', errors='replace', creationflags=NO_WINDOW,
        )
        return res.stdout.strip() if res.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def _default_python_exe() -> str:
    return sys.executable or 'python'


def _default_popen(cmd: list[str], cwd: Path, env: dict[str, str]):
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if WIN else 0
    return subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding='utf-8',
        errors='replace',
        bufsize=1,
        creationflags=flags,
        start_new_session=not WIN,
    )


def _capture_create_time(proc) -> float | None:
    pid = getattr(proc, 'pid', None)
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        return psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        return None


def terminate_own_process_tree(proc, create_time: float | None = None, wait_timeout: float = 5.0) -> None:
    """Encerra exclusivamente a árvore de processos iniciada por `proc`, nunca por nome."""
    if proc is None:
        return
    if proc.poll() is not None and create_time is None:
        return
    pid = getattr(proc, 'pid', None)
    if isinstance(pid, int) and pid > 0 and create_time is not None:
        try:
            root = psutil.Process(pid)
            if abs(root.create_time() - create_time) < 1.0:
                targets = root.children(recursive=True)
                targets.append(root)
                for p in targets:
                    try:
                        p.terminate()
                    except (psutil.Error, OSError):
                        pass
                _, alive = psutil.wait_procs(targets, timeout=wait_timeout)
                for p in alive:
                    try:
                        p.kill()
                    except (psutil.Error, OSError):
                        pass
                return
        except (psutil.Error, OSError):
            pass
    # Fallback para objetos fake em testes unitários ou se o processo já terminou
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=min(wait_timeout, 2.0))
            except Exception:
                proc.kill()
    except Exception:
        pass


class TestSupervisor:
    """Supervisor de execuções locais do `scripts/ci_local.py` para o painel."""

    __test__ = False

    def __init__(
        self,
        *,
        default_repo_root: Path | None = None,
        allowed_worktrees_root: Path | None = None,
        trusted_repo_root: Path | None = None,
        state_dir: Path | None = None,
        session_checker: Callable[[], object] | None = None,
        popen_fn: Callable[[list[str], Path, dict[str, str]], object] | None = None,
        python_exe: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        during_poll_seconds: float = 2.0,
        git_head_fn: Callable[[Path], str] = _git_head,
    ):
        self.default_repo_root = default_repo_root or _TRUSTED_REPO_ROOT
        self.allowed_worktrees_root = Path(allowed_worktrees_root) if allowed_worktrees_root is not None else DEFAULT_WORKTREES_ROOT
        self.trusted_repo_root = Path(trusted_repo_root) if trusted_repo_root is not None else _TRUSTED_REPO_ROOT
        self.state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
        self._session_checker = session_checker
        self._popen_fn = popen_fn or _default_popen
        self._python_exe = python_exe or _default_python_exe()
        self._clock = clock
        self._during_poll_seconds = max(0.05, float(during_poll_seconds))
        self._git_head_fn = git_head_fn

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._current_proc = None
        self._current_create_time: float | None = None
        self._current_report_dir: Path | None = None

        self._run_id: str = ''
        self._worktree: str = ''
        self._commit: str = ''
        self._state: str = 'aguardando'
        self._result: str = ''
        self._approved: bool = False
        self._message: str = 'Nenhuma execução iniciada.'
        self._pause_requested: bool = False
        self._next_stage_index: int = 0
        self._current_stage_key: str = ''
        self._started_at: str = ''
        self._finished_at: str = ''
        self._elapsed_base_s: float = 0.0
        self._segment_start_mono: float | None = None
        self._guard_info: dict = {'status': 'unknown', 'reasons': ['Ainda não verificado.'], 'verificado_em': ''}
        self._stages: list[dict] = self._empty_stages()
        self._lines: deque[dict] = deque(maxlen=MAX_LOG_LINES)
        self._history: list[dict] = []

        self._load_persistent()

    # ---- persistência e recuperação após reinício ------------------------------------------------

    @property
    def _state_file(self) -> Path:
        return self.state_dir / 'state.json'

    @property
    def _history_file(self) -> Path:
        return self.state_dir / 'history.json'

    @staticmethod
    def _empty_stages() -> list[dict]:
        return [
            {'key': k, 'nome': name, 'estado': 'pendente', 'duracao_s': 0.0, 'detalhe': '', 'subetapas': []}
            for k, name in STAGES
        ]

    @staticmethod
    def _write_json_atomic(path: Path, data) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + '.tmp')
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(tmp, path)
        except OSError:
            pass

    def _persist_locked(self) -> None:
        payload = {
            'owner_pid': os.getpid(),
            'run_id': self._run_id,
            'worktree': self._worktree,
            'commit': self._commit,
            'estado': self._state,
            'resultado': self._result,
            'aprovado': self._approved,
            'mensagem': self._message,
            'next_stage_index': self._next_stage_index,
            'etapa_atual': self._current_stage_key,
            'iniciado_em': self._started_at,
            'finalizado_em': self._finished_at,
            'tempo_decorrido_s': round(self._elapsed_locked(), 2),
            'etapas': self._stages,
            'guarda': self._guard_info,
        }
        self._write_json_atomic(self._state_file, payload)
        self._write_json_atomic(self._history_file, self._history[:MAX_HISTORY])

    def _load_persistent(self) -> None:
        try:
            if self._history_file.is_file():
                raw_hist = json.loads(self._history_file.read_text(encoding='utf-8'))
                if isinstance(raw_hist, list):
                    self._history = [item for item in raw_hist if isinstance(item, dict)][:MAX_HISTORY]
        except (OSError, ValueError):
            self._history = []

        if not self._state_file.is_file():
            return
        try:
            data = json.loads(self._state_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return

        self._run_id = str(data.get('run_id') or '')
        self._worktree = str(data.get('worktree') or '')
        self._commit = str(data.get('commit') or '')
        self._state = str(data.get('estado') or 'aguardando')
        self._result = str(data.get('resultado') or '')
        self._approved = bool(data.get('aprovado', False))
        self._message = str(data.get('mensagem') or '')
        self._next_stage_index = int(data.get('next_stage_index') or 0)
        self._current_stage_key = str(data.get('etapa_atual') or '')
        self._started_at = str(data.get('iniciado_em') or '')
        self._finished_at = str(data.get('finalizado_em') or '')
        self._elapsed_base_s = float(data.get('tempo_decorrido_s') or 0.0)
        if isinstance(data.get('etapas'), list) and len(data['etapas']) == len(STAGES):
            self._stages = data['etapas']
        if isinstance(data.get('guarda'), dict):
            self._guard_info = data['guarda']

    def recover_stale_run(self) -> bool:
        """Marca execução órfã como supervisão perdida; chamado explicitamente apenas na inicialização do painel."""
        with self._lock:
            if self._state not in ACTIVE_STATES or (self._worker is not None and self._worker.is_alive()):
                return False
            self._state = 'supervisao_perdida'
            self._result = 'Supervisão perdida'
            self._approved = False
            self._finished_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
            self._message = 'O painel foi reiniciado durante a execução anterior; supervisão perdida.'
            for st in self._stages:
                if st.get('estado') == 'rodando':
                    st['estado'] = 'interrompido'
                    st['detalhe'] = 'Supervisão perdida após reinício do painel.'
            self._append_history_locked()
            self._persist_locked()
            return True

    def _append_history_locked(self) -> None:
        if not self._run_id:
            return
        entry = {
            'run_id': self._run_id,
            'iniciado_em': self._started_at,
            'finalizado_em': self._finished_at,
            'estado': self._state,
            'resultado': self._result or self._state,
            'aprovado': self._approved,
            'tempo_decorrido_s': round(self._elapsed_locked(), 2),
            'worktree': self._worktree,
            'commit': self._commit,
            'etapas': [
                {'key': s['key'], 'nome': s['nome'], 'estado': s['estado'], 'duracao_s': s['duracao_s']}
                for s in self._stages
            ],
        }
        self._history = [h for h in self._history if h.get('run_id') != self._run_id]
        self._history.insert(0, entry)
        self._history = self._history[:MAX_HISTORY]

    # ---- guarda de sessão (fail-closed, sem override) --------------------------------------------

    def _validate_wt(self, target: Path | str) -> Path:
        return validate_worktree(target, allowed_root=self.allowed_worktrees_root)

    def _run_session_check(self) -> GuardResult:
        error_reason = ''
        try:
            if self._session_checker is not None:
                res = _normalize_guard(self._session_checker())
            elif check_trusted_game_session is _DEFAULT_CHECK_TRUSTED_GAME_SESSION:
                # Carrega exclusivamente do repositório confiável do painel, nunca do worktree sob teste.
                res, error_reason = _check_trusted_game_session(self.trusted_repo_root)
            else:
                res = _normalize_guard(check_trusted_game_session(self.trusted_repo_root))
        except Exception as exc:
            error_reason = _sanitize_error_reason(exc)
            logger.warning('Falha ao consultar sinais de sessão ativa: %s', error_reason)
            res = GuardResult(status='unknown', reasons=['Falha ao consultar sinais de sessão ativa.'])
        now_iso = datetime.now(timezone.utc).isoformat(timespec='seconds')
        with self._lock:
            self._guard_info = {
                'status': res.status,
                'reasons': list(res.reasons),
                'prod_running': res.prod_running,
                'verificado_em': now_iso,
            }
            if error_reason:
                self._push_line_locked(f'Falha na verificação de sessão ativa: {error_reason}', 'erro')
        return res

    def _safe_default_worktree(self) -> str:
        """Retorna o worktree padrão apenas se for um worktree de desenvolvimento válido (nunca produção)."""
        for candidate in (self._worktree, str(self.default_repo_root)):
            if not candidate:
                continue
            try:
                return str(self._validate_wt(candidate))
            except ValueError:
                continue
        return ''

    def check_guard(self, worktree: str | None = None) -> dict:
        if worktree:
            try:
                self._validate_wt(worktree)
            except ValueError as exc:
                return {'status': 'unknown', 'reasons': [str(exc)], 'pode_executar': False}
        res = self._run_session_check()
        with self._lock:
            verificado_em = str(self._guard_info.get('verificado_em') or '')
        return {
            'status': res.status,
            'reasons': list(res.reasons),
            'prod_running': res.prod_running,
            'verificado_em': verificado_em,
            'pode_executar': res.status == 'idle',
        }

    # ---- tempo e logs ----------------------------------------------------------------------------

    def _elapsed_locked(self) -> float:
        if self._segment_start_mono is not None:
            return max(0.0, self._elapsed_base_s + (self._clock() - self._segment_start_mono))
        return max(0.0, self._elapsed_base_s)

    def _freeze_elapsed_locked(self) -> None:
        if self._segment_start_mono is not None:
            self._elapsed_base_s = self._elapsed_locked()
            self._segment_start_mono = None

    def _push_line_locked(self, text: str, level: str | None = None) -> None:
        cleaned = logs.redact(text.rstrip('\r\n'))[:MAX_LINE_LEN]
        if not cleaned.strip():
            return
        self._lines.append({'t': cleaned, 'n': level or logs.level_of(cleaned)})

    def _push_line(self, text: str, level: str | None = None) -> None:
        with self._lock:
            self._push_line_locked(text, level)

    # ---- comandos públicos -----------------------------------------------------------------------

    def _join_finishing_worker(self) -> None:
        """Aguarda brevemente o término do finally da thread anterior quando o estado já deixou de estar ativo."""
        with self._lock:
            worker = self._worker if self._state not in ACTIVE_STATES else None
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=2.0)

    def start(self, *, worktree: str | None = None) -> dict:
        if worktree is not None and str(worktree).strip():
            target_input = str(worktree).strip()
        else:
            target_input = self._safe_default_worktree()
            if not target_input:
                return {'ok': False, 'mensagem': 'Selecione um worktree de desenvolvimento antes de iniciar os testes.'}
        try:
            resolved = self._validate_wt(target_input)
        except ValueError as exc:
            return {'ok': False, 'mensagem': str(exc)}

        self._join_finishing_worker()

        # Verificação fail-closed antes de reservar o estado (usando guard confiável)
        guard = self._run_session_check()
        if guard.status != 'idle':
            motivo = '; '.join(guard.reasons) or 'Verificação de sessão indisponível.'
            with self._lock:
                if self._state not in ACTIVE_STATES:
                    self._state = 'bloqueado_sessao' if guard.status == 'active' else 'bloqueado_indisponivel'
                    self._result = 'Bloqueado'
                    self._approved = False
                    self._message = (
                        f'Sessão ativa detectada: {motivo}'
                        if guard.status == 'active'
                        else f'Verificação de sessão indisponível (bloqueio preventivo): {motivo}'
                    )
                    self._persist_locked()
            return {'ok': False, 'bloqueado': True, 'guarda': guard.status, 'mensagem': self._message}

        commit = self._git_head_fn(resolved)
        with self._lock:
            if self._state in ACTIVE_STATES or (self._worker is not None and self._worker.is_alive()):
                return {'ok': False, 'mensagem': 'Já existe uma execução de testes em andamento.'}

            # Revalidação dupla dentro do lock contra corrida entre checagem e início
            self._stop_event.clear()
            self._pause_requested = False
            self._run_id = f'run-{time.strftime("%Y%m%d-%H%M%S")}-{int(self._clock() * 1000) % 100000}'
            self._worktree = str(resolved)
            self._commit = commit
            self._state = 'rodando'
            self._result = 'Em andamento'
            self._approved = False
            self._message = 'Execução local iniciada.'
            self._next_stage_index = 0
            self._current_stage_key = STAGES[0][0]
            self._started_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
            self._finished_at = ''
            self._elapsed_base_s = 0.0
            self._segment_start_mono = self._clock()
            self._stages = self._empty_stages()
            self._lines.clear()
            self._push_line_locked(f'Execução {self._run_id} iniciada em {resolved.name}.', 'info')
            self._persist_locked()

            worker = threading.Thread(target=self._run_loop, args=(resolved,), daemon=True, name='painel-test-sup')
            self._worker = worker
            worker.start()

        return {'ok': True, 'run_id': self._run_id, 'mensagem': 'Execução local iniciada.'}

    def pause(self) -> dict:
        with self._lock:
            if self._state == 'pausando':
                return {'ok': True, 'mensagem': 'Pausa já solicitada para o fim da etapa atual.'}
            if self._state != 'rodando':
                return {'ok': False, 'mensagem': 'Nenhuma execução ativa para pausar.'}
            self._pause_requested = True
            self._state = 'pausando'
            self._message = 'Pausa solicitada. A execução pausará ao concluir a etapa atual.'
            self._push_line_locked(self._message, 'aviso')
            self._persist_locked()
            return {'ok': True, 'mensagem': self._message}

    def resume(self) -> dict:
        self._join_finishing_worker()
        with self._lock:
            if self._state in ACTIVE_STATES or (self._worker is not None and self._worker.is_alive()):
                return {'ok': False, 'mensagem': 'A execução já está em andamento.'}
            if self._state not in RESUMABLE_STATES:
                return {'ok': False, 'mensagem': 'Não há execução pausada ou interrompida para retomar.'}
            worktree_str = self._worktree
            next_idx = self._next_stage_index

        if next_idx >= len(STAGES):
            return {'ok': False, 'mensagem': 'Todas as etapas já foram concluídas.'}

        try:
            resolved = self._validate_wt(worktree_str)
        except ValueError as exc:
            return {'ok': False, 'mensagem': str(exc)}

        # Revalidar guarda de sessão antes de qualquer retomada (fail-closed)
        guard = self._run_session_check()
        if guard.status != 'idle':
            motivo = '; '.join(guard.reasons) or 'Verificação de sessão indisponível.'
            msg = (
                f'Retomada bloqueada por sessão ativa: {motivo}'
                if guard.status == 'active'
                else f'Retomada bloqueada por verificação indisponível: {motivo}'
            )
            with self._lock:
                self._message = msg
                self._push_line_locked(msg, 'aviso')
                self._persist_locked()
            return {'ok': False, 'bloqueado': True, 'guarda': guard.status, 'mensagem': msg}

        with self._lock:
            if self._state not in RESUMABLE_STATES or (self._worker is not None and self._worker.is_alive()):
                return {'ok': False, 'mensagem': 'Estado alterado; tente novamente.'}
            self._stop_event.clear()
            self._pause_requested = False
            self._state = 'rodando'
            self._result = 'Em andamento'
            self._message = f'Retomando a partir de {STAGES[next_idx][1]}.'
            self._segment_start_mono = self._clock()
            self._push_line_locked(self._message, 'info')
            self._persist_locked()

            worker = threading.Thread(target=self._run_loop, args=(resolved,), daemon=True, name='painel-test-sup')
            self._worker = worker
            worker.start()

        return {'ok': True, 'mensagem': self._message}

    def stop(self) -> dict:
        with self._lock:
            if self._state in RESUMABLE_STATES and (self._worker is None or not self._worker.is_alive()):
                self._state = 'cancelado'
                self._result = 'Cancelado'
                self._approved = False
                self._finished_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
                self._message = 'Execução cancelada pelo usuário.'
                self._push_line_locked(self._message, 'aviso')
                self._append_history_locked()
                self._persist_locked()
                return {'ok': True, 'mensagem': self._message}

            if self._state not in ACTIVE_STATES:
                return {'ok': False, 'mensagem': 'Nenhuma execução ativa para parar.'}

            self._stop_event.set()
            proc = self._current_proc
            ctime = self._current_create_time
            self._message = 'Parando a execução e encerrando apenas os subprocessos deste teste…'
            self._push_line_locked(self._message, 'aviso')

        if proc is not None:
            terminate_own_process_tree(proc, ctime)
        return {'ok': True, 'mensagem': 'Cancelamento solicitado.'}

    # ---- loop do worker --------------------------------------------------------------------------

    def _build_stage_command(self, repo_root: Path, stage_key: str, report_path: Path) -> list[str]:
        """Monta comando com argumentos estritamente fixos (sem flags de bypass)."""
        if stage_key not in {k for k, _ in STAGES}:
            raise ValueError('Etapa inválida.')
        script = repo_root / 'scripts' / 'ci_local.py'
        return [
            self._python_exe,
            str(script),
            '--only',
            stage_key,
            '--json-report',
            str(report_path),
        ]

    @staticmethod
    def _stage_env() -> dict[str, str]:
        env = dict(os.environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUTF8'] = '1'
        env['PYTHONUNBUFFERED'] = '1'
        return env

    def _run_loop(self, repo_root: Path) -> None:
        report_dir = Path(tempfile.mkdtemp(prefix='tdf-painel-test-'))
        with self._lock:
            self._current_report_dir = report_dir
        try:
            while True:
                with self._lock:
                    idx = self._next_stage_index
                    if idx >= len(STAGES):
                        self._finalize_completed_locked()
                        return
                    if self._stop_event.is_set():
                        self._finalize_stopped_locked()
                        return
                    if self._pause_requested:
                        self._pause_requested = False
                        self._freeze_elapsed_locked()
                        self._state = 'pausado'
                        self._result = 'Pausado'
                        self._message = f'Pausado antes de {STAGES[idx][1]}. Clique em Retomar quando desejar.'
                        self._push_line_locked(self._message, 'aviso')
                        self._persist_locked()
                        return
                    stage_key, stage_name = STAGES[idx]

                # Checagem fail-closed antes de cada etapa (também protege contra corrida antes de spawn)
                guard = self._run_session_check()
                if guard.status != 'idle':
                    self._handle_guard_interruption(idx, guard)
                    return

                stage_outcome = self._execute_stage(repo_root, idx, stage_key, stage_name, report_dir)
                if stage_outcome == 'stopped':
                    with self._lock:
                        self._finalize_stopped_locked()
                    return
                if stage_outcome in ('interrupted_active', 'interrupted_unknown'):
                    return

                with self._lock:
                    self._next_stage_index = idx + 1
                    self._persist_locked()
        except Exception:
            with self._lock:
                self._freeze_elapsed_locked()
                self._state = 'erro'
                self._result = 'Erro interno'
                self._approved = False
                self._finished_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
                self._message = 'Erro interno no supervisor de testes.'
                self._push_line_locked(self._message, 'erro')
                self._append_history_locked()
                self._persist_locked()
        finally:
            with self._lock:
                self._current_proc = None
                self._current_create_time = None
                self._current_report_dir = None
            try:
                for p in report_dir.glob('*'):
                    p.unlink(missing_ok=True)
                report_dir.rmdir()
            except OSError:
                pass

    def _handle_guard_interruption(self, idx: int, guard: GuardResult, dur: float = 0.0) -> None:
        stage_name = STAGES[idx][1]
        motivo = '; '.join(guard.reasons) or 'Verificação de sessão indisponível.'
        is_active = guard.status == 'active'
        with self._lock:
            self._freeze_elapsed_locked()
            self._stages[idx]['estado'] = 'interrompido'
            self._stages[idx]['duracao_s'] = round(dur, 2)
            self._stages[idx]['detalhe'] = (
                f'Interrompida por sessão ativa: {motivo}'
                if is_active
                else f'Interrompida por verificação indisponível: {motivo}'
            )
            self._state = 'interrompido_sessao' if is_active else 'interrompido_indisponivel'
            self._result = 'Interrompido (sessão ativa)' if is_active else 'Interrompido (verificação indisponível)'
            self._approved = False
            self._message = (
                f'Etapa "{stage_name}" interrompida: {motivo}. '
                'Aguarde condição segura e clique em Retomar.'
            )
            self._push_line_locked(self._message, 'aviso')
            self._persist_locked()

    def _execute_stage(self, repo_root: Path, idx: int, stage_key: str, stage_name: str, report_dir: Path) -> str:
        report_path = report_dir / f'{stage_key}.json'
        cmd = self._build_stage_command(repo_root, stage_key, report_path)
        t0 = self._clock()
        with self._lock:
            self._current_stage_key = stage_key
            self._stages[idx]['estado'] = 'rodando'
            self._stages[idx]['detalhe'] = ''
            self._push_line_locked(f'Iniciando etapa: {stage_name}…', 'info')
            self._persist_locked()

        try:
            proc = self._popen_fn(cmd, repo_root, self._stage_env())
        except OSError:
            dur = max(0.0, self._clock() - t0)
            with self._lock:
                self._stages[idx]['estado'] = 'falhou'
                self._stages[idx]['duracao_s'] = round(dur, 2)
                self._stages[idx]['detalhe'] = 'Não foi possível iniciar o processo de teste.'
                self._push_line_locked(self._stages[idx]['detalhe'], 'erro')
                self._persist_locked()
            return 'failed'

        ctime = _capture_create_time(proc)
        with self._lock:
            self._current_proc = proc
            self._current_create_time = ctime

        reader_done = threading.Event()

        def _drain():
            stream = getattr(proc, 'stdout', None)
            if stream is not None:
                try:
                    for raw_line in stream:
                        self._push_line(raw_line)
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            reader_done.set()

        reader = threading.Thread(target=_drain, daemon=True, name=f'painel-test-log-{stage_key}')
        reader.start()

        next_guard_at = self._clock() + self._during_poll_seconds
        interrupted_guard: GuardResult | None = None
        try:
            while True:
                rc = proc.poll()
                if rc is not None:
                    break
                if self._stop_event.is_set():
                    terminate_own_process_tree(proc, ctime)
                    break
                if self._clock() >= next_guard_at:
                    next_guard_at = self._clock() + self._during_poll_seconds
                    guard = self._run_session_check()
                    if guard.status != 'idle':
                        interrupted_guard = guard
                        terminate_own_process_tree(proc, ctime)
                        break
                time.sleep(0.05)
        finally:
            if proc.poll() is None:
                terminate_own_process_tree(proc, ctime)
            reader.join(timeout=2.0)
            with self._lock:
                self._current_proc = None
                self._current_create_time = None

        dur = max(0.0, self._clock() - t0)
        rc = proc.poll()

        if self._stop_event.is_set():
            with self._lock:
                self._stages[idx]['estado'] = 'cancelado'
                self._stages[idx]['duracao_s'] = round(dur, 2)
                self._stages[idx]['detalhe'] = 'Cancelada pelo usuário.'
            return 'stopped'

        if interrupted_guard is not None:
            self._handle_guard_interruption(idx, interrupted_guard, dur=dur)
            return 'interrupted_active' if interrupted_guard.status == 'active' else 'interrupted_unknown'

        if rc in (EXIT_ACTIVE_SESSION, EXIT_UNVERIFIED_SESSION):
            status = 'active' if rc == EXIT_ACTIVE_SESSION else 'unknown'
            reason = 'Sessão de jogo ativa detectada pelo runner.' if status == 'active' else 'Verificação de sessão indisponível no runner.'
            self._handle_guard_interruption(idx, GuardResult(status=status, reasons=[reason]), dur=dur)
            return 'interrupted_active' if status == 'active' else 'interrupted_unknown'

        sub_stages = self._read_report_stages(report_path)
        with self._lock:
            self._stages[idx]['duracao_s'] = round(dur, 2)
            self._stages[idx]['subetapas'] = sub_stages
            if rc == EXIT_OK:
                has_not_covered = any(s.get('status') == 'NAO COBERTA' for s in sub_stages)
                self._stages[idx]['estado'] = 'passou'
                self._stages[idx]['detalhe'] = (
                    'Passou (há etapa exclusiva de Linux marcada como NÃO COBERTA).'
                    if has_not_covered else 'Passou.'
                )
                self._push_line_locked(f'Etapa concluída: {stage_name} (PASSOU em {dur:.1f}s).', 'info')
                return 'passed'
            self._stages[idx]['estado'] = 'falhou'
            self._stages[idx]['detalhe'] = f'Falhou (código {rc}).'
            self._push_line_locked(f'Etapa falhou: {stage_name} (código {rc}).', 'erro')
            return 'failed'

    @staticmethod
    def _read_report_stages(report_path: Path) -> list[dict]:
        if not report_path.is_file():
            return []
        try:
            payload = json.loads(report_path.read_text(encoding='utf-8'))
            stages = payload.get('stages') or []
            result = []
            for st in stages:
                if not isinstance(st, dict):
                    continue
                result.append({
                    'key': str(st.get('key') or ''),
                    'name': str(st.get('name') or ''),
                    'status': str(st.get('status') or ''),
                    'duration_s': round(float(st.get('duration_s') or 0.0), 2),
                    'detail': logs.redact(str(st.get('detail') or ''))[:240],
                })
            return result
        except (OSError, ValueError, TypeError):
            return []

    def _finalize_stopped_locked(self) -> None:
        self._freeze_elapsed_locked()
        self._state = 'cancelado'
        self._result = 'Cancelado'
        self._approved = False
        self._finished_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        self._message = 'Execução cancelada pelo usuário.'
        self._push_line_locked(self._message, 'aviso')
        self._append_history_locked()
        self._persist_locked()

    def _finalize_completed_locked(self) -> None:
        self._freeze_elapsed_locked()
        self._finished_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        failed = [s for s in self._stages if s['estado'] != 'passou']
        if failed:
            self._state = 'falhou'
            self._result = 'Falhou'
            self._approved = False
            self._message = f'{len(failed)} etapa(s) falharam. Revise o registro antes de enviar alterações.'
            self._push_line_locked(self._message, 'erro')
        else:
            self._state = 'aprovado'
            self._result = 'Aprovado'
            self._approved = True
            self._message = 'Todas as etapas locais executáveis no Windows passaram.'
            self._push_line_locked(self._message, 'info')
        self._append_history_locked()
        self._persist_locked()

    # ---- consultas -------------------------------------------------------------------------------

    def last_approved_run(self, repo_root: Path | str, head_commit: str | None = None) -> dict | None:
        """Retorna a última execução local aprovada para o worktree (e commit, quando informado)."""
        target = _canonical_path_str(repo_root)
        with self._lock:
            candidates = list(self._history)
            if self._approved and self._run_id:
                candidates.insert(0, {
                    'run_id': self._run_id,
                    'aprovado': self._approved,
                    'worktree': self._worktree,
                    'commit': self._commit,
                    'finalizado_em': self._finished_at,
                    'resultado': self._result,
                })
        for entry in candidates:
            if not entry.get('aprovado'):
                continue
            if _canonical_path_str(entry.get('worktree') or '') != target:
                continue
            if head_commit and entry.get('commit') != head_commit:
                continue
            return dict(entry)
        return None

    def snapshot(self) -> dict:
        with self._lock:
            active = self._state in ACTIVE_STATES
            resumable = self._state in RESUMABLE_STATES
            current_name = '—'
            for st in self._stages:
                if st['key'] == self._current_stage_key:
                    current_name = st['nome']
                    break
            return {
                'run_id': self._run_id,
                'worktree': self._safe_default_worktree(),
                'commit': self._commit,
                'estado': self._state,
                'etapa_atual': current_name if self._run_id else '—',
                'etapas': [dict(s) for s in self._stages],
                'tempo_decorrido_s': round(self._elapsed_locked(), 1),
                'resultado': self._result or '—',
                'aprovado': self._approved,
                'mensagem': self._message,
                'iniciado_em': self._started_at,
                'finalizado_em': self._finished_at,
                'guarda': dict(self._guard_info),
                'linhas': list(self._lines),
                'historico': list(self._history),
                'pode_iniciar': not active,
                'pode_pausar': self._state == 'rodando',
                'pode_retomar': resumable,
                'pode_parar': active or resumable,
            }
