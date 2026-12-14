"""MEL-0133 policy and offline reference registry. HTTP uses spectator_authority.

HTTP honors the explicit release gate; finite OCR is not proof of safe content.
"""
from dataclasses import dataclass
from hashlib import sha256
import secrets
import threading
import time


PRIVACY_BLOCK = 'privacy_not_proven'
REVIEW_APPROVED = True  # Owner-authorized release; no configuration/env bypass.


def consent_policy(conn):
    from .settings_store import get_settings
    required = get_settings(conn).get('spectator_requires_screen_guard', True) is not False
    return {
        'requires_screen_guard': required,
        'consent_version': '2:guard' if required else '2:unguarded',
        'message': (
            'A proteção de tela é exigida para transmitir à fila. Ao detectar telas sensíveis, '
            'buscamos cortar o vídeo e exibir a transmissão cadastrada. A detecção pode falhar '
            'ou demorar; não há garantia de identificar toda tela sensível.' if required else
            'A proteção de tela não é exigida: o vídeo pode ser transmitido sem proteção. '
            'Pessoas na fila poderão ver menus, avisos, notificações, chats e dados pessoais '
            'exibidos pelo jogo ou pelo console. Evite abrir telas sensíveis enquanto transmite.')}


def has_current_consent(conn, reservation_id, user_id, version):
    # Owner policy: protected broadcasts retain the existing opt-out behavior.
    # The reservation/session booleans are checked separately by every caller.
    if version == '2:guard':
        return True
    row = conn.execute("""select details from audit_logs
        where source='app' and action='spectator.preference' and table_name='reservations'
          and record_id=%s and actor_user_id=%s
        order by id desc limit 1""", (str(reservation_id), str(user_id))).fetchone()
    return bool(row and row['details'].get('allowed') is True and
                row['details'].get('consent_version') == version)


def effective_enabled(global_flag, console_flag, *, production):
    return REVIEW_APPROVED and global_flag is True and console_flag is True


class Denied(Exception):
    pass


@dataclass(frozen=True)
class Binding:
    user: str
    queue: str
    console: str
    session: str
    generation: int


class SpectatorRegistry:
    """Atomic bounded grants for offline validation; never player input tokens."""
    def __init__(self, *, clock=time.monotonic, cap=1, ttl=60):
        if type(cap) is not int or not 1 <= cap <= 10 or not 1 <= ttl <= 60:
            raise ValueError('Invalid spectator limits')
        self.clock, self.cap, self.ttl = clock, cap, ttl
        self._lock = threading.RLock()
        self._consent, self._grants, self._attempts = {}, {}, {}
        self.rejections = 0

    def _expire(self):
        now = self.clock()
        self._grants = {k: v for k, v in self._grants.items() if v[1] > now}
        self._attempts = {k: v for k, v in self._attempts.items() if v > now - 10}

    def _deny(self):
        self.rejections += 1
        raise Denied('Spectator unavailable')

    def consent(self, console, session, generation, allowed):
        with self._lock:
            self._expire()
            self.revoke_console(console)
            if allowed is True:
                self._consent[console] = (session, generation)

    def issue(self, binding, *, eligible):
        with self._lock:
            self._expire()
            if (eligible is not True or not all((binding.user, binding.queue, binding.console, binding.session))
                    or self._consent.get(binding.console) != (binding.session, binding.generation)):
                self._deny()
            if binding.user in self._attempts or len(self._grants) >= 100:
                self._deny()
            self._attempts[binding.user] = self.clock()
            rows = [b for b, _ in self._grants.values()]
            if any(b.user == binding.user for b in rows) or sum(b.console == binding.console for b in rows) >= self.cap:
                self._deny()
            token = secrets.token_urlsafe(32)
            self._grants[sha256(token.encode()).digest()] = (binding, self.clock() + self.ttl)
            return token

    def validate(self, token, binding):
        with self._lock:
            self._expire()
            if not isinstance(token, str) or len(token) > 128:
                self._deny()
            row = self._grants.get(sha256(token.encode()).digest())
            if (row is None or row[0] != binding or
                    self._consent.get(binding.console) != (binding.session, binding.generation)):
                self._deny()
            return binding

    def revoke_user(self, user):
        with self._lock:
            self._grants = {k: v for k, v in self._grants.items() if v[0].user != user}

    def revoke_console(self, console):
        with self._lock:
            self._consent.pop(console, None)
            self._grants = {k: v for k, v in self._grants.items() if v[0].console != console}

    def stop(self):
        with self._lock:
            self._consent.clear()
            self._grants.clear()

    def metrics(self):
        with self._lock:
            self._expire()
            return {'active': len(self._grants), 'rejections': self.rejections,
                    'production_block': None if REVIEW_APPROVED else PRIVACY_BLOCK}


def room_state(*, can_join=False, eligible=False):
    # No session identities, viewers, private console information or tokens.
    return {'state': 'your_turn' if can_join else ('unavailable' if eligible else 'ineligible'),
            'enabled': False, 'reason': PRIVACY_BLOCK, 'audio': False}


registry = SpectatorRegistry()


def set_preference(conn, reservation, user_id, allowed):
    """Caller holds reservation lock. Only the reserving player can change it."""
    if str(reservation['user_id']) != str(user_id):
        raise Denied('Reservation unavailable')
    if type(allowed) is not bool or reservation['status'] not in ('confirmed', 'active'):
        raise Denied('Reservation unavailable')
    conn.execute('update reservations set spectator_broadcast_allowed=%s where id=%s',
                 (allowed, reservation['id']))
    conn.execute("""update game_sessions set spectator_broadcast_allowed=%s
                    where reservation_id=%s and status in ('ready','active')""", (allowed, reservation['id']))
    # No network inside DB transaction. Live production peers remain impossible.
    if not allowed:
        registry.revoke_console(str(reservation['console_id']))
    return {'broadcast_allowed': allowed, 'effective': False, 'reason': PRIVACY_BLOCK}
