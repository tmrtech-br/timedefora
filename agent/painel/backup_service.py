"""Operações de backup e restauração do painel, reutilizando o motor em installer/ (card 452).

Regras de segurança:
- Reutiliza `installer/engine.py` e `installer/history.py` como fonte única de validações.
- Senha transita apenas em memória durante a operação, nunca em URL, histórico, log ou resposta.
- Sem auto-elevação pelo painel (`allow_elevation=False`).
- Restauração exige confirmação explícita e verificação fail-closed de ausência de sessão ativa.
- Iniciar serviços e consultar API após restaurar só acontecem com confirmação explícita,
  nunca com sessão ativa (ou verificação indisponível) e nunca em ambiente de testes.
- Apenas uma operação por vez (lock exclusivo).
"""
from __future__ import annotations

import hashlib
import inspect
import os
import secrets
import sys
import time
from pathlib import Path
from threading import Lock
from typing import Callable

from . import logs

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PLAN_TTL_S = 300.0
MAX_PLANS = 16


def _ensure_installer_importable() -> None:
    root_str = str(_REPO_ROOT)
    if (_REPO_ROOT / 'installer').is_dir() and root_str not in sys.path:
        sys.path.insert(0, root_str)


def _in_test_environment() -> bool:
    return bool(os.environ.get('PYTEST_CURRENT_TEST') or os.environ.get('TDF_PAINEL_TEST_MODE') == '1')


def _normalize_session_guard(raw) -> tuple[str, list[str]]:
    status = getattr(raw, 'status', None)
    reasons = getattr(raw, 'reasons', None)
    if isinstance(raw, dict):
        status = raw.get('status')
        reasons = raw.get('reasons')
    if status not in ('idle', 'active', 'unknown'):
        return 'unknown', ['Resposta inválida do verificador de sessão ativa.']
    return status, [logs.redact(str(r))[:200] for r in (reasons or []) if str(r).strip()]


def _domain_exception_types() -> tuple[type[BaseException], ...]:
    try:
        _ensure_installer_importable()
        from installer.engine import StageError
        from installer.files import BackupError
        from installer.vault import VaultError
        return (StageError, BackupError, VaultError)
    except Exception:
        return ()


def _safe_error_message(exc: BaseException, password: str) -> str:
    domain_types = _domain_exception_types()
    if domain_types and isinstance(exc, domain_types):
        msg = logs.redact(str(exc)).strip()
        if msg and (not password or password not in msg):
            return msg[:300]
    # Exceções externas podem conter senha ou caminhos de perfil.
    return 'Não foi possível concluir. Confira o backup e as permissões.'


def _is_link(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        attrs = getattr(path.lstat(), 'st_file_attributes', 0)
        return bool(attrs & 1024)
    except OSError:
        return False


def _has_link_in_path(path: Path) -> bool:
    for p in (path, *path.parents):
        if _is_link(p):
            return True
    return False


def _sanitize_missing(items, password: str = '') -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for raw in (items or []):
        text = logs.redact(str(raw or '').strip())
        if not text:
            continue
        if password and password in text:
            text = 'Parte omitida por segurança.'
        text = text[:240]
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            clean.append(text)
    return clean


def _sanitize_warnings(items, password: str = '') -> list[str]:
    clean: list[str] = []
    for raw in (items or []):
        text = logs.redact(str(raw or '').strip())
        if not text:
            continue
        if password and password in text:
            continue
        text = text[:300]
        if text not in clean:
            clean.append(text)
    return clean


def _format_partial_detail(missing: list[str], *, max_inline: int = 8) -> str:
    if not missing:
        return ''
    shown = missing[:max_inline]
    extra = len(missing) - len(shown)
    joined = '; '.join(shown)
    if extra > 0:
        joined += f'; e mais {extra} parte(s)'
    return joined


def _with_partial_warning(warnings: list[str], missing: list[str], partial: bool) -> list[str]:
    cleaned = [w for w in (warnings or []) if str(w or '').strip()]
    if not partial:
        return cleaned
    # Substitui o aviso genérico do motor ("Backup PARCIAL: N parte(s) ficaram fora.") pelo aviso com os nomes.
    filtered = [w for w in cleaned if not w.startswith('Backup PARCIAL:')]
    if missing:
        detail = _format_partial_detail(missing)
        warning_line = f'Backup parcial ({len(missing)} parte(s) fora): {detail}.'
    else:
        warning_line = 'Backup parcial: algumas partes ficaram fora.'
    if warning_line not in filtered:
        filtered.insert(0, warning_line)
    return filtered


def _call_with_supported_kwargs(factory, **kwargs):
    """Passa kwargs suportados pela fábrica (preserva compatibilidade com dublês simples)."""
    try:
        sig = inspect.signature(factory)
    except (TypeError, ValueError):
        return factory(**kwargs)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return factory(**kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return factory(**filtered)


def _instantiate_installer(factory, settings, hooks):
    try:
        sig = inspect.signature(factory)
        params = sig.parameters
        if 'hooks' in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return factory(settings, hooks=hooks)
    except (TypeError, ValueError):
        pass
    return factory(settings)


class BackupService:
    def __init__(
        self,
        installer_factory=None,
        settings_factory=None,
        *,
        runner_factory=None,
        hooks_factory=None,
        history_module=None,
        history_dir: Path | None = None,
        session_checker: Callable[[], object] | None = None,
        in_test_mode: bool | None = None,
        default_root: Path | None = None,
        installer_hooks=None,
        plan_ttl_s: float = DEFAULT_PLAN_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._lock = Lock()
        self._status_lock = Lock()
        self._installer_factory = installer_factory
        self._settings_factory = settings_factory
        self._runner_factory = runner_factory
        self._hooks_factory = hooks_factory
        self._history_module = history_module
        self._history_dir = history_dir
        self._session_checker = session_checker
        self._in_test_mode = in_test_mode
        self._default_root = default_root or Path(r'E:\LocadoraOnline')
        self._installer_hooks = installer_hooks
        self._plan_ttl_s = max(1.0, float(plan_ttl_s))
        self._clock = clock
        self._plans: dict[str, dict] = {}
        self._last_status: dict = {
            'rodando': False,
            'operacao': '',
            'modo': '',
            'progresso': 0,
            'etapas': [],
            'ok': None,
            'parcial': False,
            'mensagem': '',
            'avisos': [],
        }

    def _is_test_mode(self) -> bool:
        if self._in_test_mode is not None:
            return bool(self._in_test_mode)
        return _in_test_environment()

    def _factories(self):
        if self._installer_factory is None or self._settings_factory is None:
            _ensure_installer_importable()
            from installer.engine import Hooks, Installer, Runner, Settings
            return (
                self._installer_factory or Installer,
                self._settings_factory or Settings,
                self._runner_factory or Runner,
                self._hooks_factory or Hooks,
            )
        runner_factory = self._runner_factory
        hooks_factory = self._hooks_factory
        if runner_factory is None or hooks_factory is None:
            try:
                _ensure_installer_importable()
                from installer.engine import Hooks, Runner
                runner_factory = runner_factory or Runner
                hooks_factory = hooks_factory or Hooks
            except Exception:
                pass
        return self._installer_factory, self._settings_factory, runner_factory, hooks_factory

    def _history(self):
        if self._history_module is not None:
            return self._history_module
        _ensure_installer_importable()
        from installer import history as inst_history
        return inst_history

    def _record_history(self, operation: str, scope: str, path: str | Path, ok: bool, partial: bool = False) -> None:
        # Só grava quando um diretório explícito foi injetado ou quando usamos o motor real fora de mocks simples.
        if self._history_dir is None and self._installer_factory is not None and self._history_module is None:
            return
        try:
            self._history().add(operation, scope, str(path), bool(ok), base=self._history_dir, partial=bool(partial))
        except Exception:
            pass

    def _check_session_idle(self) -> tuple[bool, str]:
        if self._session_checker is None:
            try:
                from .test_supervisor import check_trusted_game_session
                res = check_trusted_game_session()
                status, reasons = _normalize_session_guard(res)
            except Exception:
                return False, 'Não foi possível verificar se há sessão de jogo ativa (bloqueio preventivo).'
        else:
            try:
                status, reasons = _normalize_session_guard(self._session_checker())
            except Exception:
                return False, 'Falha ao verificar sessão de jogo ativa (bloqueio preventivo).'
        if status == 'idle':
            return True, ''
        detail = '; '.join(reasons) or ('sessão ativa' if status == 'active' else 'verificação indisponível')
        if status == 'active':
            return False, f'Operação bloqueada: há sessão de jogo ativa ({detail}).'
        return False, f'Operação bloqueada: verificação de sessão indisponível ({detail}).'

    @staticmethod
    def _plan_fingerprint(backup: str, resolved_root: str, scope: str) -> str:
        """Assinatura determinística do alvo conferido (sem armazenar senha)."""
        b_path = Path(backup)
        r_path = Path(resolved_root)
        try:
            b_canon = str(b_path.resolve()).casefold()
        except OSError:
            b_canon = os.path.abspath(backup).casefold()
        try:
            r_canon = str(r_path.resolve()).casefold()
        except OSError:
            r_canon = os.path.abspath(resolved_root).casefold()
        try:
            st = b_path.stat()
            stat_sig = f'{st.st_mtime_ns}:{st.st_size}:{int(b_path.is_file())}'
        except OSError:
            stat_sig = 'missing'
        payload = f'{b_canon}|{r_canon}|{scope}|{stat_sig}'.encode('utf-8')
        return hashlib.sha256(payload).hexdigest()

    def _issue_plan(self, backup: str, resolved_root: str, scope: str) -> str:
        now = self._clock()
        fp = self._plan_fingerprint(backup, resolved_root, scope)
        plan_id = secrets.token_urlsafe(24)
        with self._status_lock:
            expired = [pid for pid, item in self._plans.items() if now > item['expires_at']]
            for pid in expired:
                self._plans.pop(pid, None)
            while len(self._plans) >= MAX_PLANS:
                oldest = next(iter(self._plans))
                self._plans.pop(oldest, None)
            self._plans[plan_id] = {'fingerprint': fp, 'expires_at': now + self._plan_ttl_s}
        return plan_id

    def _consume_plan(self, plan_id: str, backup: str, resolved_root: str, scope: str) -> tuple[bool, str]:
        pid = str(plan_id or '').strip()
        if not pid:
            return False, 'Plano de restauração ausente. Execute "Conferir restauração" antes de restaurar.'
        now = self._clock()
        fp = self._plan_fingerprint(backup, resolved_root, scope)
        with self._status_lock:
            entry = self._plans.get(pid)
            if entry is None:
                return False, 'Plano de restauração inválido ou já utilizado. Execute "Conferir restauração" novamente.'
            if now > entry['expires_at']:
                self._plans.pop(pid, None)
                return False, 'O plano de restauração expirou. Execute "Conferir restauração" novamente.'
            if entry['fingerprint'] != fp:
                return False, 'Os parâmetros ou o arquivo de backup mudaram após a conferência. Execute "Conferir restauração" novamente.'
            self._plans.pop(pid, None)
        return True, ''

    def _build_hooks(self, hooks_factory, *, allow_service_start: bool):
        base = self._installer_hooks
        if hooks_factory is None:
            return base

        def _can_start():
            if self._is_test_mode():
                return False, 'Início de serviços e consulta à API bloqueados em ambiente de testes.'
            if not allow_service_start:
                return False, 'Serviços não foram iniciados automaticamente (requer confirmação explícita).'
            return self._check_session_idle()

        if base is not None:
            # Preserva ganchos injetados e aplica guarda adicional em can_start_services
            prev_guard = getattr(base, 'can_start_services', None)

            def _combined_guard():
                ok, reason = _can_start()
                if not ok:
                    return False, reason
                if prev_guard is not None:
                    res = prev_guard()
                    if isinstance(res, tuple):
                        return bool(res[0]), str(res[1] or '')
                    return bool(res), '' if res else 'Bloqueado pelo gancho de segurança.'
                return True, ''

            return hooks_factory(
                no_orca=getattr(base, 'no_orca', None),
                command=getattr(base, 'command', None),
                ps=getattr(base, 'ps', None),
                start_services=getattr(base, 'start_services', None),
                check_health=getattr(base, 'check_health', None),
                probe_service=getattr(base, 'probe_service', None),
                elevate_firewall=getattr(base, 'elevate_firewall', None),
                can_start_services=_combined_guard,
            )
        return hooks_factory(can_start_services=_can_start)

    def _update_status(self, **kwargs) -> None:
        with self._status_lock:
            self._last_status.update(kwargs)

    def status(self) -> dict:
        with self._status_lock:
            return {
                **self._last_status,
                'etapas': [dict(e) for e in self._last_status.get('etapas', [])],
                'avisos': list(self._last_status.get('avisos', [])),
            }

    def history(self) -> dict:
        try:
            items = self._history().load(base=self._history_dir)
        except Exception:
            items = []
        safe_items = []
        for item in items:
            if not isinstance(item, dict):
                continue
            safe_items.append({
                'quando': str(item.get('when') or ''),
                'operacao': str(item.get('operation') or ''),
                'modo': str(item.get('scope') or ''),
                'caminho': logs.redact(str(item.get('path') or ''))[:300],
                'ok': bool(item.get('ok')),
                'parcial': bool(item.get('partial')),
            })
        return {'ok': True, 'itens': safe_items, 'raiz_padrao': str(self._default_root)}

    def _validate_inputs(self, backup, root, password, scope) -> tuple[bool, str, str]:
        if scope not in ('sistema', 'full'):
            return False, '', 'Operação ou modo inválido.'
        if not all(isinstance(x, str) for x in (backup, root, password)):
            return False, '', 'Dados inválidos.'
        resolved_root = root.strip() or str(self._default_root)
        if not backup.strip():
            return False, '', 'Informe o caminho do backup.'
        return True, resolved_root, ''

    @staticmethod
    def _resolve_backup_source(backup: str) -> tuple[str, bool, str]:
        """Se o caminho informado for uma pasta, usa o `.tdfbackup` mais novo dela.

        Preserva compatibilidade com pastas legadas (`MANIFESTO.sha256` / `segredos.tdfvault`)
        e nunca segue symlinks ou junctions.
        """
        raw = backup.strip()
        if not raw:
            return '', False, 'Informe o caminho do backup.'
        path = Path(raw)
        if _has_link_in_path(path):
            return '', False, 'Links e junctions não são permitidos nas pastas selecionadas.'
        if not path.is_dir():
            return raw, False, ''
        try:
            entries = list(path.iterdir())
        except OSError:
            return '', False, 'Não foi possível ler a pasta de backup informada.'

        candidates: list[tuple[int, str, Path]] = []
        for entry in entries:
            if not entry.name.lower().endswith('.tdfbackup'):
                continue
            if _is_link(entry):
                return '', False, 'Links e junctions não são permitidos nos arquivos de backup.'
            try:
                if not entry.is_file():
                    continue
                st = entry.stat()
            except OSError:
                continue
            candidates.append((st.st_mtime_ns, entry.name.casefold(), entry))

        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]))
            return str(candidates[-1][2]), True, ''

        if (path / 'MANIFESTO.sha256').is_file() or (path / 'segredos.tdfvault').is_file():
            return raw, False, ''

        return '', False, 'Nenhum arquivo .tdfbackup encontrado na pasta informada.'

    def execute(self, operation: str, backup: str, root: str, password: str, scope: str):
        """Compatibilidade direta com verify e save."""
        if operation == 'verify':
            return self.verify(backup, root, password, scope)
        if operation == 'save':
            return self.save(backup, root, password, scope)
        return {'ok': False, 'mensagem': 'Operação ou modo inválido.'}

    def verify(self, backup: str, root: str, password: str, scope: str = 'sistema') -> dict:
        ok_in, resolved_root, err = self._validate_inputs(backup, root, password, scope)
        if not ok_in:
            return {'ok': False, 'mensagem': err}
        resolved_backup, from_dir, bak_err = self._resolve_backup_source(backup)
        if bak_err:
            return {'ok': False, 'mensagem': bak_err}
        if not self._lock.acquire(blocking=False):
            return {'ok': False, 'mensagem': 'Já existe uma operação de backup em andamento.'}
        settings = None
        try:
            self._update_status(rodando=True, operacao='verificar', modo=scope, progresso=10,
                                etapas=[], ok=None, parcial=False, mensagem='Verificando backup…', avisos=[])
            installer_factory, settings_factory, _, hooks_factory = self._factories()
            hooks = self._build_hooks(hooks_factory, allow_service_start=False)
            settings = _call_with_supported_kwargs(
                settings_factory,
                backup=Path(resolved_backup),
                root=Path(resolved_root),
                password=password,
                scope=scope,
                mode='restore',
                confirmed=True,
                allow_elevation=False,
                start_services=False,
                check_api=False,
            )
            installer = _instantiate_installer(installer_factory, settings, hooks)
            installer.preflight()

            header = getattr(installer, 'header', {}) or {}
            missing = _sanitize_missing(header.get('missing') or getattr(settings, 'missing', []) or [], password)
            parcial = bool(missing or header.get('partial'))
            avisos = _with_partial_warning([], missing, parcial)
            if parcial:
                detail = _format_partial_detail(missing, max_inline=5)
                msg = (
                    f'Backup verificado (parcial). Nenhum arquivo foi alterado. Ficaram fora: {detail}.'
                    if detail else
                    'Backup verificado (parcial). Nenhum arquivo foi alterado.'
                )
            else:
                msg = 'Backup verificado com sucesso. Nenhum arquivo foi alterado.'
            res = {
                'ok': True,
                'mensagem': msg,
                'parcial': parcial,
                'arquivo': resolved_backup,
                'resolvido_de_pasta': from_dir,
                'modo_arquivo': str(header.get('mode') or scope),
                'criado_em': str(header.get('created') or ''),
                'arquivos': int(header.get('files') or 0),
                'avisos': avisos,
                'faltantes': missing,
            }
            self._record_history('verificar', scope, resolved_backup, True, partial=parcial)
            self._update_status(rodando=False, progresso=100, ok=True, parcial=parcial, mensagem=res['mensagem'], avisos=avisos)
            return res
        except Exception as exc:
            msg = _safe_error_message(exc, password)
            self._record_history('verificar', scope, resolved_backup, False)
            self._update_status(rodando=False, progresso=0, ok=False, mensagem=msg)
            return {'ok': False, 'mensagem': msg}
        finally:
            if settings is not None and hasattr(settings, 'password'):
                settings.password = ''
            self._lock.release()

    def preview_restore(self, backup: str, root: str, password: str, scope: str = 'sistema') -> dict:
        """Verifica o backup e calcula o plano de substituições/preservados sem gravar nada."""
        ok_in, resolved_root, err = self._validate_inputs(backup, root, password, scope)
        if not ok_in:
            return {'ok': False, 'mensagem': err}
        resolved_backup, from_dir, bak_err = self._resolve_backup_source(backup)
        if bak_err:
            return {'ok': False, 'mensagem': bak_err}
        if not self._lock.acquire(blocking=False):
            return {'ok': False, 'mensagem': 'Já existe uma operação de backup em andamento.'}
        settings = None
        try:
            self._update_status(rodando=True, operacao='conferir_restauracao', modo=scope, progresso=10,
                                etapas=[], ok=None, parcial=False, mensagem='Conferindo plano de restauração…', avisos=[])
            installer_factory, settings_factory, _, hooks_factory = self._factories()
            hooks = self._build_hooks(hooks_factory, allow_service_start=False)
            settings = _call_with_supported_kwargs(
                settings_factory,
                backup=Path(resolved_backup),
                root=Path(resolved_root),
                password=password,
                scope=scope,
                mode='restore',
                confirmed=True,
                allow_elevation=False,
                start_services=False,
                check_api=False,
            )
            installer = _instantiate_installer(installer_factory, settings, hooks)
            installer.preflight()

            counts = {'novos': 0, 'substituidos': 0, 'preservados': 0, 'segredos_mais_novos': 0}
            if getattr(installer, 'packed', False) and hasattr(installer, 'preview'):
                counts, _ = installer.preview()
            elif hasattr(installer, 'preview_folder'):
                installer.preview_folder()
                counts['segredos_mais_novos'] = len(getattr(installer, 'newer_secrets', []))

            newer_files = list(getattr(installer, 'newer_files', []) or [])
            newer_secrets = list(getattr(installer, 'newer_secrets', []) or [])
            header = getattr(installer, 'header', {}) or {}
            missing = _sanitize_missing(header.get('missing') or getattr(settings, 'missing', []) or [], password)
            parcial = bool(missing or header.get('partial'))
            avisos = [
                'O banco de dados na nuvem (Supabase) não está incluído neste backup.',
                'Etapas que exigem administrador (como regra de firewall) não elevam permissões automaticamente pelo painel.',
                'Serviços não serão iniciados nem a API consultada sem confirmação explícita e ausência de sessão ativa.',
            ]
            if newer_secrets:
                avisos.append(
                    f'{len(newer_secrets)} segredo(s) (.dpapi) mais novos ou sem data confiável serão preservados, '
                    'salvo confirmação explícita para sobrescrever.'
                )
            avisos = _with_partial_warning(avisos, missing, parcial)
            plan_id = self._issue_plan(resolved_backup, resolved_root, scope)
            res = {
                'ok': True,
                'plano_id': plan_id,
                'plano_expira_em_s': int(self._plan_ttl_s),
                'mensagem': 'Plano de restauração conferido. Nenhum arquivo foi gravado.',
                'arquivo': resolved_backup,
                'resolvido_de_pasta': from_dir,
                'modo_arquivo': str(header.get('mode') or scope),
                'criado_em': str(header.get('created') or ''),
                'parcial': parcial,
                'faltantes': missing,
                'contagem': counts,
                'arquivos_mais_novos': newer_files[:50],
                'segredos_mais_novos': newer_secrets[:50],
                'exige_confirmacao_substituicao': True,
                'exige_confirmacao_segredos': bool(newer_secrets),
                'avisos': avisos,
            }
            self._update_status(rodando=False, progresso=100, ok=True, parcial=res['parcial'],
                                mensagem=res['mensagem'], avisos=avisos)
            return res
        except Exception as exc:
            msg = _safe_error_message(exc, password)
            self._update_status(rodando=False, progresso=0, ok=False, mensagem=msg)
            return {'ok': False, 'mensagem': msg}
        finally:
            if settings is not None and hasattr(settings, 'password'):
                settings.password = ''
            self._lock.release()

    def save(self, backup: str, root: str, password: str, scope: str = 'sistema') -> dict:
        ok_in, resolved_root, err = self._validate_inputs(backup, root, password, scope)
        if not ok_in:
            return {'ok': False, 'mensagem': err}
        if not self._lock.acquire(blocking=False):
            return {'ok': False, 'mensagem': 'Já existe uma operação de backup em andamento.'}
        settings = None
        try:
            self._update_status(rodando=True, operacao='criar', modo=scope, progresso=0,
                                etapas=[], ok=None, parcial=False, mensagem='Criando backup…', avisos=[])
            installer_factory, settings_factory, _, hooks_factory = self._factories()
            hooks = self._build_hooks(hooks_factory, allow_service_start=False)
            settings = _call_with_supported_kwargs(
                settings_factory,
                backup=Path(backup),
                root=Path(resolved_root),
                password=password,
                scope=scope,
                mode='save',
                confirmed=False,
                allow_elevation=False,
                start_services=False,
                check_api=False,
                progress=lambda pct: self._update_status(progresso=int(pct)),
            )
            installer = _instantiate_installer(installer_factory, settings, hooks)
            installer.preflight()
            installer.save()

            missing = _sanitize_missing(getattr(settings, 'missing', []) or [], password)
            raw_warnings = _sanitize_warnings(getattr(settings, 'warnings', []) or [], password)
            result_path = getattr(settings, 'result', None)
            parcial = bool(missing)
            warnings = _with_partial_warning(raw_warnings, missing, parcial)
            if parcial:
                detail = _format_partial_detail(missing, max_inline=5)
                msg = f'Backup criado com avisos (parcial). Ficaram fora: {detail}.'
            else:
                msg = 'Operação concluída.'
            self._record_history('criar', scope, result_path or backup, True, partial=parcial)
            self._update_status(rodando=False, progresso=100, ok=True, parcial=parcial,
                                mensagem=msg, avisos=warnings)
            return {
                'ok': True,
                'mensagem': msg,
                'parcial': parcial,
                'arquivo': str(result_path) if result_path else '',
                'avisos': warnings,
                'faltantes': missing,
            }
        except Exception as exc:
            msg = _safe_error_message(exc, password)
            self._record_history('criar', scope, backup, False)
            self._update_status(rodando=False, progresso=0, ok=False, mensagem=msg)
            return {'ok': False, 'mensagem': msg}
        finally:
            if settings is not None and hasattr(settings, 'password'):
                settings.password = ''
            self._lock.release()

    def restore(
        self,
        backup: str,
        root: str,
        password: str,
        scope: str = 'sistema',
        *,
        confirmed: bool = False,
        plan_id: str = '',
        overwrite_newer_secrets: bool = False,
        confirm_start_services: bool = False,
        confirm_check_api: bool = False,
    ) -> dict:
        """Executa restauração segura reutilizando `installer/engine.py` com ganchos injetáveis."""
        ok_in, resolved_root, err = self._validate_inputs(backup, root, password, scope)
        if not ok_in:
            return {'ok': False, 'mensagem': err}
        if not confirmed:
            return {
                'ok': False,
                'mensagem': 'Confira o plano de restauração e confirme explicitamente antes de gravar arquivos.',
            }

        # Bloqueio fail-closed antes de qualquer escrita caso haja sessão de jogo ativa ou desconhecida
        idle_ok, idle_msg = self._check_session_idle()
        if not idle_ok:
            return {'ok': False, 'bloqueado': True, 'mensagem': idle_msg}

        resolved_backup, from_dir, bak_err = self._resolve_backup_source(backup)
        if bak_err:
            return {'ok': False, 'mensagem': bak_err}

        # Valida e consome o plano conferido (uso único, com TTL e assinatura do arquivo/raiz/modo)
        plan_ok, plan_msg = self._consume_plan(plan_id, resolved_backup, resolved_root, scope)
        if not plan_ok:
            return {'ok': False, 'mensagem': plan_msg}

        if not self._lock.acquire(blocking=False):
            return {'ok': False, 'mensagem': 'Já existe uma operação de backup em andamento.'}

        test_mode = self._is_test_mode()
        allow_start = bool(confirm_start_services) and not test_mode
        allow_api = bool(confirm_check_api) and allow_start and not test_mode
        settings = None
        try:
            installer_factory, settings_factory, runner_factory, hooks_factory = self._factories()
            hooks = self._build_hooks(hooks_factory, allow_service_start=allow_start)
            settings = _call_with_supported_kwargs(
                settings_factory,
                backup=Path(resolved_backup),
                root=Path(resolved_root),
                password=password,
                scope=scope,
                mode='restore',
                confirmed=True,
                overwrite_newer_secrets=bool(overwrite_newer_secrets),
                allow_elevation=False,
                start_services=allow_start,
                check_api=allow_api,
                progress=lambda pct: self._update_status(progresso=int(pct)),
            )
            installer = _instantiate_installer(installer_factory, settings, hooks)
            steps = installer.steps() if hasattr(installer, 'steps') else [
                ('Conferir backup e senha', installer.preflight),
                ('Restaurar arquivos', installer.restore),
            ]
            step_rows = [{'nome': name, 'estado': 'pendente'} for name, _ in steps]
            self._update_status(
                rodando=True, operacao='restaurar', modo=scope, progresso=0,
                etapas=step_rows, ok=None, parcial=False, mensagem='Restaurando backup…', avisos=[],
            )

            def _notify(index: int, state: str):
                safe_state = logs.redact(str(state))
                if password and password in safe_state:
                    safe_state = 'Falha nesta etapa.'
                if 0 <= index < len(step_rows):
                    step_rows[index]['estado'] = safe_state
                done = sum(1 for r in step_rows if r['estado'] == 'OK')
                pct = int(done * 100 / max(len(step_rows), 1))
                self._update_status(etapas=[dict(r) for r in step_rows], progresso=pct)

            if runner_factory is not None:
                ok = bool(runner_factory(steps).run(_notify))
            else:
                ok = True
                for idx, (_, fn) in enumerate(steps):
                    _notify(idx, 'Executando')
                    fn()
                    _notify(idx, 'OK')

            header = getattr(installer, 'header', {}) or {}
            missing = _sanitize_missing(header.get('missing') or getattr(settings, 'missing', []) or [], password)
            raw_warnings = _sanitize_warnings(getattr(settings, 'warnings', []) or [], password)
            if test_mode and (confirm_start_services or confirm_check_api):
                raw_warnings.append('Início de serviços e consulta à API foram bloqueados em modo de testes.')
            preserved = list(getattr(settings, 'preserved_newer', []) or [])
            header_partial = bool(missing or header.get('partial'))
            warnings = _with_partial_warning(raw_warnings, missing, header_partial)
            parcial = bool(warnings or preserved or header_partial)
            if ok:
                msg = 'Restauração concluída com avisos.' if warnings else 'Restauração concluída.'
            else:
                failed = next((r['estado'] for r in step_rows if r['estado'] not in ('OK', 'pendente', 'Executando')), '')
                msg = failed or 'A restauração foi interrompida com erro.'

            self._record_history('restaurar', scope, resolved_backup, ok, partial=parcial)
            self._update_status(
                rodando=False, progresso=100 if ok else self._last_status.get('progresso', 0),
                etapas=[dict(r) for r in step_rows], ok=ok, parcial=parcial,
                mensagem=msg, avisos=warnings,
            )
            return {
                'ok': ok,
                'mensagem': msg,
                'parcial': parcial,
                'arquivo': resolved_backup,
                'resolvido_de_pasta': from_dir,
                'etapas': step_rows,
                'avisos': warnings,
                'faltantes': missing,
                'preservados': preserved[:100],
                'relatorio': logs.redact(str(getattr(settings, 'report', '') or ''))[:4000],
            }
        except Exception as exc:
            msg = _safe_error_message(exc, password)
            self._record_history('restaurar', scope, resolved_backup, False)
            self._update_status(rodando=False, progresso=0, ok=False, mensagem=msg)
            return {'ok': False, 'mensagem': msg}
        finally:
            if settings is not None and hasattr(settings, 'password'):
                settings.password = ''
            self._lock.release()
