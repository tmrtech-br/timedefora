"""Estado e orquestração por console: preparar (acordar + conectar + abrir o jogo), sessão do jogador e testes.

Operações demoradas (acordar e conectar levam de 20 a 60 s) rodam em segundo plano; cada chamada da API
(limite de 5 s) recebe o andamento. A API repete a chamada até o prazo de tolerância.
Nenhum resultado é simulado: sucesso só com imagem real do console (captura da janela ou quadro decodificado).
A conversa com o console fica num "link" (links.py): chiaki-ng ou Remote Play direto.
"""
from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from . import connection_errors, discovery
from .chiaki import ChiakiError
from .config import AgentConfig
from .gamepad import GamepadUnavailable, PLAYER_BLOCKED
from .links import LinkError
from .telemetry import event, stage_context
from .input_timing import InputTiming
from . import identity

log = logging.getLogger('consoleagent.runtime')
DIRECT_ROUTES = ('lan', 'internet_port_forward')
PSN_NO_SESSION_SECONDS = 45      # chiaki-ng aberto sem sessão nenhuma após isso = tentativa perdida
PSN_RETRY_GAP_SECONDS = 15
PSN_CONNECT_BUDGET_SECONDS = 255
SCREEN_RECOVERY_MAX_SECONDS = 120.0
TITLE_CHECK_SECONDS = 60.0   # mínimo para conferir o título depois que o vídeo volta
TITLE_RETRY_SECONDS = 3.0
MEDIA_INCONCLUSIVE = ('Inconclusivo: sem quadro atual do console no agente. '
                      'Peça ao dono para conferir a rede/IP e o registro do console e refazer o preparo.')
JOB_STOP_TIMEOUT_SECONDS = 5
# MEL-0052: depois de B10/B12/B13/B26 o console não recebe nova conexão por este intervalo.
CONSOLE_BUSY_COOLDOWN_SECONDS = 120.0
# Teto da espera antes de tentar mesmo assim. A API cancela o preparo que não fica pronto em 90 s (LAN) ou
# 3 min (PSN) depois do início (backend/app/services/preparation.py): o teto do preparo pago precisa caber aí.
PAID_PREPARE_MAX_WAIT_SECONDS = {'lan': 15.0, 'internet_psn': 15.0}
ACTIVE_SESSION_MAX_WAIT_SECONDS = 15.0


@dataclass
class Target:
    console_id: str
    route: str
    host: str | None
    platform: str
    identifier: str
    nickname: str
    regist_key: str = ''
    passcode: str = ''
    profile: str = ''
    psn_gui_steps: list = field(default_factory=list)
    games: dict = field(default_factory=dict)
    psn_user: str = ''              # Remote Play direto: conta PSN usada (vazio = a registrada no console)
    psn_account_id: str = ''
    mac: str = ''
    resolution: str = '720p'
    fps: int = 30
    bitrate_kbps: int = 0           # 0 = padrão do método (Remote Play pela PSN usa 6 Mbps)
    codec: str = 'h264'
    local_host: str = ''            # IP do console na rede local (abrir/confirmar o jogo pelo sistema, mesmo na rota PSN)
    protected_identity: bool = False
    expected_account_id: str = field(default='', repr=False)
    approved_mac: str = field(default='', repr=False)
    approved_duid: str = field(default='', repr=False)
    expected_profile_name: str = field(default='', repr=False)
    profile_version: int = 0
    profile_name_unique: bool = False
    ps5_cloud_duid: str = field(default='', repr=False)
    ps5_cloud_binding_revision: tuple = field(default=(), repr=False)
    psn_device_uid: str = field(default='', repr=False)
    ps5_psn_authorized: bool = field(default=False, repr=False)
    psn_expected_account: str = field(default='', repr=False)
    ps5_association_revision: tuple = field(default=(), repr=False)
    ps5_lifecycle_enabled: bool = False
    player_count: int = 1
    primary_account_bytes: bytes = field(default=b'', repr=False)
    guest_account_bytes: bytes = field(default=b'', repr=False)

    @property
    def direct(self) -> bool:
        return self.route in DIRECT_ROUTES


def target_from(cfg: AgentConfig, console_id: str, body: dict) -> Target:
    """Junta o que a API envia (rota/endereço/qualidade) com o que só o agente guarda (chave, senha, roteiros)."""
    t = body.get('target') or {}
    settings = body.get('settings') or {}
    route = t.get('route') or settings.get('network_route') or body.get('route') or 'lan'
    ident = (t.get('console_identifier') or settings.get('console_identifier') or body.get('console_identifier') or '').strip()
    entry = cfg.consoles.get(ident) or cfg.consoles.get(console_id) or {}
    platform = t.get('platform_code') or body.get('platform_code') or entry.get('platform') or 'PS4'
    native_duid, native_account, canonical_account, association_revision = '', '', '', ()
    if platform == 'PS5' and route == 'internet_psn':
        from remoteplay.psn.native import normalize_duid
        if cfg.ps5_psn_native_enabled is not True:
            raise ValueError('Protótipo PS5 PSN desabilitado na configuração local.')
        association = t.get('ps5_association')
        if association is not None:
            from remoteplay.psn.native import validate_backend_association
            native_duid, native_account, canonical_account, association_revision = validate_backend_association(
                console_id, t, body.get('operational_lease'))
        elif entry.get('platform') != 'PS5':
            raise ValueError('Plataforma PS5 exige autorização local explícita.')
        else:
            native_duid = normalize_duid(entry.get('psn_device_uid'))
            native_account = entry.get('psn_account_id')
        if not isinstance(native_account, str) or not native_account.strip():
            raise ValueError('Conta PSN exige vínculo local explícito.')
        for source in (t, settings):
            if ('psn_device_uid' in source and not (association is not None and source['psn_device_uid'] is None)
                    and normalize_duid(source['psn_device_uid']) != native_duid):
                raise ValueError('DUID divergente da autorização local.')
            if 'psn_account_id' in source and source['psn_account_id'] != native_account:
                raise ValueError('Conta PSN divergente da autorização local.')
    for source in (entry, t, settings):
        if 'protected_identity' in source and type(source['protected_identity']) is not bool:
            identity.reject('modo protegido deve ser booleano explícito')
    protected = (cfg.screen_guard_enabled is True or entry.get('protected_identity') is True
                 or t.get('protected_identity') is True or settings.get('protected_identity') is True)
    expected_account = ''
    if protected:
        if entry.get('protected_identity') is not True or entry.get('qa_console_id') != console_id:
            identity.reject('console não autorizado para QA local')
        expected_account = identity.account_id(t.get('expected_account_id') or settings.get('expected_account_id') or '')
        for source in (t, settings):
            if source.get('expected_account_id') is not None and identity.account_id(source['expected_account_id']) != expected_account:
                identity.reject('contas esperadas divergentes no contrato')
        identity.device_id(entry.get('mac'))
        if route == 'internet_psn':
            identity.device_id(entry.get('approved_duid'), 'duid')
    host = entry.get('host') or t.get('host') or body.get('host')
    if not host and route == 'internet_port_forward':
        host = settings.get('public_host')
    if native_duid:
        host = None  # PSN nunca usa endereço LAN antigo como fallback.
    try:
        fps = int(t.get('fps') or settings.get('fps') or 30)
    except (TypeError, ValueError):
        fps = 30
    if fps not in (30, 60):
        fps = 30
    try:
        bitrate = int(t.get('bitrate_kbps') or settings.get('bitrate_kbps') or 0)
    except (TypeError, ValueError):
        bitrate = 0
    cloud_duid = str(entry.get('ps5_cloud_duid') or '')
    multiplayer = t.get('multiplayer')
    primary_bytes, guest_bytes, player_count = b'', b'', 1
    if multiplayer is not None:
        if (not isinstance(multiplayer, dict) or set(multiplayer) != {'player_count', 'guest_account_id'}
                or type(multiplayer['player_count']) is not int or multiplayer['player_count'] != 2
                or getattr(cfg, 'mel0049_guest_enabled', False) is not True
                or getattr(cfg, 'mel0049_gate_enabled', False) is not True
                or platform != 'PS5' or route != 'internet_psn' or not canonical_account
                or type(body.get('multiplayer_gate_generation')) is not int):
            raise ValueError('Segundo assento não autorizado ou configuração inválida.')
        guest = identity.account_id(multiplayer['guest_account_id'])
        if guest == canonical_account:
            raise ValueError('Segundo assento exige conta diferente do titular.')
        primary_bytes = int(canonical_account).to_bytes(8, 'little')
        guest_bytes = int(guest).to_bytes(8, 'little')
        player_count = 2
    cloud_binding_revision = ()
    if t.get('ps5_cloud_binding') is not None:
        from .cloud_binding import validate_cloud_binding
        bound_duid, cloud_binding_revision = validate_cloud_binding(console_id, t)
        if cloud_duid and cloud_duid != bound_duid:
            log.warning('ps5_cloud_conflito_legado console_id=%s acao=usando_vinculo_central', console_id)
        cloud_duid = bound_duid
    elif cloud_duid and platform == 'PS5':
        log.info('ps5_cloud_origem=legado_config_json console_id=%s', console_id)
    return Target(console_id=console_id, route=route, host=(host or '').strip() or None,
                  player_count=player_count, primary_account_bytes=primary_bytes, guest_account_bytes=guest_bytes,
                  ps5_lifecycle_enabled=t.get('ps5_lifecycle_enabled') is True,
                  psn_device_uid=native_duid or str(t.get('psn_device_uid') or ''),
                  ps5_psn_authorized=bool(native_duid),
                  psn_expected_account=canonical_account, ps5_association_revision=association_revision,
                  ps5_cloud_duid=cloud_duid, ps5_cloud_binding_revision=cloud_binding_revision,
                  expected_profile_name=str(t.get('expected_profile_name') or ''),
                  profile_version=t.get('profile_version', 0),
                  profile_name_unique=t.get('profile_name_unique') is True,
                  protected_identity=protected, expected_account_id=expected_account,
                  approved_mac=str(entry.get('mac') or '') if protected else '',
                  approved_duid=str(entry.get('approved_duid') or '') if protected else '',
                  platform=(t.get('platform_code') or body.get('platform_code') or entry.get('platform') or 'PS4'),
                  identifier=ident, nickname=(entry.get('nickname') or ident).strip(),
                  regist_key=str(entry.get('regist_key') or ''), passcode=str(entry.get('passcode') or ''),
                  profile=str(entry.get('profile') or ''), psn_gui_steps=list(entry.get('psn_gui_steps') or []),
                  games=dict(entry.get('games') or {}), psn_user=str(entry.get('psn_user') or ''),
                  psn_account_id=native_account or str(t.get('psn_account_id') or settings.get('psn_account_id') or ''),
                  mac=str(entry.get('mac') or ''), resolution=str(t.get('resolution') or settings.get('resolution') or '720p'),
                  fps=fps, codec=str(t.get('codec') or settings.get('codec') or 'h264'), bitrate_kbps=max(0, bitrate),
                  local_host='' if native_duid else str(entry.get('host') or t.get('local_host') or (host if route in DIRECT_ROUTES else '') or '').strip())


@dataclass
class Deps:
    """Dependências trocáveis (os testes usam dublês; nada de hardware)."""
    link: object
    discover: Callable = discovery.discover
    wake: Callable = discovery.wakeup
    sleep: Callable = time.sleep


class Cancelled(Exception):
    pass


class Fail(Exception):
    pass


class ConsoleBusy(Fail):
    """Pedido não pago dentro do intervalo: o console nem foi chamado."""


@dataclass
class Job:
    kind: str                      # connect | prepare
    game_slug: str | None
    state: str = 'running'         # running | ok | failed
    step: str = 'iniciando'
    message: str = ''
    started: float = field(default_factory=time.monotonic)
    data: dict = field(default_factory=dict)        # ex.: jogo reconhecido (title ID, nome)
    previous_error: str = ''
    identity: tuple = field(default_factory=tuple, repr=False)
    connection_identity: tuple = field(default_factory=tuple, repr=False)
    cancelled: threading.Event = field(default_factory=threading.Event, repr=False)
    thread: threading.Thread | None = field(default=None, repr=False)
    reservation_id: str = ''
    preparation_stage: str | None = None
    preparation_stage_token: object = field(default=None, repr=False)
    panel_test: bool = False
    console_id: str = ''
    reuse_logged: bool = False
    protected: bool = False      # preparo pago em curso ou pronto, aguardando a sessão dele
    preparation_game: dict = field(default_factory=dict, repr=False)

    reconnect_session: str | None = None
    reopening_game: bool = False
    activation_session: str | None = None

    def is_protected(self) -> bool:
        """Falhado, cancelado ou já usado por uma sessão não bloqueia painel nem reconexão."""
        return self.protected and not self.cancelled.is_set() and self.state in ('running', 'ok')


class ConsoleRuntime:
    PANEL_CONNECTION_SECONDS = 120.0
    RELEASE_ATTEMPTS = 2
    RELEASE_RETRY_SECONDS = 1.0
    BUSY_SESSION_RETRY_DELAYS = (5.0, 10.0)  # LAN, B10/B13: no máximo 3 aberturas por pedido
    MONITOR_INTERVAL = 1.0
    RECONNECT_INTERVAL = 5.0
    RECONNECT_LIMIT = 360.0  # teto local mesmo se a API deixar de responder
    REOPEN_LIMIT = 45.0
    REOPEN_OBSERVATION_MARGIN = 8.0  # polling 2 s + consulta 5 s + aplicação 1 s
    REOPEN_MIN_START = 15.0
    REOPEN_ANCHOR_WAIT = 15.0
    REOPEN_ANCHOR_INTERVAL = 2.0

    def __init__(self, cfg: AgentConfig, deps: Deps):
        self._ps_prompt_at: float | None = None
        self.cfg, self.d = cfg, deps
        self.pad = None
        self._console_error = None
        self._console_error_session = None
        self._console_error_since = None
        self._console_error_title = ''
        self._exit_target = None
        self._exit_title_id = ''
        self._exit_watch = None
        self._exit_reopening = False
        self._exit_check_at = 0.0
        self._exit_failed = False
        self._disconnect_observer = None
        self._screen_recovery = None
        self._detached_exit = None
        self._reopen_requests = set()
        self._reopen_attempts = 0
        self._reopen_last_at = 0.0
        self._console_error_at = 0.0
        self._console_error_outages = []
        self._console_error_sequence = (1 << 62) | (uuid.uuid4().int & ((1 << 61) - 1))
        self.session_id: str | None = None
        self.job: Job | None = None
        self.ready_game: str | None = None       # jogo aberto pela última preparação bem-sucedida
        self.woke = False                        # esta preparação acordou o console (rede local)
        self._lock = threading.RLock()
        self.input_lock_timing = InputTiming('input_lock_wait')
        self._operations = threading.RLock()
        self._idle_release_timer = None
        self.panel_connection_expired = False
        self.panel_controls_completed = False
        self._current = threading.local()
        self._console_busy_until = 0.0
        self._console_busy_code = None
        self.ready_identity: tuple | None = None
        self._target: Target | None = None
        self._guest_lost_since = None
        self._guest_loss_reason = None
        self._guest_recovery_thread = None
        self._monitor_stop = threading.Event()
        self._monitor_thread = None
        self._last_video_at = 0.0
        self._down_since = None
        self._retry_at = 0.0
        self.video_generation = 0
        self._input_connection = None
        self._retired_sessions: dict[str, None] = {}
        self._revoked_epochs: dict[str, int] = {}   # última geração de controle revogada por sessão
        self._outages: list[dict] = []
        self._outage_sequence = uuid.uuid4().int & ((1 << 62) - 1)
        self._outages_session = None
        self._recovery_at = None
        self._screen_monitor = None
        from .screen_guard import SpectatorScreenGate
        self.spectator_screen_gate = SpectatorScreenGate()
        self.spectator_overlay_gate = SpectatorScreenGate()
        self._spectator_watch_until = 0.0
        self._screen_interrupted = False
        self._profile_confirmed = False
        self._profile_proof_at = 0.0
        self._profile_target = None
        self._profile_verdict = 'inconclusivo'
        self._profile_check = None

    def media_allowed(self, session_id, generation):
        """Cada track fica preso à sessão e geração que negociou, inclusive repasse."""
        with self._lock:
            lease_valid = getattr(self, 'operational_lease_valid', None)
            return ((lease_valid is None or lease_valid()) and session_id == self.session_id and self.link.running and
                    (not self.cfg.screen_guard_enabled or (
                        self._profile_confirmed and not self._screen_interrupted and
                        generation == self.video_generation)))

    def _profile_result(self, result, t=None):
        from datetime import datetime, timezone
        return {'status': result, 'generation': self.video_generation,
                'at': datetime.now(timezone.utc).isoformat(),
                'profile_version': t.profile_version if t else 0}

    def _verify_menu_profile(self, t):
        if t.platform == 'PS5':
            # O recorte abaixo é exclusivo do menu PS4, nunca prova um perfil PS5.
            self._profile_verdict = 'inconclusivo'
            return False
        from .screen_guard import profile_verdict
        from .vision import read_text, ps4_home_screen
        from .telemetry import profile_observed
        names = []
        try:
            image = self.link.frame().image if self._fresh_screen() else None
            if image is not None:
                w, h = image.size
                # Região conservadora da barra PS4. Mais de uma linha é ambígua.
                names = read_text(image.crop((int(w * .25), 0, int(w * .8), int(h * .16))))
                lines = self._screen_text(image)
                if not ps4_home_screen(self._focused_name(image), lines):
                    names = []
        except Exception:
            names = []
        verdict = profile_verdict(names, t.expected_profile_name, unique=t.profile_name_unique)
        self._profile_verdict = verdict
        profile_observed(verdict, names)
        if verdict != 'confirmado':
            return False
        self._profile_proof_at = time.monotonic()
        return True

    def _fresh_screen(self):
        stamp = getattr(self.link, 'last_video_at', 0.0)
        return bool(self.link.running and stamp and 0 <= time.monotonic() - stamp <= 3)

    def _interruption_profile_event(self, token, target, lines):
        from .screen_guard import profile_verdict
        from .vision import read_text, ps4_home_screen
        from .telemetry import profile_observed
        names = []
        try:
            image = self.link.frame().image if self._fresh_screen() else None
            if image is not None:
                w, h = image.size
                if ps4_home_screen(self._focused_name(image), lines):
                    region = (int(w * .25), 0, int(w * .8), int(h * .16))
                else:
                    # A bancada mostrou o nome no canto inferior direito dos avisos.
                    region = (int(w * .7), int(h * .85), w, h)
                names = read_text(image.crop(region))
        except Exception:
            names = []
        t = target
        verdict = profile_verdict(names, t.expected_profile_name if t else '',
                                  unique=t.profile_name_unique if t else False)
        profile_observed(verdict, names)
        # Um nome igual num aviso não restaura prova nem mídia.
        if verdict == 'divergente':
            with self._lock:
                if self._screen_interrupted and token == (self.session_id, self.video_generation):
                    self._profile_check = self._profile_result(verdict, t)

    def _poll_console_error(self):
        if not self.cfg.console_error_guard_enabled:
            return
        from .console_error_guard import inspect_console
        with self._lock:
            sid = self.session_id
            title = self._console_error_title
        if not sid:
            return
        try:
            last = getattr(self.link, 'last_video_at', None)
            if (not getattr(self.link, 'running', True)
                    or (last is not None and time.monotonic() - last > 5)):
                result = {'result': 'erro_confirmado'}
            else:
                result = inspect_console(self.link.frame(), title)
        except Exception:
            # Exceção de captura não prova ausência de vídeo.
            result = {'result': 'inconclusivo'}
        with self._lock:
            if self.session_id != sid:
                return
            now = time.monotonic()
            if self._console_error_session != sid:
                self._console_error_since = None
                self._console_error_outages = []
            if result['result'] == 'erro_confirmado':
                if self._console_error_since is None:
                    self._console_error_since = now
                    self._console_error_sequence += 1
                    self._console_error_outages.append({'sequence': self._console_error_sequence, 'start': now, 'end': None})
                    self._console_error_outages = self._console_error_outages[-100:]
            elif result['result'] == 'ok':
                if self._console_error_since is not None and self._console_error_outages:
                    self._console_error_outages[-1]['end'] = now
                self._console_error_since = None
            self._console_error = result
            self._console_error_session = sid
            self._console_error_at = now

    EXIT_CHECK_INTERVAL = 3.0

    def _poll_exit_watch(self, sid):
        """MEL-0121: home do console em leituras seguidas = jogador saiu do jogo; reabre pelo código (PS5 cloud)."""
        if getattr(self.cfg, 'ps5_recovery_ai_enabled', False) is True:
            return  # a reabertura só pode seguir a decisão de IA desta sessão
        if not getattr(self.cfg, 'exit_reopen_enabled', False):
            return
        now = time.monotonic()
        with self._lock:
            t, title_id = self._exit_target, self._exit_title_id
            if (self.session_id != sid or t is None or not title_id or self._exit_reopening
                    or not self._cloud_enabled(t) or now - self._exit_check_at < self.EXIT_CHECK_INTERVAL):
                return
            self._exit_check_at = now
            if self._exit_watch is None:
                from .exit_watch import ExitWatch
                self._exit_watch = ExitWatch()
            watch, title = self._exit_watch, self._console_error_title
        try:
            from . import vision
            from .screen_guard import classify_screen
            frame = self.link.frame()
            if not frame.ok or frame.image is None:
                return
            kind = classify_screen(vision.read_text(frame.image), title)
        except Exception:
            return
        action = watch.observe(kind, now)
        if action == 'give_up':
            log.warning('event=exit_reopen.give_up session=%s attempts=%s', sid, watch.attempts)
            with self._lock:
                self._exit_failed = True
        elif action == 'reopen':
            with self._lock:
                self._exit_reopening = True
            threading.Thread(target=self._exit_reopen, args=(sid, t, title_id, watch.attempts),
                             daemon=True, name='console-exit-reopen').start()

    def _exit_reopen(self, sid, t, title_id, attempt):
        from .cloud_launch import CloudLaunchError
        from .presence_app import AppPresence
        from .standard_flow import _app_read
        log.info('event=exit_reopen.start session=%s attempt=%s', sid, attempt)
        try:
            if not t.ps5_cloud_duid:
                log.warning('ps5_cloud_sem_vinculo console_id=%s acao=exit_reopen sessao=%s', t.console_id, sid)
            app = AppPresence(t.psn_account_id)

            def authorized():
                with self._lock:
                    return self.session_id == sid and self._cloud_enabled(t)

            result = self._cloud_launcher(t, app).open(
                title_id, reservation_id=f'reopen-{sid}-{attempt}', authorized=authorized,
                observe=lambda: _app_read(app))
            log.info('event=exit_reopen.done session=%s attempt=%s ok=%s', sid, attempt, result is not None)
        except CloudLaunchError as error:
            log.warning('event=exit_reopen.failed session=%s attempt=%s reason=%s', sid, attempt, error.reason)
        except Exception as error:
            log.warning('event=exit_reopen.failed session=%s attempt=%s erro=%s', sid, attempt, type(error).__name__)
        finally:
            with self._lock:
                self._exit_reopening = False

    def _console_error_status(self, now):
        if (self._console_error_session != self.session_id or self._console_error is None
                or now - self._console_error_at > 5):
            return {'result': 'inconclusivo', 'seconds': 0}
        return {**self._console_error,
                'outages': [{'sequence': o['sequence'], 'started_seconds_ago': max(0, now-o['start']),
                             'ended_seconds_ago': max(0, now-o['end']) if o['end'] is not None else None}
                            for o in self._console_error_outages],
                'seconds': max(0, now - self._console_error_since) if self._console_error_since is not None else 0}

    def _poll_screen(self):
        if not self.cfg.screen_guard_enabled:
            return
        # OCR fora do lock de entrada; a amostra só vale para a mesma sessão/geração.
        with self._lock:
            token = (self.session_id, self.video_generation, self._screen_monitor)
            if not token[0] or token[2] is None or self._screen_interrupted:
                return
        from .spectators import REVIEW_APPROVED
        try:
            watching = REVIEW_APPROVED and self._spectator_watch_until > time.monotonic()
            image = self.link.frame().image if watching else None
            lines = self._screen_text(image) if watching else self._screen_text()
            overlay='DESCONHECIDA'
            if watching:
                from .screen_guard import spectator_overlay_verdict, spectator_overlay_text
                from .vision import read_text
                overlay=('SOBREPOSICAO_PRIVADA' if spectator_overlay_text(lines)
                         else spectator_overlay_verdict(image,read_text))
        except Exception:
            if REVIEW_APPROVED:
                self.spectator_screen_gate.observe(token[0], token[1], 'DESCONHECIDA')
                self.spectator_overlay_gate.observe(token[0], token[1], 'DESCONHECIDA')
            raise
        interrupted = False
        with self._lock:
            if token != (self.session_id, self.video_generation, self._screen_monitor):
                return
            if REVIEW_APPROVED:
                from .screen_guard import classify_screen
                self.spectator_screen_gate.observe(token[0], token[1],
                    classify_screen(lines, token[2].expected_title))
                self.spectator_overlay_gate.observe(token[0],token[1],overlay)
            if token[2].observe(lines, time.monotonic()):
                self._screen_interrupted = True
                self._profile_confirmed = False
                self.ready_game = self.ready_identity = None
                self.video_generation += 1
                self._set_video_output_blocked(True)
                self._profile_check = self._profile_result('inconclusivo', self._profile_target)
                self._drop_pad()
                self._job_event('session.screen_interrupted', result='inconclusivo')
                interrupted = True
                interruption_token = (self.session_id, self.video_generation)
                target = self._profile_target
        if interrupted:
            self._interruption_profile_event(interruption_token, target, lines)

    def _set_video_output_blocked(self, blocked):
        # Chiaki has no persistent output buffer; its tracks remain fenced by
        # media_allowed. Native capture continues privately for OCR/recovery.
        setter = getattr(self.link, 'set_video_output_blocked', None)
        if setter is not None:
            setter(blocked)

    @property
    def link(self):
        return self.d.link

    # ------------------------------------------------------------ estado
    @property
    def streaming(self) -> bool:
        if not self.link.running:
            return False
        if getattr(getattr(self, '_target', None), 'player_count', 1) == 2:
            guest = getattr(self.link, '_guest', None)
            return guest is not None and guest.state == 'active' and getattr(self, '_guest_lost_since', None) is None
        return True

    def _guest_loss(self, reason, when, neutral_sent):
        """A perda do B retira a disponibilidade da sessão inteira."""
        with self._lock:
            if self._target is None or getattr(self._target, 'player_count', 1) != 2 or self._guest_lost_since is not None:
                return
            self._guest_lost_since = when
            self._guest_loss_reason = reason
            if (self.link.running and self._down_since is not None and self._down_since < when
                    and self._outages and self._outages[-1]['end'] is None):
                # O vídeo pode continuar chegando enquanto B cai; não contar
                # como falha de B uma imagem anterior ao instante da queda.
                self._down_since = when
                self._outages[-1]['start'] = when
            self._input_connection = None
            if self.pad is not None:
                try:
                    self.pad.reset_strict()
                except Exception:
                    pass  # O gate mantém o aparelho retido quando a limpeza é incerta.
            self._job_event('guest_seat.lost', result='local_neutral_sent' if neutral_sent else 'uncertain')
            if (((reason == 'input_failure' and neutral_sent is True) or reason == 'seat_dropped') and self.session_id
                    and (self._guest_recovery_thread is None or not self._guest_recovery_thread.is_alive())):
                session_id = self.session_id
                target = self._target
                self._guest_recovery_thread = threading.Thread(
                    target=self._recover_guest, args=(session_id, target, when),
                    name='guest-seat-recovery', daemon=True)
                self._guest_recovery_thread.start()

    def _recover_guest(self, session_id, target, lost_at):
        """Retoma uma única vez somente depois de saída anterior confirmada."""
        with self._operations:
            with self._lock:
                if (self.session_id != session_id or self.session_retired(session_id)
                        or self._target is not target or self._guest_lost_since != lost_at
                        or time.monotonic() - lost_at >= self.RECONNECT_LIMIT):
                    return
            try:
                self.link.recover_guest(target.primary_account_bytes, target.guest_account_bytes, self._guest_loss)
            except Exception:
                return  # gate e sessão permanecem retidos até resolução
            with self._lock:
                valid = (self.session_id == session_id and not self.session_retired(session_id)
                         and self._target is target and self._guest_lost_since == lost_at
                         and time.monotonic() - lost_at < self.RECONNECT_LIMIT
                         and getattr(getattr(self.link, '_guest', None), 'state', None) == 'active')
                if valid:
                    self._guest_lost_since = None
                    self._guest_loss_reason = None
                    self._job_event('guest_seat.recovered', result='active')
                    return
            try:
                self.link.stop()
            except Exception:
                pass  # retenção persistente impede reutilização

    def media_ready(self) -> bool:
        """Prova local atual; socket aberto e quadro antigo não bastam.

        No transporte nativo, preto/carregamento também é quadro decodificado.
        Chiaki/transportes antigos preservam a validação da captura existente.
        Não altera a detecção de queda de sessões em andamento.
        """
        try:
            if not self.streaming:
                return False
            stamp = getattr(self.link, 'last_video_at', None)
            if stamp is not None:
                return bool(stamp > 0 and 0 <= time.monotonic() - stamp <= 3
                            and (self.link.frame().ok if self._screen_interrupted
                                 else self.link.video_frame() is not None))
            return bool(self.link.frame().ok)
        except Exception:
            return False

    def ensure_pad(self):
        self._check_cancelled()
        if self.pad is None:
            self.pad = self.link.new_pad()
        return self.pad

    def _drop_pad(self):
        if self.pad is not None:
            if getattr(getattr(self, '_target', None), 'player_count', 1) == 2:
                try:
                    self.pad.reset_strict()
                except Exception:
                    return  # Preserva o estado incerto para nova limpeza ou retenção.
            try:
                self.pad.reset()
            except Exception:
                pass
            try:
                self.pad.close()
            except Exception:
                pass
            self.pad = None

    def stream_status(self) -> dict:
        with self._lock:
            now = time.monotonic()
            streaming = self.streaming and not (self.job and self.job.reconnect_session and self.job.state == 'running')
            if self.cfg.screen_guard_enabled:
                streaming = streaming and self._profile_confirmed and not self._screen_interrupted
            last = getattr(self.link, 'last_video_at', 0.0) or 0.0
            if streaming:
                self._last_video_at = last or now
                if self._down_since is not None and self._outages and self._outages[-1]['end'] is None:
                    self._outages[-1]['end'] = max(self._down_since, self._recovery_at or now)
                self._down_since = None
            elif self.session_id:
                if self._down_since is None:
                    self._down_since = (self._guest_lost_since if getattr(self, '_guest_lost_since', None) is not None
                                        else last or self._last_video_at or now)
                    self._outage_sequence += 1
                    self._recovery_at = None
                    self._outages.append({'sequence': self._outage_sequence, 'start': self._down_since, 'end': None})
                if not (self.job and self.job.reconnect_session and self.job.state == 'running'):
                    self._drop_pad()
            return {'session_active': bool(self.session_id), 'session_id': self.session_id, 'streaming': streaming,
                    'media_readiness_v1': self.media_ready(),
                    'remote_connected': bool(self.link.running),
                    'reopening_game': bool(self.job and self.job.reopening_game and self.job.state == 'running') or self._exit_reopening,
                    **({'ps5_screen_recovery': self._screen_recovery['state']} if self._screen_recovery else {}),
                    **self._title_report(),
                    **({'exit_reopen_failed': True} if self._exit_failed else {}),
                    'seconds_without_video': max(0.0, now - self._down_since) if self._down_since is not None else 0.0,
                    'last_video_age_seconds': max(0.0, now - (last or self._down_since or self._last_video_at or now)),
                    'outages': [{'sequence': o['sequence'], 'started_seconds_ago': max(0, now-o['start']),
                                 'ended_seconds_ago': max(0, now-o['end']) if o['end'] is not None else None} for o in self._outages],
                    **({'console_error': self._console_error_status(now)} if self.cfg.console_error_guard_enabled else {}),
                    'video_generation': self.video_generation,
                    **({'guest_seat_state': 'lost' if self._guest_lost_since is not None else
                        getattr(getattr(self.link, '_guest', None), 'state', 'unavailable'),
                        'guest_lost_seconds': max(0, now - self._guest_lost_since) if self._guest_lost_since is not None else 0}
                       if getattr(getattr(self, '_target', None), 'player_count', 1) == 2 else {}),
                    **({'screen_state': 'interrompida' if self._screen_interrupted else
                        ('confirmada' if self._profile_confirmed else 'inconclusiva'),
                        'profile_check': self._profile_check} if self.cfg.screen_guard_enabled else {})}

    def _title_report(self):
        """Avisos da conferência de título para a API; o de jogo errado vale mesmo sem jogador conectado."""
        guard = self._screen_recovery
        if not guard:
            return {}
        report = {}
        if guard.get('state') == 'wrong_game':
            report['ps5_wrong_game'] = guard['session']
        if guard.get('unverified') and guard.get('session') == self.session_id:
            report['ps5_title_unverified'] = True
        return report

    def _monitor_session(self, session_id, stop):
        while not stop.wait(self.MONITOR_INTERVAL):
            self._poll_console_error()
            self._poll_screen()
            self._poll_exit_watch(session_id)
            self._poll_ps5_disconnect(session_id)
            with self._lock:
                if self.session_id != session_id or stop.is_set():
                    return
                state = self.stream_status()
                if self.cfg.screen_guard_enabled:
                    continue  # reconectar/reabrir nunca reconfirma perfil; exige novo preparo
                if (getattr(getattr(self, '_target', None), 'player_count', 1) == 2
                        and getattr(self, '_guest_lost_since', None) is not None):
                    continue  # recuperação do B é serializada e nunca abre só o titular
                if state['streaming']:
                    continue
                if state['seconds_without_video'] >= self.RECONNECT_LIMIT:
                    if self.job and self.job.reconnect_session == session_id:
                        self.job.cancelled.set()
                    continue
                if time.monotonic() < self._retry_at or self._target is None:
                    continue
                if self.job and self.job.state == 'running':
                    continue
                self._retry_at = time.monotonic() + self.RECONNECT_INTERVAL
                self.start_job(self._target, 'connect', wait=0)

    def _poll_ps5_disconnect(self, session_id):
        with self._lock:
            observer = self._disconnect_observer
            if self.session_id != session_id or observer is None:
                return
            streaming = self.stream_status()['streaming']
        change = observer.observe(streaming, self.link.frame)
        if change:
            before = (observer.take_event_frame() if change == 'disconnected'
                      and getattr(self.cfg, 'ps5_recovery_ai_enabled', False) is True else None)
            with self._lock:
                if self.session_id != session_id or self._disconnect_observer is not observer:
                    return
                self._job_event('ps5_remote_play.' + change, result=change)
                if change == 'disconnected' and getattr(self.cfg, 'ps5_recovery_ai_enabled', False) is True:
                    previous = self._screen_recovery
                    if previous and previous.get('state') == 'wrong_game' and previous.get('session') == session_id:
                        self._drop_pad()
                        return  # A sessão vai ser encerrada: outra queda não reabre a liberação.
                    if previous:
                        previous['stop'].set()
                        previous['connected'].set()
                        if previous.get('timer'):
                            previous['timer'].cancel()
                    guard = {'session': session_id, 'sequence': self._outage_sequence, 'state': 'checking',
                             'deadline': time.monotonic() + SCREEN_RECOVERY_MAX_SECONDS,
                             'stop': threading.Event(), 'connected': threading.Event(),
                             'target': self._exit_target, 'title': self._exit_title_id}
                    guard['title_required'] = self._title_applies(guard['target'], guard['title'])
                    if previous and previous.get('session') == session_id and previous.get('wrong_title'):
                        guard['wrong_title'] = True
                    self._screen_recovery = guard
                    self._drop_pad()
                    try:
                        timer = threading.Timer(SCREEN_RECOVERY_MAX_SECONDS, self._screen_recovery_timeout, args=(guard,))
                        timer.daemon = True
                        guard['timer'] = timer
                        timer.start()
                        threading.Thread(target=self._run_screen_recovery, args=(guard, before),
                                         name='ps5-screen-recovery', daemon=True).start()
                    except RuntimeError:
                        self._release_screen_recovery(guard)
                        log.warning('event=ps5_screen_recovery.worker_unavailable')
                elif change == 'reconnected' and self._screen_recovery:
                    guard = self._screen_recovery
                    guard['video_back'] = True
                    guard['connected'].set()
                    if (guard.get('title_required') and not guard.get('title_ok')
                            and guard.get('state') in ('checking', 'reopening')):
                        # Vídeo que volta no fim do prazo ainda precisa de tempo para conferir o título.
                        self._extend_screen_recovery(guard, TITLE_CHECK_SECONDS)

    def _extend_screen_recovery(self, guard, seconds):
        """Chamador detém o lock. Só alonga o prazo, nunca encurta."""
        deadline = time.monotonic() + seconds
        if guard.get('deadline') is not None and deadline <= guard['deadline']:
            return
        guard['deadline'] = deadline
        if guard.get('timer'):
            guard['timer'].cancel()
        timer = threading.Timer(seconds, self._screen_recovery_timeout, args=(guard,))
        timer.daemon = True
        guard['timer'] = timer
        timer.start()

    def _release_screen_recovery(self, guard):
        """Chamador detém o lock; cancela qualquer ação tardia e libera entrada.

        Com outro jogo já provado pela presença, nada libera: fica em 'wrong_game' até a API encerrar.
        """
        if self._screen_recovery is not guard:
            return
        if (not guard.get('wrong_title') and guard.get('title_required') and not guard.get('title_ok')
                and guard.get('video_back') and not guard['stop'].is_set()):
            guard['unverified'] = True   # o prazo venceu sem conferir o título: o suporte é avisado
        guard['state'] = 'wrong_game' if guard.get('wrong_title') else 'released'
        guard['stop'].set()
        guard['connected'].set()
        if guard.get('timer'):
            guard['timer'].cancel()

    def _screen_recovery_timeout(self, guard):
        with self._lock:
            if self._screen_recovery is guard and guard['state'] in ('checking', 'reopening'):
                if guard.get('title_required') and not guard.get('title_ok') and guard['stop'].is_set():
                    # Jogador fora: a correção não terminou, mesmo com jogo errado já provado. A volta retoma.
                    return
                self._release_screen_recovery(guard)
                self._job_event('ps5_screen_recovery.timeout', result=guard['state'])

    def _run_screen_recovery(self, guard, before):
        try:
            from .ps5_recovery import classify_frame, verify_recovery
        except Exception:
            with self._lock:
                self._release_screen_recovery(guard)
            log.warning('event=ps5_screen_recovery.module_unavailable')
            return
        def alive():
            with self._lock:
                return (self._screen_recovery is guard and not guard['stop'].is_set()
                        and time.monotonic() < guard.get('deadline', float('inf'))
                        and self.session_id == guard['session'] and not self.session_retired(guard['session']))
        last = [0.0]
        def frame():
            deadline = time.monotonic() + 15
            while alive() and time.monotonic() < deadline:
                current = getattr(self.link, 'last_video_at', 0.0) or 0.0
                if self.streaming and current > last[0]:
                    result = self.link.frame()
                    if result.ok and result.image is not None:
                        last[0] = current
                        return result.image
                guard['stop'].wait(.25)
            return None
        def classify(image):
            return classify_frame(self.cfg, guard['session'], guard['sequence'], image, alive)
        def reconnect():
            return guard['connected'].wait(120) and alive()
        def reopen():
            if guard.get('wrong_title'):
                # O job da própria reconexão, ou a tentativa abortada pela saída do jogador, ainda rodando
                # recusaria a reabertura.
                while ((getattr(self, '_exit_reopening', False)
                        or (getattr(self, 'job', None) and self.job.state == 'running'))
                       and remaining() > 1 and settle(1)):
                    pass
                with self._lock:
                    pause = (60 - (time.monotonic() - self._reopen_last_at)
                             if 0 < self._reopen_attempts < 2 else 0)
                # Intervalo mínimo entre reaberturas: espera em vez de desistir e encerrar a sessão.
                if 0 < pause < remaining() and not settle(pause):
                    return False
            with self._lock:
                if not alive():
                    return False
                guard['state'] = 'reopening'
            return self._reopen_ps5_on_request(guard['session'], guard['target'], guard['title'],
                                               uuid.uuid4().hex, guard=guard)
        def settle(seconds):
            return not guard['stop'].wait(seconds) and alive()
        def remaining():
            return guard.get('deadline', float('inf')) - time.monotonic()
        result = verify_recovery(before, frame, classify, reopen, reconnect, alive, settle=settle, remaining=remaining,
                                 check_title=self._title_check(guard, alive))
        with self._lock:
            if alive():
                if result in ('confirmed', 'wrong_game'):
                    guard['state'] = result
                    if guard.get('timer'):
                        guard['timer'].cancel()
                else:
                    self._release_screen_recovery(guard)
                self._job_event('ps5_screen_recovery.finished', result=result)

    def _resume_title_check(self, previous):
        """Chamador detém o lock. O jogador saiu no meio da conferência: recomeça pelo título."""
        if previous.get('timer'):
            previous['timer'].cancel()
        guard = {key: value for key, value in previous.items() if key != 'timer'}
        guard.update(state='checking', stop=threading.Event(), connected=threading.Event(),
                     deadline=time.monotonic() + SCREEN_RECOVERY_MAX_SECONDS)
        guard['connected'].set()
        self._screen_recovery = guard
        timer = threading.Timer(SCREEN_RECOVERY_MAX_SECONDS, self._screen_recovery_timeout, args=(guard,))
        timer.daemon = True
        guard['timer'] = timer
        timer.start()
        threading.Thread(target=self._run_screen_recovery, args=(guard, None),
                         name='ps5-screen-recovery', daemon=True).start()

    def _title_applies(self, target, title_id):
        """Há código na reserva e a presença PSN está configurada para compará-lo."""
        from .presence import normalize_title
        return bool(title_id and normalize_title(title_id) and getattr(target, 'psn_account_id', '')
                    and getattr(self.cfg, 'ps5_app_presence_enabled', False) is True
                    and self._cloud_enabled(target))

    def _title_check(self, guard, alive):
        """Comparação presença PSN x código da reserva; None quando não há o que comparar."""
        target, title_id = guard.get('target'), guard.get('title')
        if not self._title_applies(target, title_id):
            return None
        from .presence import normalize_title
        from .presence_app import AppPresence
        from .standard_flow import _app_read
        code = normalize_title(title_id)

        def check():
            different = unknown = 0
            try:
                app = AppPresence(target.psn_account_id)
            except Exception as error:
                log.warning('event=ps5_screen_recovery.presence_unavailable reason=%s', type(error).__name__)
                app = None
            # 2 leituras provam outro jogo; 3 sem resposta (offline, 403/429, token) deixam como desconhecido.
            while alive() and different < 2 and unknown < 3:
                current = _app_read(app)
                if current is None or current.online is not True:
                    unknown += 1
                    if unknown < 3:
                        guard['stop'].wait(TITLE_RETRY_SECONDS)
                elif current.title_id == code:
                    break
                else:
                    different += 1
            with self._lock:
                if not alive():
                    return 'unknown'
                if different >= 2:
                    self._hold_wrong_title(guard)
                    return 'different'
                if unknown >= 3:
                    guard.update(title_ok=True, wrong_title=False, unverified=True)
                    self._job_event('ps5_screen_recovery.title_unverified', result='unknown')
                    return 'unknown'
                guard['title_ok'], guard['wrong_title'] = True, False
                return 'same'
        return check

    def _hold_wrong_title(self, guard):
        """Chamador detém o lock. Outro jogo provado: dá um prazo inteiro para corrigir."""
        guard['title_ok'] = False
        if guard.get('wrong_title'):
            return
        guard['wrong_title'] = True
        self._extend_screen_recovery(guard, SCREEN_RECOVERY_MAX_SECONDS)
        self._job_event('ps5_screen_recovery.wrong_title', result='different')

    def _reopen_ps5_on_request(self, session_id, target, title_id, request_id, *, guard=None):
        """Ponto interno para uma decisão futura; nenhuma chamada automática nesta etapa."""
        from .presence_app import AppPresence
        from .presence import Presence, normalize_title
        from .standard_flow import _app_read
        with self._lock:
            if (getattr(self.cfg, 'ps5_reconnect_reopen_enabled', False) is not True
                    or target is None or not self._cloud_enabled(target) or not session_id or not title_id
                    or not isinstance(request_id, str) or not request_id.isalnum() or len(request_id) > 64
                    or (guard is not None and (self._screen_recovery is not guard or guard['stop'].is_set()
                        or time.monotonic() >= guard.get('deadline', float('inf'))))
                    or self._exit_reopening or self._exit_failed or self._exit_target != target or self._exit_title_id != title_id
                    or self.session_id != session_id or self.session_retired(session_id)
                    or not self.streaming or (self.job and self.job.state == 'running')
                    or request_id in self._reopen_requests or self._reopen_attempts >= 2
                    or (self._reopen_attempts and time.monotonic() - self._reopen_last_at < 60)):
                return False
            self._exit_reopening = True
            self._reopen_requests.add(request_id)
            self._reopen_attempts += 1
            self._reopen_last_at = time.monotonic()
        try:
            app = AppPresence(target.psn_account_id)
            def authorized():
                with self._lock:
                    return (self.session_id == session_id and not self.session_retired(session_id)
                            and (guard is None or (self._screen_recovery is guard and not guard['stop'].is_set()
                                and time.monotonic() < guard.get('deadline', float('inf'))))
                            and self._exit_target == target and self._exit_title_id == title_id
                            and not self._exit_failed and self.streaming
                            and not (self.job and self.job.state == 'running')
                            and self._cloud_enabled(target)
                            and getattr(self.cfg, 'ps5_reconnect_reopen_enabled', False) is True)
            result = self._cloud_launcher(target, app).open(
                title_id, reservation_id=f'reconnect-{request_id}', authorized=authorized,
                observe=lambda: _app_read(app))
            confirmed = (isinstance(result, Presence) and result.online is True
                         and result.title_id == normalize_title(title_id) and authorized())
            self._job_event('ps5_reconnect_reopen.finished', result='confirmed' if confirmed else 'inconclusive')
            return confirmed
        except Exception as error:
            log.warning('event=ps5_reconnect_reopen.failed reason=%s', type(error).__name__)
            self._job_event('ps5_reconnect_reopen.finished', result='failed')
            return False
        finally:
            with self._lock:
                self._exit_reopening = False

    # ------------------------------------------------------------ jobs
    def _job_event(self, action, j=None, result=''):
        j = j or getattr(self._current, 'job', None) or self.job
        event(action, console_id=j.console_id if j else '', slug=j.game_slug if j else '',
              reservation_id=j.reservation_id if j else '', session_id=self.session_id, result=result)

    @staticmethod
    def _connection_identity(t: Target) -> tuple:
        native = (t.psn_device_uid, t.ps5_psn_authorized, t.psn_expected_account,
                  t.ps5_association_revision) if t.platform == 'PS5' and t.route == 'internet_psn' else ()
        return (t.console_id, t.route, t.host, t.platform, t.identifier,
                t.profile, t.psn_user, t.psn_account_id, t.regist_key, t.passcode, t.local_host,
                t.resolution, t.fps, t.codec, t.bitrate_kbps,
                t.protected_identity, t.expected_account_id, t.approved_mac, t.approved_duid,
                t.expected_profile_name, t.profile_version, t.profile_name_unique, *native,
                getattr(t, 'player_count', 1), getattr(t, 'primary_account_bytes', b''),
                getattr(t, 'guest_account_bytes', b''))

    @classmethod
    def _identity(cls, t: Target, kind: str, game: dict) -> tuple:
        # Só memória: nunca registrar os campos de conexão/perfil.
        import json
        return (kind, game.get('slug'), *cls._connection_identity(t),
                json.dumps({k: v for k, v in game.items() if k not in ('reservation_id', 'preparation_remaining_seconds') and
                            not (game.get('recovery_session_id') and k == 'profile_generation_floor')}, sort_keys=True))

    def _check_cancelled(self):
        j = getattr(self._current, 'job', None)
        if j is not None and (j.cancelled.is_set() or
                              (j.reconnect_session and (j.reconnect_session != self.session_id or
                                                        self.session_retired(j.reconnect_session))) or
                              (j.activation_session and self.session_retired(j.activation_session))):
            raise Cancelled()

    def _sleep(self, seconds):
        self._check_cancelled()
        j = getattr(self._current, 'job', None)
        if j is not None and self.d.sleep is time.sleep:
            if j.cancelled.wait(seconds):
                raise Cancelled()
        else:
            self.d.sleep(seconds)
        self._check_cancelled()

    def _stop_link(self):
        self._profile_confirmed = False
        self._paired_identity = None
        self._drop_pad()
        self._job_event('connection.stop_requested')
        context = stage_context.get() or dict(session_id=self.session_id, generation=self.video_generation)
        start = time.monotonic()
        result = 'exception'
        event('remoteplay.stop.started', **context)
        try:
            self.link.stop()
            link_running = self.link.running
            result = 'still_running' if link_running else 'ok'
        except Exception:
            self._job_event('connection.stop_finished', result='failed')
            raise
        finally:
            event('remoteplay.stop.finished', **context, result=result,
                  duration_ms=int((time.monotonic() - start) * 1000))
        if link_running:
            raise Fail('Encerramento da conexão anterior não confirmado.')
        self._cancel_idle_release()
        self.ready_game = self.ready_identity = None
        self._job_event('connection.stop_finished', result='stopped')

    def start_job(self, t: Target, kind: str, game: dict | None = None, wait: float = 3.0, *, activation_session: str | None = None) -> Job:
        import copy
        game = copy.deepcopy(game or {})
        t = copy.deepcopy(t)
        slug, identity = game.get('slug'), self._identity(t, kind, game)
        with self._lock:
            j = self.job
            if ((game.get('recognition_token') or (j and j.data.get('recognition_token')))
                    and j and j.state == 'running'
                    and not j.cancelled.is_set()):
                return Job(kind, slug, 'failed', 'ocupado', 'Há outro trabalho em andamento neste console.')
            if (self._cloud_enabled(t) and not self.cfg.screen_guard_enabled
                    and kind == 'prepare' and self.session_id):
                return Job(kind, slug, 'failed', 'ocupado', 'Abertura cloud proibida durante sessão de jogador.')
            connection_identity = self._connection_identity(t)
            recovery_session = game.get('recovery_session_id')
            if 'profile_generation_floor' in game and recovery_session is None:
                return Job(kind, slug, 'failed', 'ocupado', 'Geração de recuperação exige a sessão de destino.')
            if recovery_session is not None:
                floor = game.get('profile_generation_floor')
                if (not self.cfg.screen_guard_enabled or kind != 'prepare'
                        or not isinstance(recovery_session, str) or not recovery_session
                        or self.session_retired(recovery_session)
                        or (self.session_id and self.session_id != recovery_session)
                        or type(floor) is not int or not 0 <= floor < 2**63-1):
                    return Job(kind, slug, 'failed', 'ocupado', 'Recuperação sem contrato válido para esta sessão.')
                if j and j.identity == identity and not j.cancelled.is_set() and (
                        j.state == 'running' or (j.state == 'ok' and self.streaming and self._profile_confirmed
                        and not self._screen_interrupted and time.monotonic()-self._profile_proof_at <= 30)):
                    return j
                if j and j.state == 'running':
                    return Job(kind, slug, 'running', 'ocupado', 'Aguarde o preparo seguro em andamento.')
                # Preparo conservador: não fecha aplicações. Após reinício a prova
                # nasce acima do contador persistido na API e exige stream/start.
                return self._launch(t, kind, game, identity, connection_identity, j, False)
            if self.cfg.screen_guard_enabled and self._screen_interrupted and kind == 'connect':
                return Job(kind, slug, 'failed', 'interrompida',
                           'Inconclusivo: refaça o preparo seguro; reconexão não confirma o perfil.',
                           data={'profile_check': self._profile_check})
            # Reconexão: pedido de conexão sem jogo, na mesma conexão e perfil do trabalho atual.
            same_link = (kind == 'connect' and not game and j is not None and not j.cancelled.is_set()
                         and j.connection_identity == connection_identity)
            if self.session_id:
                if (self.cfg.screen_guard_enabled and self._screen_interrupted and kind == 'prepare'
                        and not (j and j.state == 'running')):
                    # Nova prova explícita; não fecha aplicações nem troca a conexão do outro perfil.
                    return self._launch(t, kind, game, identity, connection_identity, j, False)
                if self._down_since is not None and time.monotonic() - self._down_since >= self.RECONNECT_LIMIT:
                    return Job(kind, slug, 'failed', 'prazo', 'Prazo local de reconexão encerrado.')
                if same_link:
                    if j.state == 'running' or (j.state == 'ok' and self.streaming):
                        return j
                    if self.streaming:
                        return Job(kind, slug, 'ok', 'pronto', 'Console conectado.')
                    new = self._launch(t, kind, game, identity, connection_identity, j, True, inherit=j,
                                       activation_session=activation_session)
                elif j and j.identity == identity and j.state == 'ok' and not j.cancelled.is_set() and not game.get('force'):
                    return j
                else:
                    return Job(kind, slug, 'failed', 'ocupado', 'Há uma sessão de jogador ativa neste console.')
            elif same_link and j.is_protected() and j.state == 'ok' and not self.streaming:
                # Preparo pago pronto que perdeu a conexão: reconecta sem perder a proteção da reserva.
                new = self._launch(t, kind, game, identity, connection_identity, j, True, inherit=j,
                                   activation_session=activation_session)
            else:
                new = None
            if new is None and j and (j.kind == 'prepare' or j.protected):
                # Diagnóstico de conexão não substitui o trabalho que fornece essa conexão.
                if (kind == 'prepare' and j.state == 'running' and j.is_protected() and j.reservation_id and game.get('reservation_id')
                        and j.reservation_id != str(game['reservation_id'])):
                    return Job(kind, slug, 'running', 'ocupado', 'Aguarde o preparo seguro em andamento.')
                if (kind == 'connect' and (not game or j.reservation_id) and not j.cancelled.is_set()
                        and j.connection_identity == connection_identity
                        and (j.state == 'running' or (j.state == 'ok' and self.streaming))):
                    if not j.reuse_logged:
                        self._job_event('job.reused', j, j.state)
                        j.reuse_logged = True
                    return j
                if j.is_protected() and (kind == 'connect' or game.get('force')):
                    return Job(kind, slug, 'running', 'ocupado', 'Console ocupado pela preparação de uma reserva paga.')
            if new is None:
                reusable = j is not None and j.identity == identity and not j.cancelled.is_set()
                if reusable and game.get('reservation_id'):
                    if j.reservation_id != str(game['reservation_id']):
                        j.preparation_stage = None
                        j.preparation_stage_token = None
                    j.reservation_id = str(game['reservation_id'])
                    j.protected = kind == 'prepare'
                    if j.preparation_game:
                        j.preparation_game['reservation_id'] = j.reservation_id
                if reusable and not j.reuse_logged:
                    self._job_event('job.reused', j, j.state)
                    j.reuse_logged = True
                if reusable and j.state == 'running':
                    return j
                ready_valid = kind != 'prepare' or (self.ready_game == slug and self.ready_identity == identity)
                if reusable and j.state == 'ok' and self.media_ready() and ready_valid and not game.get('force'):
                    return j
                reset_connection = bool(j and (
                    j.connection_identity != connection_identity or j.game_slug != slug
                    or j.cancelled.is_set() or j.state == 'running'))
                previous_error = j.message if reusable and j.state == 'failed' else ''
                new = self._launch(t, kind, game, identity, connection_identity, j, reset_connection,
                                   previous_error=previous_error, activation_session=activation_session)
        new.thread.join(wait)
        return new

    def _launch(self, t: Target, kind: str, game: dict, identity: tuple, connection_identity: tuple,
                previous: Job | None, reset_connection: bool, *, previous_error: str = '',
                inherit: Job | None = None, activation_session: str | None = None) -> Job:
        """Substitui o trabalho atual. Chamar com self._lock. `inherit`: reconexão mantém reserva e proteção."""
        if previous is not None:
            self._job_event('job.cancel_requested', previous)
            previous.cancelled.set()
        reservation_id = inherit.reservation_id if inherit else str(game.get('reservation_id') or '')
        protected = inherit.protected if inherit else kind == 'prepare' and bool(game.get('reservation_id'))
        import copy
        preparation_game = copy.deepcopy(inherit.preparation_game if inherit else
                                         game if kind == 'prepare' else {})
        if inherit:
            # Recuperação de preparo já pronto não herda o prazo do preparo inicial.
            preparation_game.pop('preparation_remaining_seconds', None)
        if preparation_game and reservation_id:
            preparation_game['reservation_id'] = reservation_id
        if inherit and protected and not self.session_id and preparation_game:
            # Uma conexão nova pode voltar ao menu. Sem jogador, confirmar o jogo de novo
            # antes de anunciar pronto; durante a sessão, preservar o que o jogador está fazendo.
            kind, game = 'prepare', copy.deepcopy(preparation_game)
            identity = self._identity(t, kind, game)
        self._target = copy.deepcopy(t)
        self.panel_connection_expired = False
        self.panel_controls_completed = False
        self.job = new = Job(kind, game.get('slug'), started=time.monotonic(), previous_error=previous_error, identity=identity,
                             connection_identity=connection_identity, reservation_id=reservation_id,
                             panel_test=bool(game.get('force')), console_id=t.console_id, protected=protected,
                             preparation_game=preparation_game,
                             activation_session=activation_session or game.get('recovery_session_id'),
                             reconnect_session=self.session_id if kind == 'connect' else None)
        if game.get('recognition_token'):
            new.data = {'recognition_token': game['recognition_token'], 'game_id': str(game.get('id') or '')}
        self._job_event(kind + '.requested', new)
        # Publica a thread antes de liberar o lock: duas chamadas concorrentes nunca iniciam fora de ordem.
        new.thread = threading.Thread(target=self._run, args=(t, new, game, previous, reset_connection), daemon=True,
                                      name=f'job-{kind}-{t.console_id[:8]}')
        new.thread.start()
        return new

    def _run(self, t: Target, j: Job, game: dict | None, previous: Job | None = None,
             reset_connection: bool = True) -> None:
        # Cada geração espera a anterior, inclusive quando três pedidos chegam quase juntos.
        if previous is not None and previous.thread is not None:
            previous.thread.join()
        with self._operations:
            self._current.job = j
            try:
                self._check_cancelled()
                if self._cloud_enabled(t) and j.kind == 'prepare':
                    self._cloud_preflight(t, j, game or {})
                elif self._cloud_enabled(t) and j.kind == 'connect' and not self.session_id:
                    # A conexão por GUI também pode executar passos de navegação.
                    self._cloud_launcher(t).check_pending()
                if self.cfg.screen_guard_enabled:
                    with self._lock:
                        self._profile_confirmed = False
                        self._profile_verdict = 'inconclusivo'
                        self.video_generation = max(self.video_generation, game.get('profile_generation_floor', 0)) + 1
                        self._set_video_output_blocked(True)
                        self.ready_game = self.ready_identity = None
                        self._drop_pad()
                        self._profile_check = self._profile_result('inconclusivo', t)
                    if j.kind != 'prepare':
                        raise Fail('Inconclusivo: é necessário um novo preparo com prova de perfil.')
                if previous is not None and reset_connection:
                    j.step = 'encerrando a conexão anterior'
                    self._stop_link()
                self._check_cancelled()
                j.message = self._bringup(t, j)
                self._check_cancelled()
                if j.kind == 'prepare':
                    with self._lock:
                        self.ready_game = self.ready_identity = None
                    j.message += ' ' + self._open_game(t, j, game or {})
                elif j.reconnect_session:
                    j.message += ' ' + self._resume_game(t, j)
                self._check_cancelled()
                with self._lock:
                    self._check_cancelled()
                    media_ready = self.media_ready()
                    if not j.reconnect_session and not media_ready:
                        raise Fail(MEDIA_INCONCLUSIVE)
                    j.data['media_readiness_v1'] = media_ready
                    if getattr(t, 'player_count', 1) == 2:
                        guest = getattr(self.link, '_guest', None)
                        if guest is None or guest.state != 'active' or self._guest_lost_since is not None:
                            raise Fail('Segundo assento não confirmado; preparo indisponível.')
                        j.data['guest_seat_state'] = 'active'
                    if (game or {}).get('force'):
                        self._end_panel_test()
                    if j.kind == 'prepare':
                        self._console_error_title = str((game or {}).get('title_name') or (game or {}).get('title') or '')
                        self._exit_target, self._exit_title_id = t, str((game or {}).get('title_id') or '')
                    if self.cfg.screen_guard_enabled:
                        from .screen_guard import ScreenMonitor
                        self._set_video_output_blocked(False)
                        self._profile_confirmed = True
                        self._profile_proof_at = time.monotonic()
                        self._screen_interrupted = False
                        self._profile_target = t
                        self._screen_monitor = ScreenMonitor(str((game or {}).get('title_name') or (game or {}).get('title') or ''))
                        j.data['profile_check'] = self._profile_result('confirmado', t)
                        self._profile_check = j.data['profile_check']
                    if self.session_id:
                        # Reconexão com jogador ativo: o controle antigo morreu com a conexão.
                        self._drop_pad()
                        self.ensure_pad().reset()
                    self.ready_identity = j.identity if self.ready_game is not None else None
                    if j.reconnect_session and j.reconnect_session == self.session_id:
                        self.video_generation += 1
                    self._recovery_at = time.monotonic()
                    j.state, j.step = 'ok', 'pronto'
                    self._job_event('job.finished', j, 'ready')
            except Cancelled:
                with self._lock:
                    j.preparation_stage = j.preparation_stage_token = None
                if j.reconnect_session or j.activation_session:
                    try:
                        self._stop_link()
                    except Exception:
                        log.warning('Falha ao encerrar conexão revogada.')
                self._job_event('job.finished', j, 'cancelled')
                j.state, j.step, j.message = 'failed', 'cancelado', 'Preparação substituída ou descartada.'
            except Exception as e:
                with self._lock:
                    j.preparation_stage = j.preparation_stage_token = None
                if self.cfg.screen_guard_enabled:
                    with self._lock:
                        self._profile_confirmed = False
                        self._drop_pad()
                        j.data['profile_check'] = self._profile_result(
                            'divergente' if self._profile_verdict == 'divergente' else 'inconclusivo', t)
                        self._profile_check = j.data['profile_check']
                j.message = f'{j.step}: {e}'
                if isinstance(e, ConsoleBusy):
                    j.message = str(e)                      # frase pronta, sem etapa nem diagnóstico de imagem
                elif j.kind == 'prepare' and not self.session_id and not self.media_ready() and str(e) != MEDIA_INCONCLUSIVE:
                    j.message = f'{MEDIA_INCONCLUSIVE} {j.message}'
                if j.data.get('cloud_launch'):
                    log.warning('preparação falhou cloud motivo=%s blocked_until=%s',
                                j.data['cloud_launch'], j.data.get('cloud_blocked_until'))
                else:
                    log.warning('preparação falhou console=%s erro=%s motivo=%s', t.console_id, type(e).__name__,
                                getattr(e, 'diagnostic_message', 'detalhes omitidos'))
                self._release_after_failure()
                if (game or {}).get('force'):
                    self._end_panel_test()
                j.state = 'failed'
                self._job_event('job.finished', j, 'failed')
            finally:
                self._current.job = None
                if not j.reconnect_session and not j.activation_session and not j.is_protected():
                    self._schedule_idle_release(j)
                if j.reconnect_session:
                    with self._lock:
                        self._retry_at = time.monotonic() + self.RECONNECT_INTERVAL

    def _cancel_idle_release(self):
        with self._lock:
            timer, self._idle_release_timer = self._idle_release_timer, None
            if timer is not None:
                timer.cancel()

    def _schedule_idle_release(self, job):
        # Uma única tentativa pendente; callback já despachado também precisa validar posse.
        with self._lock:
            self._cancel_idle_release()
            def release():
                with self._operations, self._lock:
                    if self._idle_release_timer is not timer:
                        return
                    self._idle_release_timer = None
                    released = self.release_unowned_connection(job)
                    if released:
                        self.panel_connection_expired = True
                    return released
            timer = threading.Timer(self.PANEL_CONNECTION_SECONDS, release, args=())
            timer.daemon = True
            self._idle_release_timer = timer
            timer.start()

    def release_unowned_connection(self, job) -> bool | int:
        """False = não liberou; senão, em qual tentativa o encerramento concluiu (>1 = a anterior travou)."""
        with self._operations, self._lock:
            if self.session_id or self.job is not job or (job and (job.is_protected() or job.state == 'running')):
                return False
            stuck = None
            for attempt in range(1, self.RELEASE_ATTEMPTS + 1):
                try:
                    self._stop_link()
                    if stuck:
                        log.warning('Conexão liberada só na tentativa=%d/%d; a anterior travou etapa=%s',
                                    attempt, self.RELEASE_ATTEMPTS, stuck)
                    return attempt
                except Exception as e:
                    stuck = getattr(e, 'stuck_step', 'desconhecida')
                    log.warning('Falha ao liberar conexão ociosa tentativa=%d/%d erro=%s etapa=%s', attempt,
                                self.RELEASE_ATTEMPTS, type(e).__name__, stuck)
                    if attempt < self.RELEASE_ATTEMPTS:
                        self.d.sleep(self.RELEASE_RETRY_SECONDS)
            log.warning('Conexão ociosa ainda aberta; nova tentativa em %.0fs.', self.PANEL_CONNECTION_SECONDS)
            self._schedule_idle_release(job)
            return False

    def _end_panel_test(self) -> None:
        """Teste pelo painel (Reconhecer/Testar): encerra o Uso remoto. O PS4 aceita uma sessão por vez; deixá-la aberta
        bloqueia outra conta no mesmo console e o próprio dono. O resultado do job continua disponível."""
        if self.session_id:
            return
        try:
            self._drop_pad()
            self.link.stop()
        except Exception as e:
            log.warning('falha ao encerrar a conexão após o teste: %s', e)
        self.ready_game = None

    def _release_after_failure(self) -> None:
        """Conexão que falhou não pode ficar meio aberta: o console recusaria a próxima ("sessão em uso")."""
        if self.session_id or self.link.kind == 'chiaki' or self.streaming:
            return                      # jogador ligado, chiaki-ng (processo próprio) ou conexão boa (ex.: só o roteiro falhou)
        try:
            self._drop_pad()
            self.link.stop()
        except Exception as e:
            log.warning('falha ao liberar a conexão depois do erro: %s', e)

    def console_busy_remaining(self) -> int:
        """Segundos que faltam para este console aceitar nova tentativa (0 = liberado)."""
        return max(0, math.ceil(self._console_busy_until - time.monotonic()))

    def console_busy_message(self, platform: str) -> str:
        remaining = self.console_busy_remaining()
        if not remaining:
            return ''
        label = platform if platform in ('PS4', 'PS5') else 'console'
        message = f'O {label} ainda não liberou a sessão. Tente de novo em {remaining} s.'
        reason = connection_errors.explain(self._console_busy_code)
        return f"{message} {reason['causa']}" if reason else message

    def _mark_console_busy(self, code):
        code = connection_errors.busy_code(code)
        if code:
            self._console_busy_code = code
            self._console_busy_until = time.monotonic() + CONSOLE_BUSY_COOLDOWN_SECONDS

    def _await_console_release(self, t: Target, j: Job) -> None:
        remaining = self.console_busy_remaining()
        if not remaining:
            return
        # Reserva paga (preparo ou reconexão do jogador) não falha pelo intervalo: espera e tenta.
        paid = bool(j.reservation_id and not j.panel_test) or bool(j.reconnect_session or j.activation_session)
        if not paid:
            j.step = 'aguardando liberação do console'
            raise ConsoleBusy(self.console_busy_message(t.platform))
        j.step = 'conectando ao console: aguardando a liberação da sessão anterior'
        cap = (ACTIVE_SESSION_MAX_WAIT_SECONDS if j.reconnect_session or j.activation_session else
               PAID_PREPARE_MAX_WAIT_SECONDS.get(t.route, PAID_PREPARE_MAX_WAIT_SECONDS['lan']))
        left = min(remaining, cap)
        while left > 0:
            j.message = f'Conectando ao console: aguardando a liberação da sessão anterior ({math.ceil(left)} s).'
            pause = min(5.0, left)
            self._sleep(pause)
            left -= pause

    def _bringup(self, t: Target, j: Job) -> str:
        link, cfg = self.link, self.cfg
        if identity.enabled(t) and self.streaming and getattr(self, '_paired_identity', None) != self._connection_identity(t):
            self._stop_link()
        j.step = 'verificando a conexão do agente'
        if not link.available:
            raise Fail(link.unavailable_reason or 'Forma de conexão indisponível neste agente.')
        if link.kind == 'chiaki' and not t.nickname:
            raise Fail('Identificação do console não informada (cadastro do console no painel).')
        if self.streaming:
            j.step = 'conferindo a imagem'
            f = link.frame()
            if f.ok:
                self.ensure_pad()
                self.panel_connection_expired = False
                self.panel_controls_completed = False
                return f'Console já conectado. {f.message}'
            self._drop_pad()
            link.stop()                                            # conectado sem imagem: reinicia
        # Conexão nova: o console pode ter hibernado e acordado no menu. O jogo aberto por uma preparação anterior
        # não vale mais; o roteiro de abertura precisa rodar de novo.
        self.ready_game = None
        self.woke = False
        self._await_console_release(t, j)
        notes: list[str] = []
        if link.kind == 'chiaki':                                  # no modo direto o registro é conferido ao conectar
            reg = link.registered(t)
            if reg is False:
                raise Fail(f'"{t.nickname}" não está registrado no chiaki-ng deste PC. Registre o console no chiaki-ng '
                           '(mesmo apelido do cadastro) e tente de novo.')
            if reg is None:
                notes.append('(não foi possível listar os consoles do chiaki-ng)')

        if t.direct:
            if not t.host:
                raise Fail('Endereço do console não informado (IP na rede local ou IP público/DDNS).')
            notes.append(self._wake(t, j))
        else:
            notes.append('Rota PSN: o console deve estar ligado ou em repouso com o Remote Play ativado.')

        self._drop_pad()
        if link.kind == 'chiaki':
            j.step = 'criando o controle virtual'
            self.ensure_pad()                                      # o chiaki-ng precisa ver o controle ao abrir
        # Pela PSN a conexão (descoberta pela Sony + atravessar os roteadores) leva bem mais que na rede local, e a
        # primeira tentativa costuma falhar quando o console está em repouso (ele acorda durante ela): tenta de novo.
        psn = t.route == 'internet_psn'
        attempts = max(1, int(cfg.psn_connect_attempts)) if psn else 1
        gated = psn and getattr(link, '_multiplayer_gate', None) is not None
        if gated:
            attempts = 2
        if j.reconnect_session or j.activation_session:
            attempts = min(attempts, 3)
        connect_deadline = None
        if psn and t.platform == 'PS4' and hasattr(link, 'set_connect_deadline'):
            connect_deadline = time.monotonic() + PSN_CONNECT_BUDGET_SECONDS
            link.set_connect_deadline(connect_deadline)
        wait = float(cfg.stream_timeout_seconds) * (2 if psn else 1)
        why = ''
        join_timeouts = 0
        remaining = (j.preparation_game.get('preparation_remaining_seconds')
                    if j.kind == 'prepare' and j.reservation_id and not j.reconnect_session
                    and not j.activation_session else None)
        if not (isinstance(remaining, (int, float)) and not isinstance(remaining, bool)
                and 0 <= remaining <= 31536000 and math.isfinite(remaining)):
            remaining = None
        reservation_deadline = j.started + remaining if remaining is not None else None
        allow_timeout_retry = bool(not gated and psn and t.platform == 'PS5' and j.reservation_id and not j.panel_test
                                   and reservation_deadline is not None)
        for attempt in range(1, attempts + 1 + int(allow_timeout_retry)):
            if reservation_deadline is not None and time.monotonic() >= reservation_deadline:
                raise Fail('O prazo de preparação terminou antes de uma nova tentativa.')
            j.step = 'conectando ao console' + (f' (tentativa {attempt} de {max(attempt, attempts)})' if attempts > 1 else '')
            attempt_started = time.monotonic()
            if psn:
                log.info('event=psn.tentativa tentativa=%d resultado=inicio', attempt)
            try:
                self._job_event('connection.requested', j)
                if identity.enabled(t):
                    self._paired_identity = None
                started = self._start_link(t, j, psn, attempt, attempts)
                if getattr(t, 'player_count', 1) == 2:
                    self.ensure_pad()
                    with self._lock:
                        self._guest_lost_since = None
                        self._guest_loss_reason = None
                    self.link.prepare_guest(t.primary_account_bytes, t.guest_account_bytes, self._guest_loss)
                    if getattr(getattr(self.link, '_guest', None), 'state', None) != 'active':
                        raise LinkError('Segundo assento não está disponível.')
                join_timeouts = 0
                # Qualidade da conexão aberta, nunca a de um pedido recusado durante uma sessão.
                link.video_fps = t.fps if link.kind != 'chiaki' else 30
                # MEL-0135: o cadastro diz 30, mas o PS5 pode entregar 60 (chave ps5_psn_fps60_enabled);
                # a trilha precisa declarar a taxa real, senão o PTS e o encoder correm a 30 com 60 quadros/s.
                if link.kind != 'chiaki' and getattr(getattr(link, 'receiver', None), 'source_fps', 0) == 60:
                    link.video_fps = 60
                link.requested_fps = t.fps
                self._console_busy_until = 0.0
                self._console_busy_code = None
                self._job_event('connection.finished', j, 'connected')
                if psn:
                    log.info('event=psn.tentativa tentativa=%d resultado=conectada duracao_ms=%d',
                             attempt, round((time.monotonic() - attempt_started) * 1000))
            except LinkError as e:
                with self._lock:
                    j.preparation_stage = j.preparation_stage_token = None
                self._job_event('connection.finished', j, 'failed')
                if psn:
                    log.info('event=psn.tentativa tentativa=%d resultado=falha duracao_ms=%d',
                             attempt, round((time.monotonic() - attempt_started) * 1000))
                # Pela PSN o próprio link negocia até a 1ª imagem: a falha dele também precisa de nova tentativa
                # (console em repouso acorda durante a 1ª e quase sempre a perde).
                refused = getattr(e, 'console_code', None)
                if gated and not getattr(e, 'mel0049_retry', False):
                    raise
                self._mark_console_busy(refused)
                join_timeout = (psn and t.platform == 'PS5' and not refused
                                and getattr(e, 'stage', None) == 'console_join'
                                and getattr(e, 'reason', None) == 'timeout')
                join_timeouts = join_timeouts + 1 if join_timeout else 0
                in_session = bool(j.reconnect_session or j.activation_session)
                final_attempt = attempt >= attempts and not (allow_timeout_retry and attempt == attempts and join_timeouts >= 2)
                if (refused and not in_session) or not psn or final_attempt or (not refused and not getattr(e, 'retryable', True)):
                    raise
                why = str(e)
                from remoteplay.psn.negotiation import REASONS, STAGE_LABELS
                stage = getattr(e, 'stage', None)
                reason = getattr(e, 'reason', None)
                http_status = getattr(e, 'http_status', 0)
                members = getattr(e, 'members', 0)
                ignored_platform = getattr(e, 'ignored_platform', 0)
                ignored_duid = getattr(e, 'ignored_duid', 0)
                log.info(
                    'rota PSN: tentativa=%s falhou (%s) etapa=%s motivo=%s '
                    'http_status=%s members=%s ignored_platform=%s ignored_duid=%s; tentando de novo',
                    attempt,
                    why,
                    stage if stage in STAGE_LABELS else '-',
                    reason if reason in REASONS else '-',
                    http_status if type(http_status) is int and http_status >= 0 else 0,
                    members if type(members) is int and members >= 0 else 0,
                    ignored_platform if type(ignored_platform) is int and ignored_platform >= 0 else 0,
                    ignored_duid if type(ignored_duid) is int and ignored_duid >= 0 else 0,
                )
                link.stop()
                gap = link._multiplayer_gate.retry_seconds if gated else PSN_RETRY_GAP_SECONDS * attempt
                if (join_timeouts >= 2 and j.reservation_id and not j.panel_test
                        and reservation_deadline is not None):
                    # Reserva 60 s para uma tentativa de conexão e abertura do jogo.
                    gap = max(gap, min(CONSOLE_BUSY_COOLDOWN_SECONDS,
                                       max(0.0, reservation_deadline - time.monotonic() - 60.0)))
                    j.step = 'aguardando nova tentativa de conexão'
                    j.message = ('O console pode estar ocupado ou houve uma falha de conexão. '
                                 'Estamos aguardando para tentar novamente.')
                    join_timeouts = 0
                if connect_deadline is not None and time.monotonic() + gap + 8 >= connect_deadline:
                    raise Fail('Prazo total de conexão PSN esgotado. ' + why)
                log.info('event=psn.espera tentativa=%d duracao_ms=%d', attempt, round(gap * 1000))
                self._sleep(gap)
                continue
            if started:
                notes.append(started)
            if link.kind != 'chiaki':
                j.step = 'criando o controle'
                self.ensure_pad()                                  # direto: o controle pertence à sessão
            j.step = 'aguardando a imagem do console' + (f' (tentativa {attempt} de {attempts})' if attempts > 1 else '')
            image_deadline = time.monotonic() + wait
            last = None
            while time.monotonic() < image_deadline:
                if not link.running:
                    why = 'A conexão com o console caiu antes de transmitir. ' + (
                        (link.stream_hint() if psn and hasattr(link, 'stream_hint') else '') or link.log_tail() or 'Veja agent/logs.')
                    break
                if psn and getattr(link, 'stalled', None) and link.stalled(PSN_NO_SESSION_SECONDS):
                    why = (f'O chiaki-ng não iniciou a conexão em {PSN_NO_SESSION_SECONDS} s (ficou no menu ou em '
                           '"Waiting for console"). Confira no chiaki-ng se "Main PS4 Console" aparece na lista da PSN.')
                    break
                last = link.frame()
                if last.ok:
                    self.panel_connection_expired = False
                    self.panel_controls_completed = False
                    if identity.enabled(t):
                        self._paired_identity = self._connection_identity(t)
                    if attempt > 1:
                        notes.append(f'Conectou na tentativa {attempt}.')
                    return ' '.join(x for x in [*notes, f'Conectado. {last.message}'] if x)
                self._sleep(2)
            else:
                why = 'Sem imagem do console dentro do prazo. ' + (last.message if last else '')
            if attempt >= attempts:
                break
            if attempt < attempts:
                log.info('rota PSN: tentativa %s falhou (%s); tentando de novo', attempt, why)
                with self._lock:
                    j.preparation_stage = j.preparation_stage_token = None
                link.stop()
                # A PSN leva alguns segundos para apagar a sessão anterior; reabrir logo dá "Holepunch session was
                # deleted on PSN server" / "Failed to create session".
                gap = link._multiplayer_gate.interval_seconds if gated else PSN_RETRY_GAP_SECONDS * attempt
                if connect_deadline is not None and time.monotonic() + gap + 8 >= connect_deadline:
                    raise Fail('Prazo total de conexão PSN esgotado. ' + why)
                log.info('event=psn.espera tentativa=%d duracao_ms=%d', attempt, round(gap * 1000))
                self._sleep(gap)
        raise Fail(why)

    @staticmethod
    def _is_busy_session_error(exc: Exception) -> bool:
        if getattr(exc, 'busy_session', False):
            return True
        msg = str(exc)
        return ('Another Remote Play session is connected to host' in msg
                or 'Remote Play busy on host' in msg
                or 'outra sessão de Uso Remoto aberta' in msg
                or 'não liberou a sessão de Uso Remoto anterior' in msg)

    def _start_link(self, t: Target, j: Job, psn: bool, attempt: int, attempts: int):
        if psn and hasattr(self.link, 'preparation_progress'):
            with self._lock:
                token = object()
                j.preparation_stage_token = token
                j.preparation_stage = None
            def record(stage):
                # O fechamento pode aguardar o loop; ignore trabalhos inelegíveis antes do lock.
                if j.kind != 'prepare' or j.panel_test or j.reconnect_session or j.activation_session:
                    return
                with self._lock:
                    if (self.job is j and j.preparation_stage_token is token and j.kind == 'prepare'
                            and j.reservation_id and not j.panel_test and not j.cancelled.is_set()
                            and j.state == 'running' and not j.reconnect_session and not j.activation_session):
                        allowed = ('device_validated', 'session_created',
                                   'console_join', 'control_ack', 'media_video')
                        if isinstance(stage, str) and stage in allowed:
                            j.preparation_stage = stage
            self.link.preparation_progress = record
        if psn and hasattr(self.link, 'set_attempt'):
            self.link.set_attempt(attempt)
        try:
            return self.link.start(t, self._sleep)
        except LinkError as first_error:
            self._mark_console_busy(getattr(first_error, 'console_code', None))
            if j.reservation_id and not (j.reconnect_session or j.activation_session):
                raise
            if psn or not self._is_busy_session_error(first_error):
                raise
            last_error = first_error
            for delay in self.BUSY_SESSION_RETRY_DELAYS:
                j.step = 'aguardando liberação da sessão anterior no console'
                self._sleep(delay)
                j.step = 'conectando ao console' + (f' (tentativa {attempt} de {attempts})' if attempts > 1 else '')
                try:
                    return self.link.start(t, self._sleep)
                except LinkError as retry_error:
                    self._mark_console_busy(getattr(retry_error, 'console_code', None))
                    if not self._is_busy_session_error(retry_error):
                        raise
                    last_error = retry_error
            raise last_error

    def _wake(self, t: Target, j: Job) -> str:
        j.step = 'procurando o console'
        found = self.d.discover(t.host, t.platform, self.cfg.discovery_timeout_seconds)
        if identity.enabled(t):
            identity.expected(t)
            if len(found) != 1:
                identity.reject('descoberta ausente ou ambígua')
            identity.check_mac(t, found[0].host_id)
        state = found[0].state if found else None
        if state == 'ligado':
            return 'Console ligado.'
        # A descoberta LAN identifica o aparelho mesmo sem MAC no cadastro.
        # Use uma cópia apenas na consulta; não altere a identidade do alvo.
        key_target = t
        if not identity.enabled(t) and found and found[0].host_id:
            key_target = replace(t, mac=found[0].host_id)
        key = self.link.regist_key(key_target)
        if not key:
            if state == 'em repouso':
                raise Fail('Console em repouso e sem chave de registro para acordá-lo (pareie o console ou preencha "regist_key").')
            raise Fail(f'Console não respondeu em {t.host} (desligado, fora da rede ou porta bloqueada).')
        j.step = 'acordando o console'
        self.d.wake(t.host, key, t.platform)
        deadline = time.monotonic() + float(self.cfg.wake_timeout_seconds)
        while time.monotonic() < deadline:
            self._sleep(3)
            found = self.d.discover(t.host, t.platform, self.cfg.discovery_timeout_seconds)
            if found and found[0].state == 'ligado':
                self._sleep(5)                                  # o Remote Play sobe alguns segundos depois
                self.woke = True
                return 'Console acordado.'
        raise Fail('O console não ligou após o comando de acordar (confira "Ativar ligar o console pela rede" e a chave de registro).')

    def _open_game(self, t: Target, j: Job, game: dict) -> str:
        if self._cloud_enabled(t):
            self._cloud_preflight(t, j, game)
        if self.cfg.screen_guard_enabled:
            if (type(t.profile_version) is not int or t.profile_version <= 0 or
                    not t.expected_profile_name or not t.profile_name_unique or
                    not game.get('title_id') or game.get('detect') or game.get('force')):
                raise Fail('Inconclusivo: informe título, nome exclusivo e versão do perfil para o preparo seguro.')
            return self._standard_open(t, j, game, str(game.get('title') or game.get('slug') or 'jogo'))
        slug, title = game.get('slug'), game.get('title') or game.get('slug') or 'jogo'
        launch = game.get('launch') if isinstance(game.get('launch'), dict) else {}
        if game.get('title_id') or game.get('detect'):
            return self._standard_open(t, j, game, title)
        # Roteiro do painel (proprietário/equipe) tem prioridade; senão o do config.json deste agente.
        steps = list(launch.get('steps') or []) or (t.games.get(slug) if slug else None)
        source = 'do painel' if launch.get('steps') else 'do agente'
        j.step = f'abrindo "{title}"'
        if not steps and (t.psn_account_id or t.local_host or t.direct):
            # Sem roteiro e sem o código do jogo: fluxo padrão procurando o ícone pelo NOME do jogo no menu do console.
            return self._standard_open(t, j, {**game, 'by_name': True}, title)
        if not steps:
            if self.cfg.require_game_script:
                raise Fail(f'Sem roteiro para abrir "{title}": cadastre o roteiro no menu Roteiros do painel '
                           f'(ou games.{slug} no config.json do agente).')
            self.ready_game = slug
            return f'Jogo "{title}": sem roteiro de abertura configurado; confirme na tela que ele está aberto.'
        refs = {}
        for name, data in (launch.get('images') or {}).items():
            try:
                from .vision import decode_reference
                refs[name] = decode_reference(name, data)
            except Exception as e:
                raise Fail(f'Imagem de referência "{name}" inválida: {e}')
        pad = self.ensure_pad()
        screen = Screen(self.link, refs, System(t, self.d.discover))

        def progress(i: int, raw: str) -> None:
            j.step = f'abrindo "{title}" — passo {i} de {len(steps)}: {raw}'

        run_pad_steps(pad, steps, self._sleep, screen=screen, on_step=progress)
        j.step = f'conferindo "{title}"'
        self._sleep(2)
        f = self.link.frame()
        if not f.ok:
            raise Fail(f'Após o roteiro de "{title}" a imagem sumiu: {f.message}')
        self.ready_game = slug
        checked = ' Jogo confirmado na tela.' if screen.confirmed else ' (roteiro sem confirmação visual do jogo)'
        return f'Roteiro de abertura de "{title}" executado ({len(steps)} passos, roteiro {source}).{checked}'

    def _resume_game(self, t: Target, j: Job) -> str:
        """Falha de abertura é não fatal com vídeo: devolve o controle, sem insistir."""
        from .presence import PsnPresence, StateReader, normalize_title
        from .standard_flow import resume_game
        from .links import CheckedPad
        from .telemetry import resume_skipped
        from .resume_diagnostics import ResumeScreen, log_anchor_failure, enqueue_failure, observation
        game = j.preparation_game
        code = normalize_title(str(game.get('title_id') or ''))
        expected = str(game.get('title_name') or game.get('title') or '').strip()
        if not code or not expected:
            resume_skipped('sem_codigo' if not code else 'sem_nome')
            return 'Jogo sem código ou nome esperado; controle devolvido sem navegar.'
        # Agentes/preparos antigos sem orçamento usam o menor prazo suportado.
        try:
            timeout = max(15, min(300, float(game.get('reconnect_timeout_seconds') or 15)))
        except (TypeError, ValueError):
            timeout = 15
        now = time.monotonic()
        down_since = self._down_since if self._down_since is not None else now
        until = min(now + self.REOPEN_LIMIT, down_since + timeout - self.REOPEN_OBSERVATION_MARGIN)
        if until - now < self.REOPEN_MIN_START:
            resume_skipped('tempo_insuficiente')
            return 'Tempo insuficiente para reabrir; controle devolvido sem navegar.'

        class BudgetExpired(Exception):
            pass

        focus = ''
        screen = ResumeScreen()
        attempts = 0
        seen_markers = {}
        seen_blockers = set()

        def failed_anchor(reason):
            resume_skipped(reason, focus=screen.focus, expected=expected)
            log_anchor_failure(screen, attempts, reason, seen_markers, seen_blockers)
            enqueue_failure(screen, attempts, reason)
            return 'Tela incerta ou tempo insuficiente; controle devolvido sem navegar.'

        def check():
            self._check_cancelled()
            if time.monotonic() >= until:
                raise BudgetExpired()

        def sleep(seconds):
            check()
            self._sleep(min(seconds, max(0, until - time.monotonic())))
            check()

        def read(fn, deadline=until):
            # OCR/presença podem bloquear por segundos. A thread só lê; jamais
            # envia controles nem publica estado. O job pode desistir/revogar já.
            done, result, errors = threading.Event(), [], []

            def reading():
                try:
                    result.append(fn())
                except Exception as error:
                    errors.append(error)
                finally:
                    done.set()

            check()
            if time.monotonic() >= deadline:
                raise BudgetExpired()
            threading.Thread(target=reading, daemon=True, name='console-resume-read').start()
            while not done.wait(.05):
                check()
                if time.monotonic() >= deadline:
                    raise BudgetExpired()
            check()
            if time.monotonic() >= deadline:
                raise BudgetExpired()
            if errors:
                raise errors[0]
            return result[0]

        try:
            check()
            # Só anuncia a fase depois de reconhecer positivamente a tela inicial.
            from .vision import ps4_home_screen, normalize
            if t.platform != 'PS4':
                resume_skipped('plataforma_nao_suportada')
                return 'Tela incerta ou jogo na tela; controle devolvido sem navegar.'
            anchor_until = min(until, time.monotonic() + self.REOPEN_ANCHOR_WAIT)
            previous_token = None
            anchor_name = None
            recognized = False
            reason = 'tela_nao_reconhecida'
            while time.monotonic() < anchor_until and attempts < 8:
                started = time.monotonic()
                attempts += 1
                try:
                    candidate = read(self._resume_frame, anchor_until)
                    # DirectLink: não repetir OCR nem reconhecer um receiver/quadro antigo.
                    fresh = candidate.token is None or candidate.token != previous_token
                    previous_token = candidate.token
                    if fresh:
                        screen = candidate
                        if screen.image is not None and screen.valid:
                            screen.focus = read(lambda: self._focused_name(screen.image), anchor_until)
                            screen.lines = read(lambda: self._screen_text(screen.image), anchor_until)
                            focus = screen.focus
                            markers, blocker = observation(screen)
                            for key, value in markers.items():
                                seen_markers[key] = seen_markers.get(key, False) or value
                            if blocker:
                                seen_blockers.add(blocker)
                            name = normalize(focus)
                            if name:
                                if name not in {'novidades', 'what s new', 'playstation store'}:
                                    return failed_anchor('foco_fora_da_ancora' if anchor_name else 'tela_nao_reconhecida')
                                if anchor_name is not None and name != anchor_name:
                                    return failed_anchor('foco_fora_da_ancora')
                                anchor_name = name
                            if ps4_home_screen(focus, screen.lines, anchor=True):
                                recognized = True
                                break
                except BudgetExpired:
                    break
                remaining = anchor_until - time.monotonic()
                if remaining > 0:
                    sleep(min(remaining, max(0, started + self.REOPEN_ANCHOR_INTERVAL - time.monotonic())))
            if not recognized:
                return failed_anchor(reason)
            if until - time.monotonic() < self.REOPEN_MIN_START:
                return failed_anchor('tempo_insuficiente')
            check()
            j.reopening_game = True
            j.step = 'reabrindo o jogo contratado'
            state = StateReader(PsnPresence(t.psn_account_id) if t.psn_account_id else None,
                                System(t, self.d.discover) if (t.local_host or t.direct) else None)
            reader = state.read
            state.read = lambda: read(reader)
            pad = CheckedPad(self.ensure_pad(), check, self._lock)
            opened = resume_game(pad, state, lambda: read(lambda: self.link.frame().ok), code,
                                 target=expected,
                                 read_name=lambda: read(self._focused_name), read_screen=lambda: read(self._screen_text),
                                 sleep=sleep, check=check, max_tiles=int(game.get('max_tiles') or 5),
                                 navigation_budget=lambda minimum: until - time.monotonic() >= minimum,
                                 anchor_snapshot=(screen.focus, screen.lines))
            self._check_cancelled()
            return 'Jogo reaberto.' if opened else 'Abertura não confirmada; controle devolvido ao jogador.'
        except Cancelled:
            raise
        except Exception as error:
            self._check_cancelled()
            if not j.reopening_game and attempts:
                return failed_anchor('tempo_insuficiente' if isinstance(error, BudgetExpired) else 'leitura_indisponivel')
            resume_skipped('tempo_insuficiente' if isinstance(error, BudgetExpired) else 'leitura_indisponivel',
                           focus=focus, expected=expected)
            if not self.streaming:
                raise Fail('Vídeo perdido durante a reabertura.')
            return 'Reabertura interrompida; vídeo e controle devolvidos ao jogador.'

    def _cloud_enabled(self, t):
        return t.platform == 'PS5' and getattr(self.cfg, 'ps5_cloud_launch_enabled', False) is True

    def ps5_launch_readiness(self, t):
        """Configuração independente; 'configured' não atesta login, jogo ou perfil.

        Não consulta Sony nem deduz a identidade cloud da associação Remote Play.
        """
        if t.platform != 'PS5':
            return dict(presence='unsupported', cloud='unsupported', profile_proof='unsupported')
        return dict(
            presence=('disabled' if getattr(self.cfg, 'ps5_app_presence_enabled', False) is not True
                      else 'configured' if t.psn_account_id else 'unavailable'),
            cloud=('disabled' if not self._cloud_enabled(t)
                   else 'configured' if t.psn_account_id and t.ps5_cloud_duid else 'unavailable'),
            profile_proof='unavailable' if self.cfg.screen_guard_enabled else 'disabled')

    def _cloud_authorized(self, j, game):
        with self._lock:
            return (self.job is j and j.kind == 'prepare' and not j.cancelled.is_set()
                    and not self.session_id and not j.activation_session and not j.reconnect_session
                    and not game.get('recovery_session_id')
                    and (bool(j.reservation_id) and not game.get('force')
                         or game.get('detect') is True and game.get('force') is True))

    def _cloud_launcher(self, t, app=None):
        from .cloud_launch import CloudLauncher
        from .presence_app import AppPresence
        return CloudLauncher(app or AppPresence(t.psn_account_id), t.ps5_cloud_duid,
                             observation_seconds=self.cfg.ps5_cloud_observation_seconds,
                             inconclusive_seconds=self.cfg.ps5_cloud_inconclusive_seconds,
                             sleep=self._sleep)

    def _cloud_preflight(self, t, j, game):
        from .cloud_launch import CloudLaunchError
        will_launch = not self.cfg.screen_guard_enabled and bool(game.get('title_id') or game.get('detect'))
        if will_launch and not self._cloud_authorized(j, game):
            raise Fail('PS5: abertura cloud exige preparo pago ou Reconhecer jogo, sem sessão ativa.')
        try:
            self._cloud_launcher(t).check_pending()
        except CloudLaunchError as error:
            self._cloud_failure(j, error)
        j.data['ps5_readiness'] = self.ps5_launch_readiness(t)
        if not t.ps5_cloud_duid:
            log.warning('ps5_cloud_sem_vinculo console_id=%s acao=prepare fallback=navegacao_tela', t.console_id)
            j.data['cloud_binding_missing'] = True
        if self.cfg.screen_guard_enabled:
            # Sem prova PS5 dentro do jogo: não substituir cloud por navegação
            # protegida apenas pelo OCR PS4, nem desligar a guarda para prosseguir.
            self._cloud_failure(j, CloudLaunchError('profile_proof_unavailable'))

    def _cloud_failure(self, j, error, cloud_rule=None):
        j.data['cloud_launch'] = error.reason
        if cloud_rule is not None:
            j.data['cloud_rule'] = cloud_rule
        if error.reason == 'game_menu_stuck':
            raise Fail('O PS5 abriu o jogo, mas não foi possível voltar do menu. Tente preparar o console novamente.') from None
        if error.blocked_until is not None:
            j.data['cloud_blocked_until'] = error.blocked_until
            from datetime import datetime, timezone
            until = datetime.fromtimestamp(error.blocked_until, timezone.utc).astimezone()
            raise Fail(
                'Não foi possível confirmar se o jogo abriu no PS5. '
                'A equipe deve verificar a tela do console. '
                f'As tentativas automáticas estão suspensas até {until:%d/%m/%Y às %H:%M} '
                '(horário local). Aguarde esse horário antes de tentar novamente.'
            ) from None
        raise Fail(str(error)) from None

    def _save_cloud_diagnostic(self, reason, image):
        """Captura local no padrão flow, sem OCR ou identificadores no nome/log."""
        from pathlib import Path
        import uuid
        try:
            if image is None:
                image = self.link.frame().image
            if image is not None:
                folder = Path(__file__).resolve().parents[1] / 'logs' / (
                    time.strftime('flow-%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8])
                folder.mkdir(parents=True, exist_ok=True)
                image.save(folder / f'01-{time.strftime("%H%M%S")}-cloud-{reason}.png')
                log.info('ps5_cloud_captura salva na pasta de logs')
        except Exception:
            log.warning('ps5_cloud_captura indisponivel')

    def _ps4_direct(self, t, j, game, state, lan, progress):
        from ipaddress import IPv4Address, IPv4Network
        from .ps4_direct import load_credential, launch
        from .presence import StateReader
        from .standard_flow import FlowResult, _ready
        import re

        if t.platform != 'PS4':
            return None

        def skip(reason: str) -> None:
            log.info('abertura direta PS4: não tentada (%s)', reason)
            return None

        code = str(game.get('title_id') or '')
        if not getattr(self.cfg, 'ps4_direct_launch_enabled', False):
            return skip('chave desligada')
        if self.cfg.screen_guard_enabled:
            return skip('proteção de tela ligada')
        if self.woke:
            return skip('console acabou de ser acordado')
        if lan is None:
            return skip('console sem IP local')
        if not re.fullmatch(r'CUSA[0-9]{5}', code):
            return skip('sem código CUSA')
        self._check_cancelled()
        if not self._cloud_authorized(j, game):
            return skip('preparo sem autorização')
        local_networks = ((0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16), (0xA9FE0000, 16))

        def local_address(host):
            try:
                address = IPv4Address(host)
            except ValueError:
                return False
            return any(address in IPv4Network(network) for network in local_networks)

        # Não iniciar descoberta unicast para um endereço externo cadastrado.
        if t.local_host and not local_address(t.local_host):
            return skip('endereço fora da rede privada')
        initial = state.read()
        if initial is None:
            return skip('estado ilegível')
        if initial.title_id:
            return skip('outro jogo ou o mesmo jogo aberto')
        credential = load_credential()
        if credential is None:
            return skip('credencial ausente')
        try:
            host, _ = lan.host()
        except Fail:
            return skip('console não respondeu na rede local')
        if not local_address(host):
            return skip('endereço fora da rede privada')
        # Uma presença PSN atrasada não pode esconder outro jogo na rede local.
        local_state = StateReader(lan=lan)
        local = local_state.read()
        if local is None:
            return skip('estado ilegível')
        if local.title_id:
            return skip('outro jogo ou o mesmo jogo aberto')

        def authorized():
            self._check_cancelled()
            if not self._cloud_authorized(j, game):
                raise Fail('PS4: abertura direta exige preparo pago ou Reconhecer jogo, sem sessão ativa.')

        progress('abrindo pelo código no PS4')
        started = time.monotonic()
        outcome = launch(host, credential, code, before_send=authorized)
        log.info('abertura direta PS4: %s (%.2fs)', outcome, time.monotonic() - started)
        if outcome == 'not_sent':
            return None
        deadline = time.monotonic() + 45
        while True:
            authorized()
            current = state.read()
            if current is None or current.title_id != code:
                current = local_state.read()
            if current is not None and current.title_id == code:
                configured = game.get('settle_seconds')
                settle = float(self.cfg.game_settle_seconds if configured is None else configured)
                result = FlowResult(code, current.title_name or str(game.get('title') or ''),
                                    'direto PS4', 0, 'PS4 aberto pelo código; estado e imagem confirmados.',
                                    [{'title_id': code, 'title_name': current.title_name}])
                return _ready(lambda: self.link.frame().ok, self._sleep,
                              0 if game.get('detect') else settle, result)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Fail('PS4: abertura direta sem confirmação do jogo; preparo interrompido.')
            self._sleep(min(2, remaining))

    def _standard_open(self, t: Target, j: Job, game: dict, title: str) -> str:
        """Fluxo padrão (sem roteiro): estado pela presença PSN e/ou DDP, perfil → menu → ícone do jogo → confirmação."""
        from .presence import PsnPresence, StateReader
        from .standard_flow import FlowError, PS5FlowError, open_game
        # O preflight recusa explicitamente a combinação com guarda sem prova PS5.
        cloud_enabled = (t.platform == 'PS5' and getattr(self.cfg, 'ps5_cloud_launch_enabled', False) is True
                         and not self.cfg.screen_guard_enabled
                         and bool(game.get('title_id') or game.get('detect')))
        lan = System(t, self.d.discover) if (t.local_host or t.direct) else None
        state = StateReader(PsnPresence(t.psn_account_id) if t.psn_account_id else None, lan)
        app_enabled = t.platform == 'PS5' and getattr(self.cfg, 'ps5_app_presence_enabled', False) is True
        app = None
        references = []
        if app_enabled:
            from .presence_app import AppPresence
            from .vision import decode_reference
            app = AppPresence(t.psn_account_id)
            for name, data in ((game.get('launch') or {}).get('images') or {}).items():
                try:
                    references.append(decode_reference(name, data))
                except Exception:
                    raise Fail('PS5: imagem de referência inválida; revise o cadastro.') from None

        def progress(step: str) -> None:
            j.step = f'"{title}": {step}'

        def screen():
            if hasattr(self.link, 'check_connection'):
                try:
                    self.link.check_connection()
                except LinkError as error:
                    raise FlowError(str(error)) from error
            frame = self.link.frame()
            return frame.image if t.platform != 'PS5' or frame.ok else None

        if game.get('row_name_verified'):
            from .linked_games import open_linked_game, LinkedGameMissing, LinkedCodeMismatch
            metadata = {k: game.get(k) for k in ('recognition_token', 'profile_version')}
            metadata['game_id'] = str(game.get('id') or '')
            j.data = metadata.copy()
            if t.platform == 'PS5' and not app_enabled:
                raise Fail('PS5: reconhecimento pela fileira exige a proteção de presença PS App habilitada.')

            def row_snapshot():
                frame = self.link.frame()
                if not frame.ok or frame.image is None:
                    raise FlowError('Imagem da fileira indisponível.')
                image = frame.image.copy()
                return self._focused_name(image), self._screen_text(image)

            runtime = self
            class AuthorizedPad:
                def press(self, button, hold):
                    with runtime._lock:
                        runtime._check_cancelled()
                        lease = getattr(runtime, 'operational_lease_valid', None)
                        if runtime.session_id or (lease is not None and not lease()):
                            raise FlowError('Console ocupado ou concessão expirada; fila interrompida.')
                        runtime.ensure_pad().press(button, hold)
            try:
                result = open_linked_game(AuthorizedPad(), app if app_enabled else state,
                    lambda: self.link.frame().ok, str(game.get('title_id') or ''),
                    str(game.get('title_name') or game.get('title') or ''),
                    platform=t.platform, detect=game.get('detect') is True,
                    screen=screen, read_name=self._focused_name, read_screen=self._screen_text,
                    sleep=self._sleep, progress=progress,
                    max_tiles=max(1, min(15, int(game.get('max_tiles') or 15))),
                    settle=0 if game.get('detect') else float(self.cfg.game_settle_seconds
                        if game.get('settle_seconds') is None else game['settle_seconds']),
                    row_snapshot=row_snapshot,
                    verify_profile=(lambda: self._verify_menu_profile(t)) if self.cfg.screen_guard_enabled else None)
            except FlowError as error:
                j.data = {**metadata, 'safe_to_continue': isinstance(error, LinkedGameMissing),
                          'review_required': isinstance(error, LinkedCodeMismatch)}
                raise Fail(str(error)) from error
            j.data = {**metadata, 'title_id': result.title_id, 'title_name': result.title_name,
                      'closed': game.get('detect') is True, 'safe_to_continue': True}
            if not game.get('detect'):
                self.ready_game = game.get('slug')
            return result.message

        trace = None
        if game.get('force') and not self.cfg.screen_guard_enabled:  # F3 não grava nomes em capturas
            from pathlib import Path
            folder = Path(__file__).resolve().parents[1] / 'logs' / time.strftime('flow-%Y%m%d-%H%M%S')
            folder.mkdir(parents=True, exist_ok=True)
            count = [0]

            def trace(label: str, image=None) -> None:
                count[0] += 1
                try:
                    if image is None:
                        image = self.link.frame().image
                    if image is not None:
                        image.save(folder / f'{count[0]:02d}-{time.strftime("%H%M%S")}-{label}.png')
                except Exception:
                    pass
            log.info('diagnóstico do fluxo em %s', folder)
        try:
            configured_settle = game.get('settle_seconds')
            settle = float(self.cfg.game_settle_seconds if configured_settle is None else configured_settle)
            by_name = bool(game.get('detect') or game.get('by_name'))
            r = None
            if t.platform == 'PS4':
                if getattr(self.cfg, 'ps4_direct_launch_enabled', False):
                    r = self._ps4_direct(t, j, game, state, lan, progress)
                else:
                    log.info('abertura direta PS4: não tentada (chave desligada)')
            if cloud_enabled:
                from .cloud_launch import CloudLaunchError
                from .presence_app import AppPresence
                from .presence import normalize_title
                from .standard_flow import FlowResult, ps5_cloud_observation
                app = app or AppPresence(t.psn_account_id)
                launcher = self._cloud_launcher(t, app)
                last_rejection = [None, None, None]
                generation = self.video_generation
                identity = self._connection_identity(t)
                cloud_duid = t.ps5_cloud_duid
                last_frame = [None]
                previous_menu = None
                menu_attempts = 0
                next_menu_attempt = 0.0

                def authorized():
                    with self._lock:
                        lease_valid = getattr(self, 'operational_lease_valid', None)
                        return (self._cloud_enabled(t) and not self.cfg.screen_guard_enabled
                                and self.video_generation == generation
                                and self._connection_identity(t) == identity
                                and t.ps5_cloud_duid == cloud_duid
                                and (lease_valid is None or lease_valid())
                                and self._cloud_authorized(j, game))

                def frame_ok():
                    # frame.ok sozinho também aceita um último quadro congelado.
                    stamp = getattr(self.link, 'last_video_at', 0.0)
                    fresh = self._fresh_screen() and (last_frame[0] is None or stamp > last_frame[0])
                    last_frame[0] = stamp
                    return fresh and authorized()

                def diagnostic(reason, image, rule=None):
                    nonlocal previous_menu
                    last_rejection[:] = [reason, image, rule]
                    if reason != 'menu_de_jogo':
                        previous_menu = None

                def recover_game_menu(menu, circle_back):
                    nonlocal previous_menu, menu_attempts, next_menu_attempt
                    if launcher.clock() < next_menu_attempt:
                        return
                    if previous_menu != (menu, circle_back):
                        previous_menu = (menu, circle_back)
                        return
                    with self._lock:
                        self._check_cancelled()
                        if not authorized():
                            raise CloudLaunchError('unauthorized', sent=True)
                        if not self._fresh_screen():
                            return
                        if not circle_back or menu_attempts >= 2:
                            raise CloudLaunchError('game_menu_stuck', sent=True)
                        self.ensure_pad().press('circle')
                        menu_attempts += 1
                        previous_menu = None
                        next_menu_attempt = launcher.clock() + 6.0
                    log.info('ps5_cloud_menu acao=voltar tentativa=%d', menu_attempts)

                def observe(game_menu=None):
                    nonlocal previous_menu
                    presence = ps5_cloud_observation(
                        app, normalize_title(game.get('title_id') or ''), title, screen, frame_ok,
                        safe_screen=self.cfg.screen_guard_enabled, verify_profile=lambda: self._verify_menu_profile(t),
                        require_name=game.get('detect') is True, diagnostic=diagnostic, game_menu=game_menu)
                    if presence is not None:
                        previous_menu = None
                    return presence

                try:
                    p = launcher.open(str(game.get('title_id') or ''),
                        reservation_id=j.reservation_id or f'recognize-{j.started}',
                        authorized=authorized,
                        observe=observe, observe_completed=lambda: observe(
                            recover_game_menu if j.kind == 'prepare' and not game.get('detect') else None),
                        progress=progress)
                except CloudLaunchError as error:
                    reason, image, rule = last_rejection
                    if error.sent and error.reason != 'pending':
                        self._save_cloud_diagnostic(reason or 'inconclusivo', image)
                    cloud_rule = {'reason': reason, 'rule': rule} if reason else None
                    self._cloud_failure(j, error, cloud_rule=cloud_rule)
                if p is not None:
                    if not authorized():
                        self._cloud_failure(j, CloudLaunchError('unauthorized', sent=True))
                    r = FlowResult(p.title_id, p.title_name or title, 'cloud PS5', 0,
                                   'PS5 aberto pelo código; presença e tela confirmadas.',
                                   [{'title_id': p.title_id, 'title_name': p.title_name}], 'psn+tela', '')
                else:
                    progress('PS5 sem vínculo confirmado para abertura cloud; usando abertura pela tela'
                             if not t.ps5_cloud_duid else
                             'abertura cloud não enviada; usando abertura pela tela')
            if r is None:
                def can_send_ps_prompt() -> bool:
                    self._check_cancelled()
                    with self._lock:
                        return (t.platform == 'PS5' and t.route == 'internet_psn'
                                and j.kind == 'prepare' and not self.session_id
                                and not j.reconnect_session and not j.activation_session
                                and getattr(self.link, 'kind', '') != 'chiaki'
                                and self.claim_ps_prompt())

                r = open_game(self.ensure_pad(), state, lambda: self.link.frame().ok, str(game.get('title_id') or ''),
                          woke=self.woke, detect=by_name, sleep=self._sleep, progress=progress,
                          settle=0 if game.get('detect') else settle, trace=trace,
                          max_tiles=max(1, min(15, int(game.get('max_tiles') or 5))),
                          expected_name=str(game.get('title') or '') if by_name else '',
                          start=str(game.get('start') or 'auto') if game.get('start') in ('auto', 'welcome', 'menu') else 'auto',
                          screen=screen, read_name=self._focused_name, read_screen=self._screen_text,
                          title_name=str(game.get('title_name') or game.get('title') or ''),
                          platform=t.platform,
                          safe_screen=self.cfg.screen_guard_enabled,
                          app_presence_enabled=app_enabled, app_presence=app,
                          screen_timeout=getattr(self.cfg, 'ps5_screen_timeout_seconds', 120.0),
                          game_references=references,
                          verify_profile=lambda: self._verify_menu_profile(t),
                          can_send_ps_prompt=can_send_ps_prompt,
                          can_close_existing=lambda: game.get('detect') is True
                              and self._cloud_authorized(j, game))
        except FlowError as e:
            if hasattr(self.link, 'check_connection'):
                self.link.check_connection()
            j.data = {'seen': e.seen}
            if cloud_enabled and not t.ps5_cloud_duid:
                j.data['cloud_binding_missing'] = True
            if app_enabled:
                j.data.update(confirmation_source=getattr(e, 'confirmation_source', ''),
                              fallback_reason=getattr(e, 'fallback_reason', ''))
                if game.get('detect'):
                    from .vision import png_base64
                    image = getattr(e, 'image', None)
                    if image is not None:
                        image = image.copy()
                        image.thumbnail((640, 360))
                        j.data['screenshot'] = png_base64(image)
                    else:
                        j.data['screenshot'] = self._evidence()
            message = str(e)
            if cloud_enabled and not t.ps5_cloud_duid:
                message = 'Abertura cloud não enviada: vincule este PS5 no PlayStation App. A tentativa pela tela falhou: ' + message
            failure = Fail(message)
            if isinstance(e, PS5FlowError):
                failure.diagnostic_message = str(e)
                if trace is not None and e.image is not None:
                    trace('unrecognized', e.image)
            raise failure from e
        j.data = {'title_id': r.title_id, 'title_name': r.title_name, 'path': r.path, 'tile': r.tile, 'seen': r.seen or []}
        if app_enabled or (cloud_enabled and r.path == 'cloud PS5'):
            j.data.update(confirmation_source=r.confirmation_source, fallback_reason=r.fallback_reason)
        if cloud_enabled:
            j.data['ps5_readiness'] = self.ps5_launch_readiness(t)
            if not t.ps5_cloud_duid:
                j.data['cloud_binding_missing'] = True
        if game.get('detect'):
            j.step = f'"{title}": tirando o print do jogo para a aprovação'
            self._sleep(8)                      # o jogo sai da tela preta de carregamento
            j.data['screenshot'] = self._evidence()
        if not game.get('detect'):
            self.ready_game = game.get('slug')
        return f'{r.message} Caminho: {r.path}. Jogo confirmado pelo console.'

    def _resume_frame(self):
        """Um quadro imutável para os dois OCRs; sem gravar ou emitir imagem."""
        from .resume_diagnostics import ResumeScreen
        stamp = getattr(self.link, 'last_video_at', None)
        token = (id(getattr(self.link, 'receiver', self.link)), stamp) if stamp is not None else None
        frame = self.link.frame()
        image = getattr(frame, 'image', None)
        return ResumeScreen(image=image.copy() if image is not None else None, token=token,
                            valid=bool(frame.ok and self.streaming))

    def _screen_text(self, image=None) -> list[str]:
        try:
            if self.cfg.screen_guard_enabled and not self._fresh_screen():
                return []
            from .vision import read_text
            img = image if image is not None else self.link.frame().image
            return read_text(img) if img is not None else []
        except Exception:
            return []

    def _focused_name(self, image=None) -> str:
        """Nome do ícone no recorte específico da plataforma conectada."""
        try:
            from .vision import focused_name
            img = image if image is not None else self.link.frame().image
            if img is None:
                return ''
            platform = getattr(getattr(self, '_target', None), 'platform', 'PS4')
            return focused_name(img, platform)
        except Exception:
            return ''

    def _evidence(self) -> str | None:
        """Print atual do console (tons de cinza, 640 px) em base64 — evidência do jogo reconhecido."""
        try:
            from .vision import png_base64
            img = self.link.frame().image
            if img is None:
                return None
            img = img.copy()
            img.thumbnail((640, 360))
            return png_base64(img)
        except Exception:
            return None

    def claim_ps_prompt(self) -> bool:
        """Reserva o toque no PS: nunca com jogador, e no máximo um a cada 10 min (preparo e teste somados)."""
        with self._lock:
            j, now = self.job, time.monotonic()
            if self.session_id or (j and (j.activation_session or j.reconnect_session)):
                return False
            if self._ps_prompt_at is not None and now - self._ps_prompt_at < 600:
                return False
            self._ps_prompt_at = now
            return True

    # ------------------------------------------------------------ sessão do jogador
    def start_stream(self, target: Target, session_id: str, *, require_media: bool = False,
                     control_epoch: int | None = None) -> tuple[bool, str]:
        started = time.monotonic()
        context = dict(console_id=target.console_id, session_id=session_id, generation=self.video_generation)
        event('stream.activate.started', **context)
        result = 'exception'
        try:
            response = self._start_stream(target, session_id, require_media=require_media, control_epoch=control_epoch)
            result = 'ok' if response[0] else 'refused'
            return response
        finally:
            event('stream.activate.finished', **context, result=result,
                  duration_ms=int((time.monotonic() - started) * 1000))

    def _start_stream(self, target: Target, session_id: str, *, require_media: bool = False,
                      control_epoch: int | None = None) -> tuple[bool, str]:
        with self._lock:
            existing = self._target
            if (existing is not None and getattr(existing, 'player_count', 1) == 2
                    and getattr(target, 'player_count', 1) == 1):
                # A identidade B não é enviada em consultas ou no start do navegador.
                # Reutilizar somente o contexto privado do preparo da mesma conexão.
                if self._connection_identity(existing)[:-3] != self._connection_identity(target)[:-3]:
                    return False, 'A identidade do preparo multiplayer mudou.'
                target = existing
            # Card 428: pedido atrasado não ressuscita um controle que a API já revogou.
            if type(control_epoch) is int and control_epoch <= self._revoked_epochs.get(session_id, 0):
                return False, 'Controle revogado: faça uma nova entrada na sessão.'
            if identity.enabled(target) and getattr(self, '_paired_identity', None) != self._connection_identity(target):
                return False, 'Conclua o pareamento protegido para esta conta e aparelho de QA.'
            if self.session_retired(session_id):
                return False, 'Sessão encerrada neste console.'
            ok, message = self.start_session(session_id, require_media=require_media)
            if not ok and not (self.job and self.job.state == 'running'):
                self.start_job(target, 'connect', wait=0, activation_session=session_id)
            return ok, message

    def start_session(self, session_id: str, *, require_media: bool = False) -> tuple[bool, str]:
        observer_candidate = None
        if (getattr(self.cfg, 'ps5_disconnect_events_enabled', False) is True
                and self.session_id != session_id and self._target is not None and self._target.platform == 'PS5'):
            from .ps5_disconnect import DisconnectObserver
            observer_candidate = DisconnectObserver(
                True, getattr(self.cfg, 'ps5_disconnect_capture_enabled', False),
                memory_frames=getattr(self.cfg, 'ps5_recovery_ai_enabled', False))
        with self._lock:
            if self.cfg.screen_guard_enabled and (
                    not self._profile_confirmed or self._screen_interrupted or
                    (self.session_id != session_id and time.monotonic() - self._profile_proof_at > 30)):
                return False, 'Inconclusivo: faça novo preparo seguro para confirmar o perfil.'
            if not session_id or session_id in self._retired_sessions:
                return False, 'Sessão encerrada neste console.'
            if self.job and (self.job.state == 'running' or self.job.cancelled.is_set()):
                return False, 'Preparação ainda em andamento.'
            if self.session_id and self.session_id != session_id:
                return False, 'Há outra sessão de jogador ativa.'
            if not self.streaming:
                return False, 'Console não está conectado (a preparação não terminou).'
            if (self.session_id != session_id or require_media) and not self.media_ready():
                self._drop_pad()
                return False, MEDIA_INCONCLUSIVE
            if self.cfg.screen_guard_enabled and self.session_id != session_id:
                from .screen_guard import classify_screen
                if (self._screen_monitor is None or classify_screen(
                        self._screen_text(), self._screen_monitor.expected_title) != 'JOGO_ESPERADO'):
                    self._profile_confirmed = False
                    self._screen_interrupted = True
                    self.video_generation += 1
                    self._set_video_output_blocked(True)
                    self._profile_check = self._profile_result('inconclusivo', self._profile_target)
                    self._drop_pad()
                    return False, 'Inconclusivo: tela de sistema ou jogo não confirmado; refaça o preparo.'
            # Conteúdo preto/carregando é permitido quando há quadro decodificado recente.
            f = self.link.frame()
            pad = self.ensure_pad()
            pad.reset()
            if self.session_id != session_id:
                self._last_video_at = getattr(self.link, 'last_video_at', 0.0) or time.monotonic()
                self._down_since = None
                self._retry_at = 0.0
                if self._outages_session != session_id:
                    if not self.cfg.screen_guard_enabled:
                        self.video_generation = 0
                    self._outages_session = session_id
                    self._outages = []
                    self._outage_sequence = uuid.uuid4().int & ((1 << 62) - 1)
                elif self._outages and self._outages[-1]['end'] is None:
                    self._down_since = self._outages[-1]['start']
                    self._recovery_at = time.monotonic()
            if self.session_id != session_id:
                self._disconnect_observer = None
                if self._target is not None and self._target.platform == 'PS5':
                    self._disconnect_observer = observer_candidate
                guard = self._screen_recovery
                if guard and guard.get('session') == session_id:
                    if (guard['state'] in ('checking', 'reopening') and guard.get('title_required')
                            and not guard.get('title_ok') and guard['stop'].is_set()):
                        self._resume_title_check(guard)   # sair e voltar não pula a conferência
                    elif guard['state'] in ('checking', 'reopening') and time.monotonic() >= guard.get('deadline', 0):
                        self._release_screen_recovery(guard)
                else:
                    if guard:
                        self._release_screen_recovery(guard)
                    self._screen_recovery = None
                same_session = bool(self._detached_exit and self._detached_exit[0] == session_id)
                if same_session:
                    _, self._exit_target, self._exit_title_id, self._exit_failed = self._detached_exit
                else:
                    self._reopen_requests = set()
                    self._reopen_attempts = 0
                    self._reopen_last_at = 0.0
                self._detached_exit = None
            self.session_id = session_id
            if self._monitor_thread is None or not self._monitor_thread.is_alive() or self._monitor_stop.is_set():
                self._monitor_stop = threading.Event()
                self._monitor_thread = threading.Thread(target=self._monitor_session,
                    args=(session_id, self._monitor_stop), daemon=True, name='console-reconnect')
                self._monitor_thread.start()
            self._job_event('session.started', result='active')
            return True, f'Sessão liberada. {f.message}'

    def bind_input_channel(self, session_id: str, *, share_button_enabled=False, generation=None):
        """Fence independente do guard visual; troca e reset usam o lock do pad."""
        with self._lock:
            if not session_id or session_id != self.session_id:
                raise PermissionError('Controle revogado.')
            generation = self.video_generation if generation is None else generation
            if self.cfg.screen_guard_enabled and not self.media_allowed(session_id, generation):
                raise PermissionError('Controle revogado.')
            script_owns_pad = self.job and self.job.reconnect_session and self.job.state == 'running'
            if self.pad is not None and not script_owns_pad:
                self.pad.reset()
            connection = object()
            self._input_connection = connection
        return lambda command: self.input(session_id, command, generation=generation,
                                          connection=connection, share_button_enabled=share_button_enabled)

    def input(self, session_id: str, command: dict, generation=None, *,
              connection=None, share_button_enabled=False) -> None:
        waiting_at = time.monotonic()
        waited_ms = 0.0
        try:
            with self._lock:
                waited_ms = (time.monotonic() - waiting_at) * 1000
                lease_valid = getattr(self, 'operational_lease_valid', None)
                if lease_valid is not None and not lease_valid():
                    raise PermissionError('Concessão operacional expirada; controle revogado.')
                if not session_id or session_id != self.session_id:
                    raise PermissionError('Controle revogado ou sessão diferente da ativa neste console.')
                if connection is not None and connection is not self._input_connection:
                    return
                if self.cfg.screen_guard_enabled:
                    if type(generation) is not int or generation != self.video_generation:
                        return  # canal antigo não altera nem neutraliza o controle da geração nova
                    if not self.media_allowed(session_id, generation):
                        self._drop_pad()
                        return
                guard = self._screen_recovery
                if guard and guard['state'] in ('checking', 'reopening'):
                    if time.monotonic() >= guard.get('deadline', float('inf')):
                        self._release_screen_recovery(guard)
                if guard and guard['state'] in ('checking', 'reopening', 'wrong_game'):
                    return  # Aguarda confirmação; jogo errado não libera o controle.
                if self.job and self.job.reconnect_session and self.job.state == 'running':
                    return  # O pad pertence ao roteiro; input do jogador não o fecha.
                if not self.streaming:
                    if isinstance(command, dict) and command.get('seat') == 1:
                        raise LinkError('Segundo assento indisponível; neutralização não comprovada.')
                    self._drop_pad()
                    return
                from remoteplay.media.webrtc_control import validate_command, BUTTONS
                seat = 0
                if isinstance(command, dict) and 'seat' in command:
                    command = dict(command)
                    seat = command.pop('seat')
                    if type(seat) is not int or seat not in (0, 1):
                        raise ValueError('Assento inválido.')
                if seat == 1:
                    guest = getattr(self.link, '_guest', None)
                    if (self._target is None or getattr(self._target, 'player_count', 1) != 2
                            or guest is None or guest.state != 'active' or guest.pad is None):
                        raise PermissionError('Segundo assento indisponível.')
                if (isinstance(command, dict) and command.get('type') == 'button'
                        and isinstance(command.get('name'), str)
                        and command['name'].lower() in PLAYER_BLOCKED):
                    raise PermissionError('Comando bloqueado por segurança.')
                command = validate_command(command)
                if (seat == 1 or share_button_enabled is not True) and (command.get('name') == 'share' or
                        'share' in command.get('buttons', ())):
                    raise PermissionError('Botão Share bloqueado nesta plataforma.')
                try:
                    pad = guest.pad if seat == 1 else self.ensure_pad()
                    if command['type'] == 'state':
                        if seat == 1 or getattr(pad, 'robust_controls', False) is True:
                            pad.apply_state(command)
                        else:
                            for name in sorted(BUTTONS):
                                pad.apply({'type': 'button', 'name': name, 'pressed': name in command['buttons']})
                            for name, value in command['axes'].items():
                                pad.apply({'type': 'axis', 'name': name, 'value': value})
                    else:
                        pad.apply(command)
                except PermissionError:
                    raise
                except (LinkError, GamepadUnavailable, OSError, RuntimeError):
                    # A conexão pode cair entre a checagem e a escrita no controle.
                    if seat == 0:
                        self._drop_pad()
                    else:
                        raise
                    if getattr(self.link, 'controls_robust_enabled', False) is True:
                        raise  # keep the channel's failed state retryable
        finally:
            # Resumo periódico fora do lock que protege a sessão e o pad.
            self.input_lock_timing.observe(waited_ms)

    def retire_session(self, session_id: str) -> None:
        """Impede que um start atrasado ressuscite uma sessão já encerrada pela API."""
        if not session_id:
            return
        observer = None
        with self._lock:
            self._retired_sessions[session_id] = None
            if self._detached_exit and self._detached_exit[0] == session_id:
                self._detached_exit = None
            if self._screen_recovery and self._screen_recovery.get('session') == session_id:
                self._release_screen_recovery(self._screen_recovery)
                self._screen_recovery = None
            if self.session_id == session_id:
                observer, self._disconnect_observer = self._disconnect_observer, None
                if self._screen_recovery:
                    self._screen_recovery['stop'].set()
                    self._screen_recovery['connected'].set()
                    self._screen_recovery = None
            if self.job and self.job.activation_session and self.job.activation_session == session_id and self.job.state == 'running':
                self.job.cancelled.set()
            if self.job and self.job.reconnect_session == session_id and self.job.state == 'running':
                self.job.cancelled.set()
            if len(self._retired_sessions) > 2048:
                self._retired_sessions.pop(next(iter(self._retired_sessions)))
        if observer is not None:
            observer.close()

    def session_retired(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._retired_sessions

    def revoke(self, session_id: str | None = None, *, control_epoch: int | None = None) -> None:
        with self._lock:
            if session_id and type(control_epoch) is int:
                self._revoked_epochs[session_id] = max(control_epoch, self._revoked_epochs.pop(session_id, 0))
                if len(self._revoked_epochs) > 2048:
                    self._revoked_epochs.pop(next(iter(self._revoked_epochs)))
            if session_id and self.session_id and session_id != self.session_id:
                return                                                   # pedido de outra sessão: não afeta a atual
            if self.cfg.screen_guard_enabled:
                self._profile_confirmed = False
                self.video_generation += 1
                self._set_video_output_blocked(True)
            if self.session_id:
                # O jogador pode ter saído do jogo (menu, outro app): a próxima preparação roda o roteiro de novo.
                self.ready_game = None
                self.ready_identity = None
                if self.job is not None:
                    self.job.protected = False           # a sessão usou o preparo
            self._monitor_stop.set()
            if self.job and self.job.reconnect_session and self.job.state == 'running':
                self.job.cancelled.set()
            if self.job and self.job.activation_session and (session_id is None or self.job.activation_session == session_id) and self.job.state == 'running':
                self.job.cancelled.set()
            self.session_id = None
            observer = self._disconnect_observer
            self._disconnect_observer = None
            guard = self._screen_recovery
            if guard:
                guard['stop'].set()
                guard['connected'].set()
                if not session_id or guard.get('session') != session_id or session_id in self._retired_sessions:
                    self._release_screen_recovery(guard)
                    self._screen_recovery = None
            if (guard and getattr(self.cfg, 'ps5_recovery_ai_enabled', False) is True
                    and session_id and session_id not in self._retired_sessions):
                if not self._detached_exit or self._detached_exit[0] != session_id:
                    self._detached_exit = (session_id, self._exit_target, self._exit_title_id, self._exit_failed)
            else:
                self._detached_exit = None
            self._exit_watch = None
            self._exit_target, self._exit_title_id, self._exit_failed = None, '', False
            self._console_error = None
            self._console_error_session = None
            self._console_error_since = None
            self._console_error_outages = []
            self._input_connection = None
            self._guest_lost_since = None
            self._guest_loss_reason = None
            if self.pad is not None:
                try:
                    if getattr(getattr(self, '_target', None), 'player_count', 1) == 2:
                        self.pad.reset_strict()
                    else:
                        self.pad.reset()
                except Exception as e:
                    log.warning('falha ao soltar os controles: %s', e)
        if observer is not None:
            observer.close()

    def _cancel_idle(self, reservation_id=None, preparation_only=False, idle_only=False):
        with self._lock:
            if self.session_id:
                return False, None
            j = self.job
            if idle_only and j and (j.state == 'running' or j.is_protected()
                                    or (j.thread and j.thread.is_alive())):
                return False, None
            if not preparation_only and j and j.is_protected():
                return False, None
            if preparation_only and j and ((j.kind != 'prepare' and not j.reservation_id) or j.panel_test or
                                           (reservation_id and j.reservation_id != str(reservation_id))):
                return False, None
            if j and not j.cancelled.is_set():
                self._job_event('job.cancel_requested', j)
                j.cancelled.set()
            return True, j

    def disconnect(self) -> None:
        self.disconnect_if_idle()

    def disconnect_if_idle(self, reservation_id=None, preparation_only=False, idle_only=False) -> bool:
        allowed, j = self._cancel_idle(reservation_id, preparation_only, idle_only)
        if not allowed:
            return False
        if preparation_only and reservation_id and j is None:
            return True  # preparo já descartado; não tocar numa conexão sem esse trabalho
        if j and j.thread:
            j.thread.join(JOB_STOP_TIMEOUT_SECONDS)
            if j.thread.is_alive():
                raise TimeoutError('Encerramento do trabalho pendente; aguarde nova tentativa.')
        with self._operations, self._lock:
            if self.session_id or self.job is not j:
                return False
            try:
                self._stop_link()
            except Exception:
                self._schedule_idle_release(j)
                raise
            self.job = None
            return True

    def standby(self, reservation_id=None, preparation_only=False) -> tuple[bool, str]:
        """Cancela o preparo cooperativamente; nunca atinge uma geração ou sessão posterior."""
        self._job_event('standby.requested')
        allowed, j = self._cancel_idle(reservation_id, preparation_only)
        if not allowed:
            return False, 'Console ocupado por outra operação ou sessão de jogador.'
        if j and j.thread:
            j.thread.join(JOB_STOP_TIMEOUT_SECONDS)
            if j.thread.is_alive():
                raise TimeoutError('Encerramento do trabalho pendente; aguarde nova tentativa.')
        with self._operations, self._lock:
            if self.session_id or self.job is not j:
                return False, 'Outro trabalho passou a usar o console.'
            self._drop_pad()
            fn = getattr(self.link, 'standby', None)
            ok = False
            if fn is not None and self.streaming:
                try:
                    ok = bool(fn())
                except Exception as e:
                    log.warning('falha ao pedir repouso erro=%s', type(e).__name__)
            try:
                self._stop_link()
            except Exception:
                self._schedule_idle_release(j)
                raise
            self._job_event('standby.finished', j, 'standby' if ok else 'disconnected')
            self.job = None
            if fn is None:
                return False, 'Este método não coloca o console em repouso; conexão encerrada.'
            return ok, 'Console colocado em repouso.' if ok else 'O console não confirmou o repouso; conexão encerrada.'


class System:
    """O que o próprio PS4/PS5 informa na rede local: jogo aberto (descoberta UDP) e abrir jogo pelo código (Second Screen)."""

    def __init__(self, t: Target, discover: Callable = discovery.discover):
        self.t, self.discover = t, discover
        self._host: str | None = None

    def host(self) -> tuple[str, str]:
        """(IP, ID do console) na rede local: o IP cadastrado ou, sem ele, o console com o mesmo nome na rede."""
        if self._host:
            return self._host, self._id
        names = {n.lower() for n in (self.t.nickname, self.t.identifier) if n}
        if self.t.local_host:
            found = self.discover(self.t.local_host, self.t.platform, 3.0)
        else:
            found = [c for c in self.discover(None, self.t.platform, 3.0) if (c.host_name or '').lower() in names]
        if not found:
            raise Fail('O console não respondeu na rede local deste agente. Abrir/confirmar o jogo pelo sistema só funciona '
                       'com o agente na mesma rede do console (informe o IP local do console no cadastro).')
        self._host, self._id = found[0].address, found[0].host_id or found[0].address
        return self._host, self._id

    def running_app(self) -> tuple[str, str]:
        """(código, nome) do jogo aberto agora; vazios na tela inicial."""
        host, _ = self.host()
        found = self.discover(host, self.t.platform, 3.0)
        raw = found[0].raw if found else {}
        return raw.get('running-app-titleid', ''), raw.get('running-app-name', '')

    def is_running(self, wanted: str) -> bool:
        from .vision import contains_text
        code, name = self.running_app()
        w = wanted.strip()
        return bool(code) and (code.upper() == w.upper() or contains_text(name, w))

    def boot(self, title_id: str) -> None:
        if discovery.family(self.t.platform) != 'PS4':
            raise Fail('Abrir o jogo pelo código está disponível só para PS4; no PS5 use os passos de navegação.')
        from .secondscreen import SecondScreenError, Session, credential_for
        host, console_id = self.host()
        try:
            with Session(host, credential_for(console_id)) as s:
                s.boot(title_id)
        except SecondScreenError as e:
            raise Fail(str(e))

    def pair(self, pin: str) -> str:
        if discovery.family(self.t.platform) != 'PS4':
            raise Fail('O registro de aplicativo (PIN) é usado só no PS4.')
        from .secondscreen import SecondScreenError, Session, credential_for
        host, console_id = self.host()
        try:
            Session(host, credential_for(console_id), pin=pin.strip()).open().close()
        except SecondScreenError as e:
            raise Fail(str(e))
        return f'Agente registrado no console ({host}). Os passos "abrir pelo código" já podem ser usados.'


class Screen:
    """O que está na tela agora: texto (OCR) e imagens de referência. Usado pelos passos visuais do roteiro."""

    def __init__(self, link, refs: dict | None = None, system: System | None = None):
        self.link, self.refs, self.system = link, refs or {}, system
        self.confirmed = False                  # algum passo de espera/confirmação visual passou
        self.last_text = ''

    def _image(self):
        if hasattr(self.link, 'check_connection'):
            self.link.check_connection()
        f = self.link.frame()
        if f.image is None:
            raise Fail(f'Sem imagem do console para conferir a tela: {f.message}')
        return f.image

    def has_text(self, wanted: str) -> bool:
        from .vision import VisionUnavailable, contains_text, read_text
        try:
            lines = read_text(self._image())
        except VisionUnavailable as e:
            raise Fail(str(e))
        self.last_text = ' | '.join(lines)[:300]
        return contains_text(' '.join(lines), wanted)

    def has_image(self, name: str) -> bool:
        from .vision import MATCH_THRESHOLD, match_score
        ref = self.refs.get(name)
        if ref is None:
            raise Fail(f'Imagem de referência "{name}" não cadastrada neste roteiro.')
        return match_score(self._image(), ref) >= MATCH_THRESHOLD

    def seen(self, kind: str, target: str) -> bool:
        return self.has_text(target) if kind == 'text' else self.has_image(target)

    def describe(self, kind: str, target: str) -> str:
        what = f'o texto "{target}"' if kind == 'text' else f'a imagem "{target}"'
        shown = f' Texto na tela: {self.last_text}.' if kind == 'text' and self.last_text else ''
        return what + shown


def _visual(screen: Screen | None, raw: str) -> Screen:
    if screen is None:
        raise Fail(f'Passo "{raw}" precisa da leitura de tela (indisponível neste roteiro).')
    return screen


def run_pad_steps(pad, steps: list, sleep=time.sleep, screen: Screen | None = None, on_step=None) -> None:
    """Roteiro de abertura. Passos (um por linha):
    - botão: "ps", "cross", "dpad_right"…; "wait:SEGUNDOS"; "hold:BOTÃO:SEGUNDOS"
    - "wait_text:SEGUNDOS:TEXTO" / "wait_image:SEGUNDOS:NOME" — espera aparecer na tela (senão falha)
    - "press_until_text:BOTÃO:MÁX:TEXTO" / "press_until_image:BOTÃO:MÁX:NOME" — aperta até aparecer (navegar até o jogo)
    - "press_if_text:BOTÃO:TEXTO" / "press_if_image:BOTÃO:NOME" — aperta só se estiver na tela (ex.: "Seja bem-vindo")
    - "boot:CUSA00000" — abre o jogo pelo código (PS4 na rede local; agente registrado com PIN)
    - "wait_app:SEGUNDOS:CUSA00000" — o próprio console confirma que o jogo (código ou nome) está aberto
    """
    for i, raw in enumerate(steps, 1):
        text = str(raw).strip()
        s = text.lower()
        if on_step:
            on_step(i, text)
        if s.startswith('wait:'):
            sleep(float(s.split(':', 1)[1]))
        elif s.startswith('hold:'):
            _, name, secs = s.split(':')
            pad.press(name, float(secs))
        elif s.startswith(('wait_text:', 'wait_image:')):
            kind = 'text' if s.startswith('wait_text:') else 'image'
            _, secs, target = text.split(':', 2)
            sc = _visual(screen, text)
            deadline = time.monotonic() + float(secs)
            while not sc.seen(kind, target):
                if time.monotonic() >= deadline:
                    raise Fail(f'Não apareceu {sc.describe(kind, target)} em {secs} s.')
                sleep(1.0)
            sc.confirmed = True
        elif s.startswith(('press_until_text:', 'press_until_image:')):
            kind = 'text' if s.startswith('press_until_text:') else 'image'
            _, button, limit, target = text.split(':', 3)
            sc = _visual(screen, text)
            presses = 0
            while not sc.seen(kind, target):
                if presses >= int(limit):
                    raise Fail(f'Não encontrou {sc.describe(kind, target)} após {limit} toques em "{button}".')
                pad.press(button.lower())
                presses += 1
                sleep(1.0)
            sc.confirmed = True
        elif s.startswith('boot:'):
            sc = _visual(screen, text)
            if sc.system is None:
                raise Fail('Abrir pelo código exige o console na rede local do agente.')
            sc.system.boot(text.split(':', 1)[1])
        elif s.startswith('wait_app:'):
            _, secs, target = text.split(':', 2)
            sc = _visual(screen, text)
            if sc.system is None:
                raise Fail('Confirmar pelo sistema exige o console na rede local do agente.')
            deadline = time.monotonic() + float(secs)
            while not sc.system.is_running(target):
                if time.monotonic() >= deadline:
                    code, name = sc.system.running_app()
                    now = f'{name} ({code})' if code else 'nenhum jogo (tela inicial)'
                    raise Fail(f'O console não confirmou "{target}" aberto em {secs} s. Aberto agora: {now}.')
                sleep(2.0)
            sc.confirmed = True
        elif s.startswith(('press_if_text:', 'press_if_image:')):
            kind = 'text' if s.startswith('press_if_text:') else 'image'
            _, button, target = text.split(':', 2)
            if _visual(screen, text).seen(kind, target):
                pad.press(button.lower())
                sleep(1.0)
        else:
            pad.press(s)
        sleep(0.4)
