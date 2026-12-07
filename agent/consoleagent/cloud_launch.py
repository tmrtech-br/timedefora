"""Abertura PS5 opt-in. Um envio, diário durável e nenhuma navegação no resultado incerto."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import time
import uuid
from datetime import datetime, timezone

from .presence import Presence, normalize_title

JOURNAL_DIR = Path(__file__).resolve().parents[1] / 'data' / 'cloud_launch'
log = logging.getLogger(__name__)
_ID = re.compile(r'[A-Za-z0-9_-]{1,256}\Z')
_FAILURES = {'failed', 'failure', 'rejected', 'cancelled', 'canceled', 'error'}


def _tempo_state(body, command_id, state):
    """Somente estados conhecidos; nunca inclui texto livre da resposta Sony."""
    if state == 'failed':
        return 'failed'
    if not isinstance(body, dict):
        return 'unknown'
    rows = body.get('commands', [body.get('command', body)])
    if not isinstance(rows, list):
        return 'unknown'
    matches = [r for r in rows if isinstance(r, dict) and r.get('commandId') == command_id]
    if len(matches) != 1:
        return 'unknown'
    value = matches[0].get('commandStatus')
    if isinstance(value, str) and value in {
            'pending', 'queued', 'accepted', 'running', 'processing', 'inProgress', 'completed'}:
        return value
    return 'unknown'


class CloudLaunchError(Exception):
    """Código local fixo, sem conteúdo de rede nem identificadores Sony."""
    def __init__(self, reason, *, sent=False, blocked_until=None):
        self.reason, self.sent = reason, sent
        self.blocked_until = blocked_until
        super().__init__(f'PS5 cloud: {reason}. Operação interrompida; a equipe deve verificar o console.')

    def __str__(self):
        if self.blocked_until is not None:
            until = datetime.fromtimestamp(self.blocked_until, timezone.utc).isoformat()
            return (f'PS5 cloud: {self.reason}. Abertura inconclusiva; tentativas automáticas suspensas '
                    f'até {until}. A equipe deve verificar o console.')
        return super().__str__()


class _Journal:
    def __init__(self, root, duid, wall_clock):
        self.root, self.wall_clock = Path(root), wall_clock
        self.path = self.root / (hashlib.sha256(duid.encode()).hexdigest() + '.json')

    @contextmanager
    def locked(self):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            handle = self.path.with_suffix('.lock').open('a+b')
        except OSError:
            raise CloudLaunchError('journal_unavailable') from None
        with handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise CloudLaunchError('pending') from None
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def read(self, *, allow_blocked=False):
        try:
            if not self.path.exists():
                return None
            row = json.loads(self.path.read_text(encoding='utf-8'))
            if (not isinstance(row, dict) or row.get('state') not in {'pending', 'inconclusive', 'confirmed', 'failed', 'released'}
                    or type(row.get('blocked_until')) not in (int, float)
                    or not math.isfinite(row['blocked_until']) or not isinstance(row.get('operation_id'), str)
                    or not isinstance(row.get('reservation_id'), str) or not isinstance(row.get('title_id'), str)):
                raise ValueError()
            if not allow_blocked and row['state'] in {'pending', 'inconclusive'} and self.wall_clock() < row['blocked_until']:
                log.warning('ps5_cloud_recusado motivo=pending blocked_until=%.3f', row['blocked_until'])
                raise CloudLaunchError('pending', sent=True, blocked_until=row['blocked_until'])
            return row
        except CloudLaunchError:
            raise
        except (OSError, ValueError, TypeError):
            raise CloudLaunchError('journal_invalid') from None

    def save(self, row):
        temporary = self.path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as handle:
                json.dump(row, handle, ensure_ascii=True, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except (OSError, ValueError):
            raise CloudLaunchError('journal_unavailable', sent=True) from None
        finally:
            temporary.unlink(missing_ok=True)


def suspension(duid, *, expected=None, request_id=None):
    """Reconciliação local explícita: nunca instancia cliente nem envia ao console."""
    if not isinstance(duid, str) or not _ID.fullmatch(duid):
        raise CloudLaunchError('invalid_target')
    journal = _Journal(JOURNAL_DIR, duid, time.time)
    with journal.locked():
        row = journal.read(allow_blocked=True)
        active = bool(row and row['state'] in {'pending', 'inconclusive'}
                      and row['blocked_until'] > journal.wall_clock())
        status = dict(active=active, blocked_until=row['blocked_until'] if active else None,
                      operation_id=row['operation_id'] if active else None)
        if expected is None:
            return status
        if not active or expected != status:
            raise CloudLaunchError('suspension_changed')
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 100:
            raise CloudLaunchError('invalid_request')
        # Liberação explícita não é falha terminal: o próximo open pode enviar uma vez.
        # O envio substitui este registro por pending antes de qualquer I/O.
        row.update(state='released', blocked_until=0)
        journal.save(row)
        return dict(released=True, request_id=request_id)


def _command_state(body, command_id):
    if not isinstance(body, dict):
        return 'unknown'
    rows = body.get('commands', [body.get('command', body)])
    if not isinstance(rows, list):
        return 'unknown'
    matches = [r for r in rows if isinstance(r, dict) and r.get('commandId') == command_id]
    if len(matches) != 1:
        return 'unknown'
    row = matches[0]

    def failed(value, depth=0):
        if depth > 8:
            return True
        if isinstance(value, str):
            return value.lower() in _FAILURES
        if isinstance(value, (dict, list)):
            return any(failed(v, depth + 1) for v in (value.values() if isinstance(value, dict) else value))
        return False

    if failed([row.get(k) for k in ('commandStatus', 'commandResult', 'actions')]):
        return 'failed'
    if row.get('commandStatus') == 'completed' and row.get('commandResult') in ('success', 'succeeded'):
        return 'completed'
    return 'unknown'


class CloudLauncher:
    def __init__(self, client, duid, *, journal_dir=None, observation_seconds=60,
                 inconclusive_seconds=600, clock=time.monotonic, wall_clock=time.time, sleep=time.sleep):
        if (type(observation_seconds) not in (int, float) or not math.isfinite(observation_seconds)
                or observation_seconds < 60 or type(inconclusive_seconds) not in (int, float)
                or not math.isfinite(inconclusive_seconds) or inconclusive_seconds <= 0):
            raise ValueError('Prazos cloud inválidos.')
        self.client, self.duid = client, duid
        self.clock, self.wall_clock, self.sleep = clock, wall_clock, sleep
        self.observation_seconds, self.inconclusive_seconds = observation_seconds, inconclusive_seconds
        self.journal = _Journal(journal_dir or JOURNAL_DIR, duid, wall_clock)

    def _tempo(self, row, timing, event, *, status=None, result='-', reason='-'):
        if timing is not None:
            log.info('ps5_cloud_tempo operation_id=%s decorrido_s=%.3f evento=%s '
                     'estado=%s http=%s resultado=%s motivo=%s',
                     row['operation_id'], self.clock() - timing['sent_at'], event,
                     timing['last_known_state'] if event == 'fim' else timing['state'],
                     status if type(status) is int else '-', result, reason)

    def check_pending(self):
        """Antes de qualquer fallback/navegação, inclusive após reinício."""
        if not self.duid:
            return
        with self.journal.locked():
            self.journal.read()

    def _inventory(self):
        """None = indisponível/vazio/ambíguo; conjunto não vazio permite provar ausência."""
        matches = []
        for offset in range(0, 100, 10):
            status, body = self.client.cloud('GET', 'clients', params={
                'platform': 'PS5', 'includeFields': 'device,systemData', 'limit': 10, 'offset': offset})
            if status != 200 or not isinstance(body, dict) or not isinstance(body.get('clients'), list):
                return None
            rows = body['clients']
            matches.extend(r for r in rows if isinstance(r, dict) and r.get('duid') == self.duid
                           and r.get('platform') == 'PS5')
            if len(rows) < 10:
                break
        else:
            return None
        if len(matches) != 1:
            return None
        system = matches[0].get('systemData')
        installed = system.get('installedTitles') if isinstance(system, dict) else None
        titles = installed.get('titles') if isinstance(installed, dict) else None
        if not isinstance(titles, list) or not titles:
            return None
        codes = set()
        for title in titles:
            code = normalize_title(title.get('npTitleId')) if isinstance(title, dict) else ''
            if not code:
                return None
            codes.add(code)
        return codes

    def open(self, title_id, *, reservation_id, authorized, observe, progress=lambda message: None):
        """None autoriza fallback SOMENTE sem POST. Demais falhas nunca navegam."""
        if not authorized():
            raise CloudLaunchError('unauthorized')
        if not self.duid:
            return None
        if not isinstance(self.duid, str) or not _ID.fullmatch(self.duid):
            raise CloudLaunchError('invalid_duid')
        with self.journal.locked():
            previous = self.journal.read()
            if not title_id:
                return None  # Reconhecimento sem código conserva #87.
            expected = normalize_title(title_id)
            if not expected or not expected.startswith(('PPSA', 'CUSA')):
                raise CloudLaunchError('invalid_title')
            # Mesmo preparo após retry/restart não submete novamente um sucesso/falha terminal.
            duplicate = (previous and previous['reservation_id'] == reservation_id
                         and previous['title_id'] == expected and previous['state'] in {'confirmed', 'failed'})
            if duplicate:
                if previous['state'] == 'failed':
                    raise CloudLaunchError('command_failed', sent=True)
                return self._observe(previous, expected, authorized, observe, progress,
                                     completed=True, quarantine_on_failure=False)
            try:
                inventory = self._inventory()
            except Exception:
                if not authorized():
                    raise CloudLaunchError('unauthorized') from None
                return None
            if not authorized():
                raise CloudLaunchError('unauthorized')
            if inventory is None:
                return None
            if expected not in inventory:
                raise CloudLaunchError('not_installed')
            row = dict(operation_id=uuid.uuid4().hex, reservation_id=reservation_id,
                       title_id=expected, state='pending', command_id='',
                       blocked_until=self.wall_clock() + self.observation_seconds + self.inconclusive_seconds)
            intent, sent, revoked = False, False, False
            timing = None

            def before_send():
                nonlocal intent, sent, revoked, timing
                if not authorized():
                    revoked = True
                    raise CloudLaunchError('unauthorized')
                intent = True
                self.journal.save(row)  # flush + fsync + replace ANTES do I/O.
                timing = dict(sent_at=self.clock(), state='unknown', last_known_state='unknown',
                              presence_seen=False)
                sent = True

            try:
                status, body = self.client.cloud('POST', 'commands', data={'commandDetail': {
                    'platform': 'PS5', 'duid': self.duid, 'commandType': 'launchTitle',
                    'parameters': {'titleIds': [expected]}}}, before_send=before_send)
            except Exception:
                if revoked:
                    raise CloudLaunchError('unauthorized') from None
                if not intent:
                    return None  # autenticação recusada antes do callback/envio
                self._inconclusive(row, timing, reason='submission_unknown')
                raise CloudLaunchError('submission_unknown', sent=sent, blocked_until=row['blocked_until']) from None
            self._tempo(row, timing, 'envio', status=status)
            if (status not in (200, 201, 202) or not isinstance(body, dict)
                    or not isinstance(body.get('commandId'), str) or not _ID.fullmatch(body['commandId'])):
                self._inconclusive(row, timing, reason='submission_unknown')
                raise CloudLaunchError('submission_unknown', sent=True, blocked_until=row['blocked_until'])
            row['command_id'] = body['commandId']
            self.journal.save(row)
            return self._observe(row, expected, authorized, observe, progress, timing=timing)

    def _inconclusive(self, row, timing=None, *, reason='unconfirmed', result='inconclusivo'):
        row.update(state='inconclusive', blocked_until=self.wall_clock() + self.inconclusive_seconds)
        self.journal.save(row)
        log.warning('ps5_cloud_inconclusive: console bloqueado blocked_until=%.3f; equipe deve reconciliar', row['blocked_until'])
        self._tempo(row, timing, 'fim', result=result, reason=reason)

    def _observe(self, row, expected, authorized, observe, progress, completed=False,
                 quarantine_on_failure=True, timing=None):
        deadline = self.clock() + self.observation_seconds
        consecutive = 0
        wrong_title_seen = False
        poll_status = not completed
        progress('observando abertura cloud; sem navegação ou reenvio')
        try:
            while self.clock() < deadline:
                if not authorized():
                    raise CloudLaunchError('unauthorized', sent=True)
                if poll_status:
                    status = None
                    try:
                        status, body = self.client.cloud('GET', 'commands', params={
                            'platform': 'PS5', 'commandIds': row['command_id'],
                            'includeFields': 'actions,commandDetail'})
                        state = _command_state(body, row['command_id']) if status == 200 else 'unknown'
                    except Exception:
                        state = 'unknown'
                        body = None
                    if timing is not None:
                        observed_state = _tempo_state(body, row['command_id'], state) if status == 200 else 'unknown'
                        if observed_state != timing['state'] or not timing.get('status_seen'):
                            timing.update(state=observed_state, status_seen=True)
                            if observed_state != 'unknown':
                                timing['last_known_state'] = observed_state
                            self._tempo(row, timing, 'estado', status=status)
                    if status in (401, 403, 429):
                        raise CloudLaunchError('status_unavailable', sent=True)
                    if state == 'failed':
                        row.update(state='failed', blocked_until=0)
                        self.journal.save(row)
                        raise CloudLaunchError('command_failed', sent=True)
                    if state == 'completed':
                        completed, poll_status = True, False
                p = observe()
                valid = (isinstance(p, Presence) and p.online is True and p.title_id == expected)
                if valid and timing is not None and not timing['presence_seen']:
                    timing['presence_seen'] = True
                    self._tempo(row, timing, 'presenca')
                if isinstance(p, Presence) and p.title_id and p.title_id != expected:
                    # A presença pode refletir o jogo anterior durante a troca.
                    # Não confirma, mas conserva o prazo para a atualização chegar.
                    wrong_title_seen = True
                consecutive = consecutive + 1 if completed and valid else 0
                if consecutive >= 2 and authorized():
                    row.update(state='confirmed', blocked_until=0)
                    self.journal.save(row)
                    self._tempo(row, timing, 'fim', result='confirmado', reason='confirmed')
                    return p
                self.sleep(min(2, max(0, deadline - self.clock())))
            raise CloudLaunchError('wrong_title' if wrong_title_seen else 'unconfirmed', sent=True)
        except BaseException as error:
            reason = 'observation_error'
            result = 'inconclusivo'
            if not isinstance(error, Exception):
                reason, result = 'cancelled', 'cancelado'
            elif isinstance(error, CloudLaunchError) and error.reason in (
                    'unauthorized', 'status_unavailable', 'command_failed', 'wrong_title',
                    'unconfirmed', 'journal_unavailable'):
                reason = error.reason
                if reason == 'unauthorized':
                    result = 'cancelado'
            if row['state'] == 'failed':
                result = 'falhou'
                self._tempo(row, timing, 'fim', result=result, reason=reason)
            # Cancelamento/erro de observação também deixa evidência persistente.
            if quarantine_on_failure and row['state'] != 'failed':
                self._inconclusive(row, timing, reason=reason, result=result)
                if isinstance(error, CloudLaunchError):
                    error.blocked_until = row['blocked_until']
            raise
