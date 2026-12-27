"""Formas de o agente falar com o console ("links"). O orquestrador, o vídeo WebRTC e os testes usam só esta interface.

- ChiakiLink  (método remote_play_chiaki): chiaki-ng em processo separado + controle virtual (ViGEmBus) + captura da janela.
- DirectLink  (método remote_play_direct): protocolo Remote Play dentro do agente (pyremoteplay incorporada): sem janela,
  sem monitor e com controle próprio por console — vários consoles no mesmo PC. Só rede local.

Interface comum:
    kind, available, unavailable_reason
    registered(t) -> bool | None          está registrado/pareado para este console? (None = não deu para saber)
    regist_key(t) -> str                  chave de registro (hex) para acordar o console; '' se desconhecida
    start(t, sleep) / running / stop()    abrir e fechar a conexão com o console
    frame() -> media.Frame                checagem REAL da imagem atual
    video_frame()                         quadro atual para o WebRTC (av.VideoFrame ou matriz RGB) ou None
    audio_track()                         faixa de áudio própria para o WebRTC, ou None (sessão sem áudio)
    audio_peak(seconds) -> (pico|None, msg)
    new_pad()                             controle do jogador: apply(cmd), press(nome), reset(), close()
    pair(t, pin) -> (ok, msg)             registro com o PIN do console (só DirectLink)
    log_tail() -> str
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from pathlib import Path

from . import media, winutil
from .chiaki import ChiakiDriver, ChiakiError
from .gamepad import PLAYER_BLOCKED, GamepadUnavailable, VirtualPad
from . import connection_errors, identity

log = logging.getLogger('consoleagent.links')
DATA_DIR = Path(__file__).resolve().parent.parent / 'data'


def _log_remoteplay_drop(session, attempt):
    # Texto arbitrário da rede pode conter dados privados; só reconhecer valores conhecidos.
    reasons = {'Server shutting down': 'servidor_encerrando'}
    raw = getattr(session, 'disconnect_reason', '')
    reason = reasons.get(raw, 'informado_nao_classificado' if raw else 'nao_informado') if isinstance(raw, str) else 'nao_informado'
    log.info('event=remoteplay.queda tentativa=%s motivo=%s erro_presente=%s',
             attempt, reason, bool(getattr(session, 'error', None)))


class LinkError(Exception):
    pass


# =====================================================================================================  chiaki-ng
class ChiakiLink:
    kind = 'chiaki'

    HIDE_FAILS = 8          # capturas ruins seguidas, transmitindo e fora da tela = PrintWindow não funciona aqui

    def __init__(self, path: str, make_pad=VirtualPad, frame_fn=media.frame, audio_fn=media.audio_peak,
                 hide_window: bool = False):
        self.driver = ChiakiDriver(path)
        self._make_pad, self._frame, self._audio = make_pad, frame_fn, audio_fn
        self._win, self._win_at = None, 0.0
        self.hide_window = hide_window
        self._hidden: tuple | None = None          # (pid, posição original) da janela tirada da tela
        self._hide_fails = 0
        self._hide_broken = False                  # a captura fora da tela falhou neste PC: janela fica visível

    def _maybe_hide(self) -> None:
        pid = self.driver.pid
        if not (self.hide_window and pid and not self._hide_broken) or (self._hidden and self._hidden[0] == pid):
            return
        w = winutil.main_window(pid)
        if w:
            pos = winutil.move_offscreen(w)
            self._hidden, self._hide_fails = (pid, pos), 0

    def _reveal(self, why: str) -> None:
        pid = self.driver.pid
        if self._hidden and self._hidden[0] == pid and self._hidden[1]:
            winutil.move_to(winutil.main_window(pid), self._hidden[1])
        self._hidden, self._hide_broken = None, True
        log.warning('janela do chiaki-ng de volta à tela: %s', why)

    path = property(lambda self: self.driver.path)
    available = property(lambda self: self.driver.available)
    running = property(lambda self: self.driver.running)
    pid = property(lambda self: self.driver.pid)

    @property
    def unavailable_reason(self) -> str:
        return '' if self.available else f'chiaki-ng não encontrado em {self.driver.path}.'

    @identity.guarded
    def registered(self, t) -> bool | None:
        if identity.enabled(t):
            identity.expected(t)
            if self.driver.registered(t.nickname, t.profile) is not True:
                identity.reject('registro Chiaki ausente no perfil solicitado')
            # `list` informa apelidos, sem prova do Account ID. Não autoriza abertura.
            identity.reject('Chiaki não comprova conta e aparelho nesta versão')
        return self.driver.registered(t.nickname) if t.nickname else None

    @identity.guarded
    def regist_key(self, t) -> str:
        if identity.enabled(t):
            self.registered(t)
        return t.regist_key

    @identity.guarded
    def start(self, t, sleep=time.sleep) -> str:
        if identity.enabled(t):
            self.registered(t)
        if t.direct:
            self.driver.start_direct(t.nickname, t.host, t.passcode, t.profile)
            return ''
        return self.driver.start_psn_gui(t.nickname, t.psn_gui_steps, t.profile, t.platform, sleep=sleep)

    def stop(self) -> None:
        self.driver.stop()

    def stream_hint(self) -> str:
        return self.driver.session_hint()

    def stalled(self, seconds: float) -> bool:
        """Modo PSN: o chiaki-ng está aberto há `seconds` e nem começou uma sessão (ficou no menu/espera)."""
        d = self.driver
        return (getattr(d, 'mode', None) == 'psn_gui' and d.started_at is not None
                and time.monotonic() - d.started_at > seconds and d.session_state() is None)

    def frame(self) -> media.Frame:
        # Modo PSN: a janela mostra o menu do chiaki-ng mesmo sem console — só vale imagem com a sessão transmitindo.
        self._maybe_hide()
        if getattr(self.driver, 'mode', None) == 'psn_gui' and self.driver.running and not self.driver.streaming:
            return media.Frame(False, f'Sem transmissão: {self.driver.session_hint()}.')
        f = self._frame(self.driver.pid)
        if self._hidden and self.driver.streaming:
            self._hide_fails = 0 if f.ok else self._hide_fails + 1
            if self._hide_fails >= self.HIDE_FAILS:
                self._reveal(f'a captura com a janela fora da tela não funcionou ({f.message})')
                f = self._frame(self.driver.pid)
        return f

    def set_video_output_blocked(self, blocked):
        self._video_output_blocked = blocked

    def video_frame(self):
        if getattr(self, '_video_output_blocked', False):
            return None
        now = time.monotonic()
        if now - self._win_at > 1.0:                 # posição da janela 1×/s
            self._maybe_hide()
            self._win, self._win_at = winutil.main_window(self.driver.pid), now
        if not self._win:
            return None
        return winutil.capture_window(self._win)     # resiste a janelas por cima; cai para a captura de tela se preciso

    def audio_track(self):
        return None                                   # sem faixa isolada: sessão sem áudio

    def audio_peak(self, seconds: float = 1.5):
        return self._audio(self.driver.pid, seconds)

    def new_pad(self):
        return self._make_pad()

    def pair(self, t, pin: str):
        reg = self.registered(t)
        if reg:
            return True, f'"{t.nickname}" está registrado no chiaki-ng deste PC.'
        how = ('No PC do agente: abra o chiaki-ng → registre o console com o PIN de Configurações → Configurações da Conexão '
               'de Uso Remoto → Adicionar Dispositivo. Use como apelido a identificação do painel.')
        if reg is None:
            return False, 'Não foi possível consultar os consoles do chiaki-ng. ' + how
        return False, f'"{t.nickname}" ainda não está registrado no chiaki-ng. ' + how

    def log_tail(self) -> str:
        return self.driver.log_tail()


# =====================================================================================================  direto
_BUTTONS = {'cross': 'CROSS', 'circle': 'CIRCLE', 'square': 'SQUARE', 'triangle': 'TRIANGLE', 'l1': 'L1', 'r1': 'R1',
            'l2': 'L2', 'r2': 'R2', 'l3': 'L3', 'r3': 'R3', 'options': 'OPTIONS', 'share': 'SHARE',
            'dpad_up': 'UP', 'dpad_down': 'DOWN', 'dpad_left': 'LEFT', 'dpad_right': 'RIGHT',
            'ps': 'PS', 'touchpad': 'TOUCHPAD'}
_AXES = {'left_x': ('left', 'x'), 'left_y': ('left', 'y'), 'right_x': ('right', 'x'), 'right_y': ('right', 'y')}


def _rp():
    """Importa a biblioteca incorporada sob demanda (o agente funciona sem ela no modo chiaki-ng)."""
    try:
        import pyremoteplay  # noqa: F401
        from pyremoteplay.device import RPDevice
        from pyremoteplay.profile import Profiles
        from pyremoteplay.receiver import AVReceiver
        return RPDevice, Profiles, AVReceiver
    except Exception as e:  # dependências ausentes
        raise LinkError('Remote Play direto indisponível: instale as dependências do agente (pip install -r requirements.txt). '
                        f'Detalhe: {e.__class__.__name__}: {e}') from e


def profiles_path() -> str:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return str(DATA_DIR / 'remoteplay_profiles.json')


def load_profiles():
    _, Profiles, _ = _rp()
    Profiles.set_default_path(profiles_path())
    return Profiles.load(profiles_path())


class CheckedPad:
    """Toques do roteiro serializados com revoke/stop e checados antes de enviar."""

    def __init__(self, pad, check, lock):
        self.pad, self.check, self.lock = pad, check, lock

    def press(self, name, hold=0.12):
        with self.lock:
            self.check()
            if name not in ('dpad_right', 'cross'):
                raise PermissionError('Comando não permitido na retomada.')
            self.pad.press(name, hold)


class DirectPad:
    """Controle do jogador enviado direto na sessão Remote Play deste console (não existe controle virtual no Windows)."""

    def __init__(self, controller, check=lambda: None, check_player=None, *, robust_controls=False):
        from .input_timing import InputTiming
        self._c = controller
        self.robust_controls = robust_controls is True
        self._c.robust_controls = self.robust_controls
        self._check = check
        self._check_player = check if check_player is None else check_player
        self._pressed: set[str] = set()
        self._dirty_buttons: set[str] = set()
        # F0.3: console_send_interval = só envios com estado novo (taxa real);
        # reenvios de keepalive do mesmo estado vão para métrica própria.
        self.send_timing = InputTiming('console_send_interval')
        self.keepalive_timing = InputTiming('console_keepalive_interval')
        self.idle_timing = InputTiming('console_idle_interval')
        self._c.on_state_sent = self._state_sent

    def _state_sent(self, now) -> None:
        keepalive = getattr(self._c, 'last_state_was_keepalive', False) is True
        if keepalive:
            self.keepalive_timing.interval(now)
        else:
            self.send_timing.interval(now, idle=self.idle_timing)

    def apply(self, command: dict) -> None:
        self._check_player()
        kind, name = command.get('type'), str(command.get('name', '')).lower()
        if name in PLAYER_BLOCKED:
            raise PermissionError('Comando bloqueado por segurança.')
        if kind == 'button':
            if name not in _BUTTONS:
                raise ValueError(f'Botão desconhecido: {name}')
            pressed = bool(command.get('pressed', True))
            if pressed == (name in self._pressed) and name not in self._dirty_buttons:
                return                                # sem mudança (repetição)
            if self.robust_controls:
                (self._pressed.add if pressed else self._pressed.discard)(name)
                self._dirty_buttons.add(name)
            result = self._c.button(_BUTTONS[name], 'press' if pressed else 'release')
            if name in ('l3', 'r3'):
                # MEL-0114: prova de que o clique do analógico chegou ao Remote Play (False = sessão inválida).
                log.info('event=input.stick_click name=%s pressed=%s sent=%s', name, pressed, result is not False)
            if result is False and self.robust_controls:
                raise LinkError('Controle indisponível durante envio de botão.')
            (self._pressed.add if pressed else self._pressed.discard)(name)
            self._dirty_buttons.discard(name)
        elif kind == 'axis':
            if name not in _AXES:
                raise ValueError(f'Eixo desconhecido: {name}')
            stick, axis = _AXES[name]
            self._c.stick(stick, axis=axis, value=max(-1.0, min(1.0, float(command.get('value', 0)))))
        else:
            raise ValueError('Tipo de comando inválido.')

    def apply_state(self, command: dict) -> None:
        """Caller holds the runtime fence; publish axes together after validation."""
        from remoteplay.media.webrtc_control import validate_command, BUTTONS
        command = validate_command(command)
        self._check_player()
        failures = []
        for name in sorted(BUTTONS):
            try:
                self.apply({'type': 'button', 'name': name, 'pressed': name in command['buttons']})
            except Exception as error:
                failures.append(error)
        axes = command['axes']
        self._c.set_sticks((float(axes['left_x']), float(axes['left_y'])),
                           (float(axes['right_x']), float(axes['right_y'])))
        if failures:
            raise failures[0]

    def press(self, name: str, hold: float = 0.12) -> None:
        """Toque curto (roteiros internos; pode usar o botão PS)."""
        self._check()
        name = name.lower()
        if name not in _BUTTONS:
            raise ValueError(f'Botão desconhecido: {name}')
        self._c.button(_BUTTONS[name], 'tap', delay=hold)
        # Pela internet um pacote pode se perder. Se o "soltar" some, o console acha que o botão segue apertado e repete o
        # movimento (ex.: ← várias vezes). Reenvia o histórico: o console aplica só o evento mais novo (o "soltar").
        for _ in range(2):
            time.sleep(0.12)
            self._check()
            try:
                self._c._send_event()
            except Exception:
                break

    def reset(self) -> None:
        for name in list(self._pressed | (self._dirty_buttons if self.robust_controls else set())):
            try:
                self._c.button(_BUTTONS[name], 'release')
            except Exception:
                pass  # Try every release even when one write fails during shutdown.
        self._pressed.clear()
        for stick in ('left', 'right'):
            try:
                self._c.stick(stick, point=(0.0, 0.0))
            except Exception:
                pass

    def close(self) -> None:
        try:
            self.reset()
        except Exception:
            pass


class _IdrLimiter:
    """One admission gate for loss recovery and browser PLI, across threads."""
    def __init__(self):
        self._lock = threading.RLock()
        self._pending = None
        self._last = float('-inf')
        self._next = float('-inf')
        self._last_loss = float('-inf')
        self._interval = 1.0

    def admit(self, now, loss):
        with self._lock:
            if now - self._last_loss >= 16:
                self._interval = 1.0
                self._next = min(self._next, self._last + 1)
            if loss:
                self._last_loss = now
            if now < self._next:
                return False
            self._last = now
            self._next = now + self._interval
            if loss:
                self._interval = min(8.0, self._interval * 2)
            return True

    def queue(self, now, loss):
        with self._lock:
            # Keep recording losses even while a loop callback is pending.
            if self._pending is not None:
                if loss:
                    self._last_loss = now
                return False
            if not self.admit(now, loss):
                return False
            self._pending = now
            return True

    def dispatched(self, now):
        with self._lock:
            # Gate the actual send time as well, in case the loop was delayed.
            if self._pending is not None:
                self._next += max(0, now - self._pending)
                self._last = now
                self._pending = None


class DirectLink:
    """Uma sessão Remote Play por console, num laço asyncio próprio (thread dedicada)."""

    kind = 'direct'
    raw_remote_play_video = True  # Receiver frames only; never a desktop/window capture.
    path = 'Remote Play direto (pyremoteplay incorporada)'
    SESSION_TIMEOUT = 30.0

    def __init__(self, *, experimental_h264_passthrough=False, native_ctr=False, video_diagnostics_enabled=False, fec_enabled=True, idr_on_loss_enabled=True):
        from .media_telemetry import VideoDiagnostics
        self.video_diagnostics = VideoDiagnostics(udp_host=True) if video_diagnostics_enabled else None
        self._passthrough = experimental_h264_passthrough
        self._native_ctr = native_ctr
        self._fec_enabled = fec_enabled
        self._idr_on_loss_enabled = idr_on_loss_enabled is True
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._loop_lock = threading.RLock()
        self._loop_stopping = False
        self.device = None
        self.receiver = None
        self.error = ''
        self._connection_error = ''
        self.ps5_lifecycle_enabled = False

    # ------------------------------------------------------------ infraestrutura
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._loop_lock:
            if self._loop_stopping:
                raise LinkError('Encerramento do loop Remote Play pendente.')
            if self._loop is None or not self._thread or not self._thread.is_alive():
                loop = asyncio.new_event_loop()
                thread = threading.Thread(target=self._serve_loop, args=(loop,), daemon=True, name='remoteplay-loop')
                self._loop, self._thread = loop, thread
                try:
                    thread.start()
                except BaseException:
                    self._loop = self._thread = None
                    loop.close()
                    raise
            return self._loop

    @staticmethod
    def _serve_loop(loop):
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            async def cleanup():
                pending = [task for task in asyncio.all_tasks(loop) if task is not asyncio.current_task()]
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.wait(pending, timeout=1)
                await loop.shutdown_asyncgens()
            try:
                loop.run_until_complete(cleanup())
            finally:
                loop.close()

    def _check_stop_thread(self):
        if self._thread is threading.current_thread():
            raise LinkError('Encerramento deve ser solicitado fora do loop Remote Play.')

    def _stop_loop(self):
        with self._loop_lock:
            loop, thread = self._loop, self._thread
            if loop is None:
                return
            self._check_stop_thread()
            self._loop_stopping = True
            if not loop.is_closed():
                loop.call_soon_threadsafe(loop.stop)
        # Join never holds the state lock: callbacks on this loop must not wait for it.
        if thread is not None:
            thread.join(timeout=3)
            if thread.is_alive():
                raise LinkError('Encerramento do loop Remote Play não confirmado.')
        with self._loop_lock:
            if self._loop is loop and self._thread is thread:
                self._loop = self._thread = None
                self._loop_stopping = False

    def _run(self, coro, timeout: float):
        try:
            with self._loop_lock:
                future = asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())
        except BaseException:
            coro.close()
            raise
        return future.result(timeout)

    @property
    def available(self) -> bool:
        try:
            _rp()
            return True
        except LinkError:
            return False

    @property
    def unavailable_reason(self) -> str:
        try:
            _rp()
            return ''
        except LinkError as e:
            return str(e)

    def _device(self, host: str):
        RPDevice, _, _ = _rp()
        if not host:
            raise LinkError('IP do console não informado (cadastro do console no painel).')
        dev = RPDevice(host)
        if not dev.get_status():
            raise LinkError(f'O console não respondeu em {host} (desligado, fora da rede ou IP errado).')
        return dev

    def _selected_lan_user(self, t, profiles, *, for_registration=False) -> str | None:
        if getattr(t, 'route', '') != 'lan' or not getattr(t, 'psn_account_id', ''):
            return None
        from remoteplay.psn.accounts import DEFAULT_PATH, shared_store
        try:
            record = shared_store(DEFAULT_PATH).get(t.psn_account_id)
        except (OSError, ValueError, RuntimeError):
            raise LinkError('Não foi possível ler a conta PSN escolhida no agente. Vincule a conta novamente.') from None
        if record is None:
            raise LinkError('Conta PSN escolhida não encontrada no agente. Vincule a conta novamente; nenhuma outra conta foi usada.')
        if record.get('status') != 'linked':
            raise LinkError('Conta PSN escolhida não está vinculada no agente. Vincule a conta novamente.')
        try:
            wanted = identity.account_id(record.get('account_id'), encoded=True)
            matches = [user for user in profiles.users if identity.account_id(user.id, encoded=True) == wanted]
        except identity.IdentityError:
            raise LinkError('Identificação local da conta PSN inválida. Vincule a conta novamente.') from None
        if not matches and for_registration:
            # O vínculo pelo painel grava no cofre; o perfil LAN nasce no primeiro pareamento.
            # Copiar somente identidade, nunca credenciais OAuth, para remoteplay_profiles.json.
            import re
            from pyremoteplay.profile import UserProfile
            online_id = record.get('online_id')
            if not isinstance(online_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', online_id) or online_id in profiles.usernames:
                raise LinkError('Online ID da conta PSN escolhida ausente ou conflitante no agente. Vincule a conta novamente.')
            profiles.update_user(UserProfile(online_id, {'id': record['account_id'], 'hosts': {}}))
            return online_id
        if len(matches) != 1:
            raise LinkError('Perfil da conta PSN escolhida não encontrado ou ambíguo no agente. Faça o login local dessa conta; nenhuma outra conta foi usada.')
        return matches[0].name

    def _user_for(self, dev, t, profiles) -> str | None:
        if identity.enabled(t):
            identity.check_mac(t, dev.mac_address)
            return identity.select_user(t, profiles).name
        users = profiles.get_users(dev.mac_address)
        selected = self._selected_lan_user(t, profiles)
        if selected:
            if selected not in users:
                raise LinkError(f'Conta PSN "{selected}" ainda não registrada neste console. Faça o pareamento com a mesma conta logada no console.')
            return selected
        if t.psn_user and t.psn_user in users:
            return t.psn_user
        return users[0] if users else None

    # ------------------------------------------------------------ registro
    @identity.guarded
    def registered(self, t) -> bool | None:
        try:
            dev = self._device(t.host)
            return bool(self._user_for(dev, t, load_profiles()))
        except LinkError:
            if getattr(t, 'route', '') == 'lan' and getattr(t, 'psn_account_id', ''):
                raise
            return None

    @identity.guarded
    def regist_key(self, t) -> str:
        """Chave de registro salva no pareamento (texto hex), para acordar o console pelo agente."""
        if identity.enabled(t):
            try:
                user = identity.select_user(t, load_profiles())
                mac = identity.device_id(t.approved_mac)
                host = next(host for host in user.hosts if identity.device_id(host.name) == mac)
                raw = bytes.fromhex(host.data['RegistKey']).rstrip(b'\0')
                key = raw.decode('ascii')
                if not key or len(key) > 16 or any(ch not in '0123456789abcdefABCDEF' for ch in key):
                    identity.reject('chave da conta esperada inválida')
                return key
            except identity.IdentityError:
                raise
            except Exception:
                identity.reject('registro ou chave da conta esperada indisponível')
        try:
            profiles = load_profiles()
            selected = self._selected_lan_user(t, profiles)
            users = [profiles.get_user_profile(selected)] if selected else profiles.users
            hosts = [host for user in users for host in user.hosts]
            normalize_mac = lambda value: value.replace(':', '').replace('-', '').upper()
            mac = normalize_mac(t.mac) if t.mac else ''
            if not mac and len({normalize_mac(host.name) for host in hosts}) > 1:
                raise LinkError('MAC do console ausente e mais de um console registrado. Não é seguro escolher a chave de registro; confira a descoberta de rede ou informe o MAC do alvo.')
            for host in hosts:
                if mac and normalize_mac(host.name) != mac:
                    continue
                key = bytes.fromhex(host.data['RegistKey']).decode(errors='ignore').rstrip('\x00')
                if key:
                    return key
            if selected:
                raise LinkError(f'Chave de registro da conta PSN "{selected}" ausente neste console. Faça o pareamento com a mesma conta logada no console.')
            if hosts:
                raise LinkError('Chave de registro ausente neste console. Confira o MAC e o registro local do alvo; nenhuma chave de outro console foi usada.')
        except LinkError:
            raise
        except Exception:
            raise LinkError('Registro local inválido. Faça o pareamento novamente.') from None
        return t.regist_key

    def pair(self, t, pin: str):
        if identity.enabled(t):
            return self._pair_protected(t, pin)
        pin = (pin or '').strip()
        if not pin:                                   # sem PIN: só confere se o console já está registrado
            try:
                dev = self._device(t.host)
                profiles = load_profiles()
                user = self._user_for(dev, t, profiles)
            except LinkError as e:
                return False, str(e)
            if user:
                return True, f'Console {dev.host_name or t.host} já registrado neste agente (conta PSN "{user}"). Mantenha essa mesma conta logada no console.'
            return False, ('Console ainda não registrado neste agente. Informe o PIN de 8 dígitos exibido no console '
                           '(Configurações → Configurações da Conexão de Uso Remoto → Adicionar Dispositivo).')
        if not (pin.isdigit() and len(pin) == 8):
            return False, 'Informe o PIN de 8 dígitos exibido no console (Configurações → Configurações da Conexão de Uso Remoto → Adicionar Dispositivo).'
        try:
            profiles = load_profiles()
            selected = self._selected_lan_user(t, profiles, for_registration=True)
        except LinkError as e:
            return False, str(e)
        if not profiles.usernames:
            return False, ('Nenhuma conta PSN vinculada ao agente. No PC do agente rode: '
                           'python -m consoleagent --psn-login (uma vez) e tente de novo.')
        user = selected or (t.psn_user if t.psn_user in profiles.usernames else profiles.usernames[0])
        try:
            dev = self._device(t.host)
        except LinkError as e:
            return False, str(e)
        if not dev.is_on:
            return False, 'O console precisa estar LIGADO (fora do modo de repouso) para o registro.'
        result = dev.register(user, pin, timeout=5.0, profiles=profiles, save=True)
        if not result:
            return False, f'O console recusou o registro com a conta PSN "{user}" (PIN errado/expirado). Confira se essa mesma conta está logada no console.'
        return True, f'Console {dev.host_name or t.host} registrado para a conta PSN "{user}". Mantenha essa mesma conta logada no console.'

    @identity.guarded
    def _pair_protected(self, t, pin):
        try:
            identity.expected(t)
            profiles = load_profiles()
            user = identity.select_user(t, profiles, registered=False)
            dev = self._device(t.host)
            identity.check_mac(t, dev.mac_address)
            pin = (pin or '').strip()
            if not pin:
                self._user_for(dev, t, profiles)
                return True, 'Registro da conta e aparelho esperados conferido.'
            if not (pin.isascii() and pin.isdigit() and len(pin) == 8):
                return False, 'Informe o PIN de 8 dígitos do console de QA.'
            if not dev.is_on:
                return False, 'O console de QA precisa estar ligado para o registro.'
            if not dev.register(user.name, pin, timeout=5.0, profiles=profiles, save=True):
                return False, 'O console de QA recusou o registro.'
            self._user_for(dev, t, profiles)
            return True, 'Registro da conta e aparelho esperados conferido.'
        except Exception:
            return False, 'Verificação de identidade: pareamento recusado; confira a associação de QA.'

    # ------------------------------------------------------------ sessão
    @identity.guarded
    def start(self, t, sleep=time.sleep) -> None:
        if identity.enabled(t):
            identity.expected(t)
        _, _, AVReceiver = _rp()
        self.stop()
        self.ps5_lifecycle_enabled = getattr(t, 'ps5_lifecycle_enabled', False) is True
        profiles = load_profiles()
        dev = self._device(t.host)
        if not dev.is_on:
            raise LinkError('O console está em repouso: precisa ser acordado antes de conectar.')
        user = self._user_for(dev, t, profiles)
        if not user:
            raise LinkError(f'Console {dev.host_name or t.host} não registrado neste agente: use "Pareamento" no painel com o PIN do console.')
        self.receiver = _make_receiver(AVReceiver, self._passthrough, native_ctr=self._native_ctr, diagnostics=self.video_diagnostics, fec_enabled=self._fec_enabled, on_video_loss=lambda receiver: self._request_idr(receiver, loss=True), output_blocked=getattr(self, '_video_output_blocked', False))
        if getattr(self, 'ps5_congestion_feedback', False) is True:
            self.receiver.ps5_congestion_feedback = True
        self._configure_receiver_socket()
        res = {'720p': '720p', '1080p': '1080p', '540p': '540p', '360p': '360p'}.get(str(t.resolution or '720p').lower(), '720p')
        if res == '1080p' and (dev.host_type or '').upper() == 'PS4':
            res = '720p'                                # PS4 comum não transmite 1080p no Remote Play
        session = dev.create_session(user, profiles=profiles, loop=self._ensure_loop(), receiver=self.receiver,
                                     resolution=res, fps=int(t.fps or 30) if int(t.fps or 30) in (30, 60) else 30,
                                     codec='hevc' if str(t.codec or '').lower() in ('h265', 'hevc') and (dev.host_type or '') == 'PS5' else 'h264')
        if session is None:
            raise LinkError('Não foi possível criar a sessão Remote Play (perfil de usuário inválido).')
        self.device = dev
        if not self._run(dev.connect(), self.SESSION_TIMEOUT):
            reason = getattr(session, 'error', '') or 'sem detalhes.'
            self.stop()
            _raise_refusal('O console recusou a conexão: ', reason, getattr(t, 'platform', None))
        if not self._run(dev.async_wait_for_session(self.SESSION_TIMEOUT), self.SESSION_TIMEOUT + 5):
            reason = getattr(session, 'error', '') or 'sem detalhes.'
            self.stop()                                  # não deixar meia sessão aberta no console
            _raise_refusal('A sessão não ficou pronta no prazo: ', reason, getattr(t, 'platform', None))
        dev.controller.start()
        self.error = ''
        self._connection_error = ''

    def _configure_receiver_socket(self):
        # Optional capability: absent/restricted receivers keep the legacy path.
        if getattr(self.receiver, 'socket_rcvbuf_bytes', None) is not None:
            self.receiver.socket_rcvbuf_bytes = getattr(self, 'socket_rcvbuf_bytes', 0)
        if getattr(self.receiver, 'peer_queue_size', None) is not None:
            self.receiver.peer_queue_size = getattr(self, 'peer_queue_size', 0)

    @property
    def last_video_at(self) -> float:
        return self.receiver.last_video_at if self.receiver else 0.0

    STALE_SECONDS = 10.0          # sem quadro novo por mais que isso = conexão morta (ex.: console entrou em repouso)
    CONTROL_VIDEO_MAX_AGE = 2.0   # automação exige vídeo recente antes de reconhecer ou navegar

    @property
    def running(self) -> bool:
        d = self.device
        if self._connection_error:
            return False
        if not (d and d.session and d.connected and not d.session.is_stopped):
            return False
        rec = self.receiver
        if rec is None:
            return False
        # A biblioteca nem sempre percebe que o console sumiu (repouso, queda de rede): o PS4 manda quadros sem parar
        # enquanto transmite, então ficar sem quadro novo é sinal confiável de conexão morta.
        last = rec.last_video_at or rec.created_at
        if time.monotonic() - last > (self.STALE_SECONDS if rec.last_video_at else self.SESSION_TIMEOUT):
            self._connection_error = 'O console parou de enviar imagem (repouso, desligado ou rede caiu).'
            self.error = self._connection_error
            log.warning('Remote Play: %s', self.error)
            return False
        return True

    def stop(self) -> None:
        self._check_stop_thread()
        d = self.device
        if d is not None:
            try:
                # No laço da própria sessão (os sockets são dele) e com uma pausa curta para o aviso de
                # desconexão chegar ao console antes de fechar: sem isso o PS4 mantém a sessão presa.
                self._run(_shutdown_device(d), 5)
            except Exception as e:
                raise LinkError('Encerramento da conexão direta anterior não confirmado.') from e
            self.device = None
        if self.receiver is not None:
            try:
                self.receiver.close()
            except Exception:
                pass
            self.receiver = None
        self._stop_loop()

    def standby(self) -> bool:
        """PS5 LAN: exige resposta de repouso do mesmo aparelho, nunca só desconexão."""
        dev = self.device
        if (self.ps5_lifecycle_enabled is not True or dev is None
                or dev.host_type != 'PS5' or dev.session is None):
            return False
        expected = str(dev.mac_address or '').replace(':', '').replace('-', '').upper()
        if not expected:
            return False
        async def request_and_observe():
            async with asyncio.timeout(5):
                await dev.session.async_standby()
                for attempt in range(3):
                    status = await dev.async_get_status()
                    mac = str(status.get('host-id') or '').replace(':', '').replace('-', '').upper()
                    if status.get('status-code') == 620 and mac == expected:
                        return True
                    if attempt < 2:
                        await asyncio.sleep(.2)
                return False
        try:
            return bool(self._run(request_and_observe(), 6))
        except Exception:
            log.warning('Repouso PS5 LAN não confirmado.')
            return False

    # ------------------------------------------------------------ mídia
    def encoded_video_track(self, fallback_track):
        receiver = self.receiver
        session = getattr(receiver, '_session', None)
        if receiver is None or receiver.encoded is None or getattr(session, 'codec', None) != 'h264':
            from remoteplay.media.encoded_h264 import log_repasse
            cause = 'sem_buffer' if receiver is None or receiver.encoded is None else 'codec_origem'
            codec = getattr(session, 'codec', None)
            codec_label = codec if codec in ('h264', 'hevc', 'h265') else 'ausente' if codec is None else 'outro'
            log_repasse(fallback_track, cause, 'codec_origem=%s acao=trilha_nao_criada', codec_label)
            return None

        if not hasattr(receiver, 'idr_limiter'):
            receiver.idr_limiter = _IdrLimiter()

        def request_idr():
            return self._request_idr(receiver, report=lambda result: track.record_idr_request(result))

        track = receiver.encoded.make_track(request_idr, fallback_track)
        return track

    def _request_idr(self, receiver, *, loss=False, report=None):
        diagnostics = self.video_diagnostics
        def count(name):
            if diagnostics is not None:
                diagnostics.increment('idr_' + name)
        if loss:
            count('loss_notifications')
            if not self._idr_on_loss_enabled:
                count('disabled')
                return 'ignorado'
        session = getattr(receiver, '_session', None)
        loop = self._loop
        if session is None or loop is None or not loop.is_running():
            count('inactive')
            return 'ignorado'
        # Admission is synchronous: a burst from the AV thread queues at most one send.
        if not receiver.idr_limiter.queue(time.monotonic(), loss):
            count('limited')
            return 'ignorado'

        def send():
            receiver.idr_limiter.dispatched(time.monotonic())
            result = 'ignorado'
            if (self.receiver is receiver and getattr(receiver, '_session', None) is session
                    and not session.is_stopped and session.stream):
                from remoteplay.media.idr import send_idr_request
                try:
                    send_idr_request(session.stream)
                    result = 'enviado'
                except Exception:
                    result = 'erro'
            count(result)
            if report is not None:
                report(result)
        try:
            loop.call_soon_threadsafe(send)
        except RuntimeError:
            receiver.idr_limiter.dispatched(time.monotonic())
            count('inactive')
            return 'ignorado'
        return 'agendado'

    def set_video_output_blocked(self, blocked):
        self._video_output_blocked = blocked
        receiver = self.receiver
        if receiver is not None:
            receiver.set_video_output_blocked(blocked)

    def video_frame(self):
        return self.receiver.latest_video if self.receiver else None

    def frame(self) -> media.Frame:
        if self.device is not None:
            try:
                self.check_connection(automation=False)
            except LinkError as error:
                return media.Frame(False, str(error))
        # Legacy receivers expose only latest_video. An explicit diagnostic
        # None still means unavailable and must never fall back to output.
        receiver = self.receiver
        f = getattr(receiver, 'diagnostic_video', getattr(receiver, 'latest_video', None))
        if f is None:
            return media.Frame(False, 'Nenhum quadro de vídeo recebido do console ainda.')
        return media.frame_from_luma(_luma(f), (f.width, f.height))

    def audio_track(self):
        return make_receiver_audio_track(self) if self.receiver else None

    def audio_peak(self, seconds: float = 1.5):
        if not self.receiver:
            return None, 'Console não conectado.'
        peak, end = 0.0, time.monotonic() + seconds
        seen = 0
        while time.monotonic() < end:
            for fr in self.receiver.audio_snapshot():
                seen += 1
                arr = fr.to_ndarray()
                if arr.size:
                    peak = max(peak, float(abs(arr).max()) / 32768.0)
            time.sleep(0.1)
        if not seen:
            return 0.0, 'O console ainda não enviou áudio.'
        peak = round(peak, 3)
        return peak, ('Áudio presente' if peak > 0.001 else 'Silêncio') + f' (pico {peak}).'

    def new_pad(self):
        if not self.device:
            raise GamepadUnavailable('Console não conectado: o controle só existe durante a sessão Remote Play.')
        return DirectPad(self.device.controller, self.check_connection,
                         lambda: self.check_connection(automation=False),
                         robust_controls=getattr(self, 'controls_robust_enabled', False))

    def check_connection(self, *, automation=True):
        """A short video pause blocks automation without retiring the player's session."""
        if not self.running:
            raise LinkError('Queda de conexão Remote Play: transporte ou vídeo indisponível; reconecte o console.')
        if automation and (not self.last_video_at
                           or time.monotonic() - self.last_video_at > self.CONTROL_VIDEO_MAX_AGE):
            raise LinkError('Vídeo Remote Play sem quadro recente; automação interrompida até a imagem voltar.')

    def log_tail(self) -> str:
        s = self.device.session if self.device else None
        return (getattr(s, 'error', '') or self.error or '')[:600]


def _luma(frame):
    """Plano de brilho (Y) de um quadro yuv420p, ou cinza de um RGB."""
    arr = frame.to_ndarray()
    if frame.format.name.startswith('yuv'):
        return arr[: frame.height]
    import numpy as np
    return np.asarray(arr, dtype='float32').mean(axis=2)


class PsnLink(DirectLink):
    """Sessão PS4 pela PSN com sockets próprios, mantidos até desconectar."""

    path = 'Remote Play do PS4 pela PSN'

    def __init__(self, *, experimental_h264_passthrough=False, native_ctr=False, ps5_psn_native_enabled=False,
                 ps5_psn_1080p_enabled=False, video_diagnostics_enabled=False, ps5_psn_720p_high_enabled=False, fec_enabled=True, idr_on_loss_enabled=True,
                 ps5_psn_fps60_enabled=False):
        super().__init__(experimental_h264_passthrough=experimental_h264_passthrough, native_ctr=native_ctr,
                         video_diagnostics_enabled=video_diagnostics_enabled, fec_enabled=fec_enabled,
                         idr_on_loss_enabled=idr_on_loss_enabled)
        self._ps5_fps60 = ps5_psn_fps60_enabled is True
        self._ps5_enabled = ps5_psn_native_enabled is True
        self._ps5_1080p = ps5_psn_1080p_enabled is True
        self._ps5_720p_high = ps5_psn_720p_high_enabled is True
        self._video_platform = None
        self._connection = None
        self._session = None
        self._controller = None
        self._opening = None
        self._opening_future = None
        self._attempt: int | None = None
        self.preparation_progress = None
        self._connect_deadline = None
        from remoteplay.psn.close_trace import CloseTrace
        self._close_trace = CloseTrace()

    def set_connect_deadline(self, deadline):
        self._connect_deadline = deadline

    def _open_timeout(self, platform):
        if platform != 'PS4':
            return 70
        # Reserva os mesmos 8 s de stop() para fechar antes do teto do job.
        remaining = (self._connect_deadline - time.monotonic() - 8
                     if self._connect_deadline is not None else 90)
        if remaining <= 0:
            error = LinkError('Prazo total de conexão PSN esgotado.')
            error.retryable = False
            raise error
        return min(90, remaining)

    def set_attempt(self, attempt: int | None) -> None:
        self._attempt = attempt if type(attempt) is int and attempt > 0 else None

    @property
    def video_max_width(self):
        return 1920 if self._ps5_1080p and self._video_platform == 'PS5' else 0

    @identity.guarded
    def start(self, t, sleep=time.sleep):
        if t.platform == 'PS5' and not self._ps5_enabled:
            raise LinkError('Protótipo PS5 PSN desabilitado na configuração local.')
        if t.platform == 'PS5':
            from remoteplay.psn.native import validate_target
            try:
                validate_target(t)
            except ValueError as exc:
                raise LinkError(str(exc)) from None
        self.stop()
        if identity.enabled(t):
            identity.expected(t)
            identity.device_id(t.approved_mac)
            identity.device_id(t.approved_duid, 'duid')
        if t.platform not in ('PS4', 'PS5') or not t.psn_account_id:
            raise LinkError('Selecione uma conta PSN vinculada para este PS4.')
        _, _, AVReceiver = _rp()
        self.receiver = _make_receiver(AVReceiver, self._passthrough, native_ctr=self._native_ctr, diagnostics=self.video_diagnostics, fec_enabled=self._fec_enabled, on_video_loss=lambda receiver: self._request_idr(receiver, loss=True), output_blocked=getattr(self, '_video_output_blocked', False))
        if self.receiver is not None:
            self.receiver.n8_passthrough_lab_enabled = getattr(self, 'n8_passthrough_lab_enabled', False) is True
        self.error = ''
        self._connection_error = ''
        try:
            from concurrent.futures import TimeoutError as FutureTimeout
            if getattr(self, 'ps5_congestion_feedback', False) is True:
                self.receiver.ps5_congestion_feedback = True
            self._configure_receiver_socket()
            future = self._opening_future = asyncio.run_coroutine_threadsafe(self._open_owned(t), self._ensure_loop())
            # Guarda síncrona acompanha o timeout do loop e sua limpeza.
            deadline = time.monotonic() + self._open_timeout(t.platform) + (8 if t.platform == 'PS4' else 10)
            try:
                while True:
                    sleep(0)  # ponto cooperativo fornecido pelo runtime
                    try:
                        future.result(timeout=min(.2, max(.001, deadline - time.monotonic())))
                        self._opening_future = None
                        break
                    except FutureTimeout:
                        if future.done() or time.monotonic() >= deadline:
                            raise LinkError('A conexão com o PS4 pela PSN expirou.')
            except BaseException:
                self.stop()  # só retorna após o contexto remoto terminar
                raise
        except identity.IdentityError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            self.stop()
            if identity.enabled(t):
                identity.transport_failure(exc)
            message = ((_safe_psn_network_message(exc) or 'Falha no protótipo PS5 PSN; consulte a etapa da bancada.')
                       if t.platform == 'PS5' else str(exc) or 'A conexão com o PS4 pela PSN expirou.')
            error = LinkError(message)
            # Conta desativada/expirada não melhora com nova tentativa: o admin precisa agir.
            error.retryable = getattr(exc, 'retryable', not isinstance(exc, ValueError))
            _copy_psn_diagnostics(exc, error)
            if error.all_symmetric:
                error.retryable = False  # todas as redes simétricas: repetir só gasta tempo
            raise error from exc

    async def _open_owned(self, target):
        self._opening = asyncio.current_task()
        try:
            await self._connect_remote(target)
        finally:
            self._opening = None

    @identity.guarded
    async def _connect_remote(self, target):
        import httpx
        from pyremoteplay.controller import Controller
        from remoteplay.psn import close_trace
        from remoteplay.psn.accounts import DEFAULT_PATH, shared_store
        from remoteplay.psn.connection import open_ps4_connection, reserve_ps4_account
        from remoteplay.psn.media import stream_options
        from remoteplay.psn.oauth import request_token

        ps5 = target.platform == 'PS5'
        self._video_platform = target.platform
        if ps5:
            from remoteplay.psn.native import validate_target
            if not self._ps5_enabled:
                raise LinkError('Protótipo PS5 PSN desabilitado na configuração local.')
            validate_target(target)
        options = stream_options(target.resolution, target.fps, getattr(target, 'bitrate_kbps', 0))
        if identity.enabled(target):
            identity.expected(target)
            store = shared_store(DEFAULT_PATH)
            record = store.get(target.psn_account_id)
            if record is None or identity.account_id(record.get('account_id'), encoded=True) != identity.expected(target):
                identity.reject('conta do registro PSN ausente ou divergente')
            options['identity_target'] = target
        ready = asyncio.Event()
        preparation_progress = self.preparation_progress

        def progress(stage, message, identifier=None):
            self.error = message
            if preparation_progress is not None:
                preparation_progress(stage)

        async def run():
            # Contexto da própria tarefa: o fechamento informa em qual etapa está.
            close_trace.current.set(self._close_trace)
            try:
                if ps5:
                    from remoteplay.psn.native import open_authorized_connection
                    async with httpx.AsyncClient(follow_redirects=False) as client:
                        async with open_authorized_connection(client, shared_store(DEFAULT_PATH), target,
                                                               self.receiver, progress, enabled=self._ps5_enabled,
                                                               ps5_1080p=self._ps5_1080p,
                                                               ps5_720p_high=self._ps5_720p_high,
                                                               ps5_fps60=self._ps5_fps60) as session:
                            self._session = session
                            self._controller = Controller(session)
                            self._controller.start()
                            self.error = ''
                            ready.set()
                            await session.stop_event.wait()
                            _log_remoteplay_drop(session, self._attempt)
                    return
                with reserve_ps4_account(target.psn_account_id):
                    async with httpx.AsyncClient(follow_redirects=False) as client:
                        token = await shared_store(DEFAULT_PATH).access_token(
                            target.psn_account_id, lambda refresh: request_token(client, refresh_token=refresh),
                        )
                        async with open_ps4_connection(
                            client, token, self.receiver, progress, **options,
                        ) as session:
                            self._session = session
                            self._controller = Controller(session)
                            self._controller.start()
                            self.error = ''
                            ready.set()
                            await session.stop_event.wait()
                            _log_remoteplay_drop(session, self._attempt)
            except identity.IdentityError:
                raise
            except Exception as exc:
                if identity.enabled(target):
                    identity.transport_failure(exc)
                raise
            finally:
                if self._controller is not None:
                    self._close_trace.enter('controle_virtual')
                    self._controller.stop()
                    self._close_trace.finish()
                self._controller = self._session = None

        open_timeout = self._open_timeout(target.platform)
        attempt = self._attempt
        self._connection = asyncio.create_task(run())
        self._connection.add_done_callback(
            (lambda task, attempt=attempt: _log_psn_end_safe(task, attempt=attempt)) if ps5 else _log_psn_end
        )
        waiting = asyncio.create_task(ready.wait())
        try:
            async with asyncio.timeout(open_timeout):
                done, _ = await asyncio.wait((waiting, self._connection), return_when=asyncio.FIRST_COMPLETED)
                if self._connection in done:
                    await self._connection
                    raise LinkError('A mídia do PS4 encerrou durante a conexão.')
        except BaseException:
            await self._stop_remote()
            raise
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    async def _stop_remote(self):
        opening = self._opening
        if opening is not None and opening is not asyncio.current_task():
            opening.cancel()
            await asyncio.gather(opening, return_exceptions=True)
        connection = self._connection
        if connection is not None:
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)
            if self._connection is connection:
                self._connection = None

    @property
    def running(self):
        if self._connection_error:
            return False
        if not self._session or not self.receiver:
            return False
        if (self._session.is_stopped or (self._connection is not None and self._connection.done())
                or time.monotonic() - self.receiver.last_video_at > self.STALE_SECONDS):
            self._connection_error = 'Queda de conexão Remote Play: transporte ou vídeo PSN indisponível.'
            self.error = self._connection_error
            return False
        return True

    def frame(self) -> media.Frame:
        try:
            self.check_connection(automation=False)
        except LinkError as error:
            return media.Frame(False, str(error))
        return super().frame()

    def stop(self):
        self._check_stop_thread()
        if self._connection is not None or self._opening_future is not None or self._opening is not None:
            started = time.monotonic()
            try:
                self._run(self._stop_remote(), 8)
            except Exception as e:
                step = self._close_trace.pending()[0]
                self._close_trace.report_stuck(int((time.monotonic() - started) * 1000), e)
                # Conservar a referência: uma nova conexão só pode abrir após confirmar o fechamento.
                error = LinkError('Encerramento da conexão PSN anterior não confirmado.')
                error.stuck_step = step or 'desconhecida'
                raise error from e
            self._opening_future = None
        if self.receiver is not None:
            self.receiver.close()
            self.receiver = None
        self._stop_loop()

    def standby(self) -> bool:
        """Pede repouso ao PS4 pelo canal de controle PSN. A conexão é encerrada logo depois por quem chamou."""
        control = getattr(self._session, 'ps4_control', None)
        if control is None:
            return False
        try:
            return bool(self._run(control.standby(), 5))
        except Exception as e:
            log.warning('Remote Play PSN: pedido de repouso falhou (%s)', e.__class__.__name__)
            return False

    def new_pad(self):
        if self._controller is None:
            raise GamepadUnavailable('Conecte ao PS4 pela PSN antes de usar o controle.')
        return DirectPad(self._controller, self.check_connection,
                         lambda: self.check_connection(automation=False),
                         robust_controls=getattr(self, 'controls_robust_enabled', False))


async def _shutdown_device(dev) -> None:
    executor = getattr(getattr(dev, 'session', None), '_thread_executor', None)
    try:
        dev.controller.stop()
    finally:
        dev.disconnect()
        if executor is not None:
            # Let queued writes finish on the session loop before disposing the receiver.
            await asyncio.to_thread(executor.shutdown, wait=True)
        await asyncio.sleep(0.3)


def _safe_int(value) -> int:
    return value if type(value) is int and value >= 0 else 0


def _copy_psn_diagnostics(src: BaseException, dst: LinkError) -> None:
    from remoteplay.psn.connection import PsnAccountBusy
    code = getattr(src, 'console_code', None) or getattr(getattr(src, '__cause__', None), 'console_code', None)
    dst.console_code = connection_errors.busy_code(code)
    dst.psn_account_busy = isinstance(src, PsnAccountBusy) or getattr(src, 'psn_account_busy', False) is True
    from remoteplay.psn.negotiation import REASONS, STAGE_LABELS
    stage = getattr(src, 'stage', None)
    reason = getattr(src, 'reason', None)
    dst.stage = stage if stage in STAGE_LABELS else None
    dst.reason = reason if reason in REASONS else None
    dst.http_status = _safe_int(getattr(src, 'http_status', 0))
    dst.all_symmetric = getattr(src, 'all_symmetric', False) is True and dst.reason == 'symmetric_nat'
    dst.members = _safe_int(getattr(src, 'members', 0))
    dst.ignored_platform = _safe_int(getattr(src, 'ignored_platform', 0))
    dst.ignored_duid = _safe_int(getattr(src, 'ignored_duid', 0))
    from remoteplay.psn.push_tls import safe_certificate_fields
    dst.tls_hostname, dst.tls_verify_code, dst.tls_verify_message = safe_certificate_fields(
        getattr(src, 'tls_hostname', None), getattr(src, 'tls_verify_code', None))


def _safe_psn_network_message(error):
    from remoteplay.psn.connection import PsnAccountBusy
    if isinstance(error, PsnAccountBusy) or getattr(error, 'psn_account_busy', False) is True:
        return str(PsnAccountBusy())
    from remoteplay.psn.play_session import RemotePlayRefusal, RemotePlaySessionError
    # A limpeza PSN pode embrulhar a recusa; o texto dela é fixo e sem dados da conta.
    for candidate in (error, getattr(error, '__cause__', None)):
        if isinstance(candidate, RemotePlayRefusal):
            return str(candidate)
    if any(isinstance(candidate, RemotePlaySessionError) for candidate in (error, getattr(error, '__cause__', None))):
        return 'Falha na conexão Remote Play pela PSN.'
    from remoteplay.remote.holepunch import PunchFailed
    stage, reason = getattr(error, 'stage', None), getattr(error, 'reason', None)
    if stage in ('control_udp', 'media_udp') and reason in ('udp_blocked', 'symmetric_nat', 'invalid_candidates'):
        return PunchFailed(stage=stage, reason=reason,
                           all_symmetric=getattr(error, 'all_symmetric', False)).safe_message
    if reason == 'stun_timeout':
        return 'Nenhuma rede respondeu ao STUN. Verifique bloqueio UDP e firewall Windows no perfil ativo Private/Public.'
    return None


def _log_psn_end_safe(task, *, attempt=None):
    if not task.cancelled() and task.exception() is not None:
        # Só rótulos fechados e nomes de classe: a mensagem pode carregar dados da conta ou da rede.
        from remoteplay.psn.negotiation import REASONS, STAGE_LABELS
        error = task.exception()
        stage = getattr(error, 'stage', None)
        reason = getattr(error, 'reason', None)
        attempt_value = attempt if type(attempt) is int and attempt > 0 else getattr(error, 'attempt', None)
        cause = error.__cause__
        log.warning(
            'Protótipo PS5 PSN: conexão encerrada (%s) tentativa=%s etapa=%s motivo=%s '
            'http_status=%s members=%s ignored_platform=%s ignored_duid=%s causa=%s.',
            type(error).__name__,
            attempt_value if type(attempt_value) is int and attempt_value > 0 else '-',
            stage if stage in STAGE_LABELS else '-',
            reason if reason in REASONS else '-',
            _safe_int(getattr(error, 'http_status', 0)),
            _safe_int(getattr(error, 'members', 0)),
            _safe_int(getattr(error, 'ignored_platform', 0)),
            _safe_int(getattr(error, 'ignored_duid', 0)),
            type(cause).__name__ if cause else '-',
        )
        if stage == 'push_connect':
            from remoteplay.psn.push_tls import safe_certificate_fields
            host, code, message = safe_certificate_fields(
                getattr(error, 'tls_hostname', None), getattr(error, 'tls_verify_code', None))
            if code:
                log.warning('PSN PUSH TLS: hostname=%s verify_code=%s verify_message=%s', host, code, message)
        diagnostic = _safe_psn_network_message(error)
        if diagnostic:
            log.warning('PSN: %s', diagnostic)


_BUSY_REASONS = (
    'Another Remote Play session is connected to host',
    'Remote Play busy on host; previous session not released',
)

_REFUSALS = {
    'Another Remote Play session is connected to host':
        'o {console} já tem outra sessão de Uso Remoto aberta (celular, PC ou uma sessão anterior que não foi encerrada). '
        'Feche o outro aparelho; se não houver nenhum, aguarde 1 a 2 minutos ou reinicie o {console}.',
    'Remote Play busy on host; previous session not released':
        'o {console} ainda não liberou a sessão de Uso Remoto anterior. Aguarde 1 a 2 minutos; se continuar, reinicie o {console}.',
    'RP Crashed on Host; Host needs restart': 'o Uso Remoto travou no {console}. Reinicie o console.',
}


def _raise_refusal(prefix: str, reason: str, platform: str | None = None) -> None:
    err = LinkError(prefix + _explain_refusal(reason, platform))
    err.console_code = connection_errors.busy_code(reason)
    if reason in _BUSY_REASONS:
        err.busy_session = True
    raise err


def _platform_label(platform: str | None) -> str:
    value = str(platform or '').strip().upper()
    return value if value in ('PS4', 'PS5') else 'console'


def _explain_refusal(reason: str, platform: str | None = None) -> str:
    template = _REFUSALS.get(reason)
    if template is not None:
        explained = template.format(console=_platform_label(platform))
        return f'{explained} ({reason})' if reason and reason not in explained else explained
    return connection_errors.enrich_message(reason)


def _log_psn_end(task: asyncio.Task) -> None:
    """A conexão PSN roda em segundo plano: registra por que ela terminou (sem isso o erro some em silêncio)."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.warning('Remote Play PSN: conexão encerrada: %s: %s', exc.__class__.__name__, exc)


def _audio_duration(frame):
    return getattr(frame, 'samples', 960) / (getattr(frame, 'sample_rate', 48000) or 48000)


def _slice_audio(frame, start, stop):
    """Recorta só a cópia de reprodução; o diagnóstico mantém o frame original."""
    import av
    import numpy as np

    channels = len(frame.layout.channels)
    data = frame.to_ndarray()
    data = data[:, start:stop] if frame.format.is_planar else data[:, start * channels:stop * channels]
    result = av.AudioFrame.from_ndarray(np.ascontiguousarray(data), format=frame.format.name,
                                       layout=frame.layout.name)
    result.sample_rate = frame.sample_rate
    return result


def _make_receiver(AVReceiver, passthrough=False, *, native_ctr=False, diagnostics=None, fec_enabled=True, on_video_loss=None, output_blocked=False):
    class FrameReceiver(AVReceiver):
        """Guarda o último quadro de vídeo (yuv420p, pronto para o WebRTC) e os quadros de áudio recentes."""

        def __init__(self):
            super().__init__()
            from remoteplay.media.encoded_h264 import EncodedH264Buffer
            self.encoded = EncodedH264Buffer() if passthrough else None
            self.native_ctr = native_ctr
            self.fec_enabled = fec_enabled
            self.socket_rcvbuf_bytes = 0
            self.peer_queue_size = 0
            self.video_diagnostics = diagnostics
            self.video_diagnostics_enabled = diagnostics is not None
            self._diagnostics_warning_logged = False
            self.video_format = 'yuv420p'
            from .media_telemetry import trace_enabled
            self._observe_video = trace_enabled() or diagnostics is not None
            self._video_evidence = None
            self.latest_video = None
            self.diagnostic_video = None
            self._video_output_blocked = output_blocked
            self._video_output_lock = threading.RLock()
            self.video_frames = 0
            self._video_listeners = ()                  # avisados a cada quadro decodificado
            self.video_access_units = 0
            self.idr_limiter = _IdrLimiter()
            self.last_video_at = 0.0
            self.created_at = time.monotonic()
            self._audio = deque(maxlen=50)
            self._audio_seconds = 0.0
            self._audio_partial_seconds = 0.0
            self._audio_excess_since = None
            from .media_telemetry import AudioTelemetry
            self._audio_metrics = AudioTelemetry()
            self._monitor_audio = deque(maxlen=50)
            self._lock = threading.Lock()

        def _observe_diagnostic(self, observer, method, *args, measure_size=False):
            if observer is None:
                return
            try:
                # Argument preparation is optional telemetry too; keep it inside the guard.
                if measure_size:
                    args = (len(args[0]),)
                getattr(observer, method)(*args)
            except Exception:
                if not self._diagnostics_warning_logged:
                    self._diagnostics_warning_logged = True
                    # Never include collector exceptions: they may contain private data.
                    try:
                        log.warning('event=video.diagnostics_failed acao=continuar_video')
                    except Exception:
                        pass  # A failed diagnostic sink must not interrupt video either.

        def handle_video_data(self, buf):
            self.video_access_units += 1
            self._observe_diagnostic(self.video_diagnostics, 'received', buf, measure_size=True)
            # Decode is synchronous; serialize it with cut/reconfirmation so an
            # in-flight old decode cannot publish after output is reopened.
            with self._video_output_lock:
                if (not self._video_output_blocked and self.encoded is not None
                        and getattr(self._session, 'codec', '') == 'h264'):
                    self.encoded.push(buf)
                super().handle_video_data(buf)

        def attach_performance(self, performance):
            # Only this receiver/handler instance is observed. Restore at close.
            try:
                performance._replace(self, 'video_diagnostics', performance)
                performance._replace(self, 'decode_video_frame', self._decode_with_diagnostics)
                performance._attach_receiver()
            except Exception:
                performance.count('erros_coletor_n')

        def _decode_with_diagnostics(self, buf):
            observer = self.video_diagnostics
            start = time.perf_counter()
            try:
                frame = super().decode_video_frame(buf)
                if observer is not None:
                    if frame is None:
                        self._observe_diagnostic(observer, 'discard', 'decode')
                    elif getattr(frame, 'key_frame', False):
                        self._observe_diagnostic(observer, 'source_keyframe', buf, measure_size=True)
                return frame
            except Exception:
                if observer is not None:
                    self._observe_diagnostic(observer, 'discard', 'decode')
                raise
            finally:
                if observer is not None:
                    self._observe_diagnostic(observer, 'timing', 'decode', time.perf_counter() - start)

        if diagnostics is not None:
            decode_video_frame = _decode_with_diagnostics

        def video_loss(self):
            if on_video_loss is not None:
                on_video_loss(self)

        def video_discontinuity(self):
            if self.encoded is not None:
                self.encoded.discontinuity()

        def handle_video(self, frame):
            observer = self.video_diagnostics
            self._observe_diagnostic(observer, 'produced', (self, self.video_frames + 1))
            self._observe_diagnostic(observer, 'format', getattr(self, 'video_decoder', None), frame)
            with self._video_output_lock:
                self.diagnostic_video = frame
                self.latest_video = None if self._video_output_blocked else frame
            self.video_frames += 1
            self.last_video_at = time.monotonic()
            if self._observe_video:
                self._video_evidence = (frame, self.video_frames, self.last_video_at)
            for listener in self._video_listeners:      # tupla: troca atômica entre threads
                try:
                    listener()
                except RuntimeError:                    # laço de eventos já encerrado
                    self.remove_video_listener(listener)

        def add_video_listener(self, listener):
            with self._lock:
                self._video_listeners = (*self._video_listeners, listener)

        def remove_video_listener(self, listener):
            with self._lock:
                self._video_listeners = tuple(c for c in self._video_listeners if c is not listener)

        def set_video_output_blocked(self, blocked):
            """Retain only private OCR capture; require a new output frame/IDR."""
            with self._video_output_lock:
                self._video_output_blocked = blocked
                self.latest_video = None
                self._video_evidence = None
                if self.encoded is not None:
                    self.encoded.discontinuity()

        def discard_media(self):
            """Esquece o que a tentativa de abertura recusada decodificou."""
            with self._video_output_lock:
                self.latest_video = None
                self.diagnostic_video = None
                self._video_evidence = None
                if self.encoded is not None:
                    self.encoded.discontinuity()
            with self._lock:
                self._audio.clear()
                self._monitor_audio.clear()
                self._audio_seconds = 0.0
                self._audio_partial_seconds = 0.0
                self._audio_excess_since = None

        def handle_audio(self, frame):
            with self._lock:
                self._monitor_audio.append(frame)
                duration = _audio_duration(frame)
                discarded = 0.0
                if len(self._audio) == self._audio.maxlen:
                    removed = _audio_duration(self._audio.popleft())
                    self._audio_seconds -= removed
                    discarded += removed
                self._audio.append(frame)
                self._audio_seconds += duration
                # Teto total, incluindo PCM parcial da trilha. Nao e prebuffer:
                # 60 ms de rajada + 20 ms de consumo + um tick de 15,625 ms
                # + <20 ms parcial cabem em 120 ms (seis blocos WebRTC).
                discarded += self._trim_audio(max(0.0, .120 - self._audio_partial_seconds))
                self._audio_metrics.record(discarded=discarded,
                                           pending=self._audio_seconds + self._audio_partial_seconds)

        def _trim_audio(self, limit):
            """Sob _lock: corta so o excesso mais antigo, com precisao de amostra."""
            import math

            discarded = 0.0
            while self._audio and self._audio_seconds > limit + 1e-9:
                frame = self._audio.popleft()
                excess = self._audio_seconds - limit
                remove = min(frame.samples, max(1, math.ceil(excess * frame.sample_rate - 1e-9)))
                if remove < frame.samples:
                    self._audio.appendleft(_slice_audio(frame, remove, frame.samples))
                duration = remove / frame.sample_rate
                self._audio_seconds = max(0.0, self._audio_seconds - duration)
                discarded += duration
            return discarded

        def record_audio_playback(self, partial, *, discarded=0, skipped=0):
            with self._lock:
                self._audio_partial_seconds = partial
                discarded += self._trim_audio(max(0.0, .120 - partial))
                # Mede o vale DEPOIS do consumo: uma rajada isolada pode drenar
                # sem cortes. Excesso continuo por 200 ms volta ao alvo de 20 ms.
                if self._audio_seconds + partial > .040 + 1e-9:
                    now = time.monotonic()
                    if self._audio_excess_since is None:
                        self._audio_excess_since = now
                    elif now - self._audio_excess_since >= .200 - 1e-9:
                        discarded += self._trim_audio(max(0.0, .020 - partial))
                        self._audio_excess_since = None
                else:
                    self._audio_excess_since = None
                self._audio_metrics.record(discarded=discarded, skipped=skipped,
                                           pending=self._audio_seconds + partial)

        def audio_snapshot(self):
            with self._lock:
                return list(self._monitor_audio)

        def pop_audio(self, max_samples=None, *, playback=False):
            with self._lock:
                if not self._audio:
                    return None
                frame = self._audio.popleft()
                if max_samples is not None and frame.samples > max_samples:
                    self._audio.appendleft(_slice_audio(frame, max_samples, frame.samples))
                    frame = _slice_audio(frame, 0, max_samples)
                self._audio_seconds = max(0.0, self._audio_seconds - _audio_duration(frame))
                if playback:
                    # Transfere a reserva sob o mesmo lock: o produtor pode
                    # entregar uma rajada enquanto a trilha monta os 20 ms.
                    self._audio_partial_seconds += _audio_duration(frame)
                return frame

    return FrameReceiver()


def make_receiver_audio_track(link: DirectLink):
    """Áudio decodificado do console (s16) reempacotado em blocos de 20 ms para o WebRTC."""
    import fractions

    import av
    import numpy as np
    from aiortc import MediaStreamTrack
    from .webrtc import _AudioClock
    from .media_telemetry import AudioTelemetry

    RATE, BLOCK = 48000, 960

    class ReceiverAudioTrack(MediaStreamTrack):
        kind = 'audio'

        def __init__(self):
            super().__init__()
            self._buf = np.zeros((0, 2), dtype=np.int16)
            self._clock = _AudioClock()
            self._receiver = None
            self._audio_metrics = AudioTelemetry()

        async def recv(self):
            skipped = await self._clock.wait()
            rec = link.receiver
            discarded = 0.0
            if rec is not self._receiver or skipped:
                discarded = len(self._buf) / RATE
                self._buf = np.zeros((0, 2), dtype=np.int16)
            if rec is not self._receiver:
                if self._receiver is not None:
                    self._receiver.record_audio_playback(0, discarded=discarded)
                discarded = 0.0
            self._receiver = rec
            while rec is not None and len(self._buf) < BLOCK:
                fr = rec.pop_audio(BLOCK - len(self._buf), playback=True)
                if fr is None:
                    break
                arr = fr.to_ndarray().reshape(-1, 2) if fr.layout.name == 'stereo' else np.repeat(fr.to_ndarray().reshape(-1, 1), 2, axis=1)
                self._buf = np.concatenate([self._buf, arr.astype(np.int16)])
            if len(self._buf) >= BLOCK:
                chunk, self._buf = self._buf[:BLOCK], self._buf[BLOCK:]
            else:
                chunk = np.zeros((BLOCK, 2), dtype=np.int16)        # silêncio enquanto não chega áudio
            if rec is not None:
                rec.record_audio_playback(len(self._buf) / RATE, discarded=discarded, skipped=skipped)
            else:
                self._audio_metrics.record(discarded=discarded, skipped=skipped)
            frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format='s16', layout='stereo')
            frame.sample_rate, frame.pts, frame.time_base = RATE, self._clock.pts, fractions.Fraction(1, RATE)
            self._clock.pts += BLOCK
            return frame

    return ReceiverAudioTrack()
