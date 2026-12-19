"""Two-phase negotiation: never hold DB locks during agent networking."""
import time
import threading
import logging

from . import spectator_authority as authority
from .spectators import Denied
from ..core.db_egress import observed

log = logging.getLogger(__name__)


def _validate(conn, user_id, reservation_id, token, stage):
    started = time.monotonic()
    try:
        return authority.validate(conn, user_id, reservation_id, token)
    except Denied:
        reason = 'diagnostico_indisponivel'
        try:
            reason = authority.denial_reason(conn, user_id, reservation_id, token)
        except Exception:
            pass  # Observability must never replace the original authorization denial.
        log.warning('espectador_negado origem=autoridade etapa=%s motivo=%s snapshot=apos_negativa', stage, reason)
        raise
    finally:
        elapsed = time.monotonic() - started
        if elapsed >= .5:
            log.warning('espectador_autoridade_lenta etapa=%s duracao_ms=%.0f', stage, elapsed * 1000)


def turn_supported(grant):
    """Probe authenticated agent outside DB locks; no capability means legacy STUN."""
    from ..core.db import tx
    from ..gamebridge import get_adapter
    from .consoles import console_ref
    with tx() as conn:
        ref = console_ref(conn, grant['console_id'])
    probe = getattr(get_adapter(ref.method), 'spectator_turn_supported', None)
    return callable(probe) and probe(ref) is True


def offer(user_id, reservation_id, token, description):
    from ..core.db import tx
    from ..gamebridge import get_adapter
    from .consoles import console_ref
    with tx() as conn:
        grant = _validate(conn, user_id, reservation_id, token, 'offer_antes')
        ref = console_ref(conn, grant['console_id'])
        from .. import turn
        servers = turn.spectator_offer_servers(grant, description.get('turn_ticket'))
    description = {'type': description['type'], 'sdp': description['sdp']}
    if servers:
        description['ice_servers'] = servers
    adapter = get_adapter(ref.method)
    payload = {'grant_id': str(grant['id']), 'session_id': str(grant['session_id']),
               'generation': grant['media_generation'], 'lease_ms': 2000}
    result = adapter.spectator_call(ref, 'offer', {**payload, 'offer': description})
    try:
        with tx() as conn:
            current = _validate(conn, user_id, reservation_id, token, 'offer_depois')
            if current['id'] != grant['id']:
                raise Denied('Spectator unavailable')
        return result
    except BaseException:
        adapter.spectator_call(ref, 'close', payload)
        raise


def renew(user_id, reservation_id, token):
    from ..core.db import tx
    from ..gamebridge import get_adapter
    from .consoles import console_ref
    with tx() as conn:
        grant = _validate(conn, user_id, reservation_id, token, 'renew_antes')
        ref = console_ref(conn, grant['console_id'])
    result = get_adapter(ref.method).spectator_call(ref, 'renew', {
        'grant_id': str(grant['id']), 'session_id': str(grant['session_id']),
        'generation': grant['media_generation'], 'lease_ms': 2000})
    try:
        with tx() as conn:
            current = _validate(conn, user_id, reservation_id, token, 'renew_depois')
            if current.get('renewal_due'):
                authority.extend(conn, current['id'])
    except BaseException:
        get_adapter(ref.method).spectator_call(ref, 'close', {
            'grant_id': str(grant['id']), 'session_id': str(grant['session_id'])})
        raise
    return result


@observed('worker.spectator_revocations')
def flush_revocations(*, budget_seconds=.75, batch_size=4):
    from .spectators import REVIEW_APPROVED
    if not REVIEW_APPROVED:
        return 0  # No agent contact while feature is under independent review.
    from ..core.db import tx
    from ..gamebridge import get_adapter
    from .consoles import console_ref
    if not 0 < budget_seconds <= 1 or not 1 <= batch_size <= 4:
        raise ValueError('Invalid revocation budget')
    deadline=time.monotonic()+budget_seconds
    delivered = 0
    _last_flush['claimed'] = False
    for _ in range(batch_size):
        if time.monotonic()>=deadline:
            break
        with tx() as conn:
            row=conn.execute('''with candidate as (
                select grant_id from spectator_revocations where delivered_at is null
                    and next_attempt_at<=clock_timestamp()
                order by next_attempt_at,created_at,grant_id limit 1 for update skip locked)
                update spectator_revocations r set attempts=r.attempts+1,
                    next_attempt_at=clock_timestamp()+interval '10 seconds'
                from candidate c where r.grant_id=c.grant_id returning r.*''').fetchone()
            if row is None:
                break
        _last_flush['claimed'] = True
        remaining=deadline-time.monotonic()
        if remaining<=0:
            break  # Short claim expires even if this process exits before sending.
        try:
            with tx() as conn:
                ref = console_ref(conn, row['console_id'])
            remaining=deadline-time.monotonic()
            if remaining<=0:
                break
            get_adapter(ref.method).spectator_call(ref, 'close', {
                'grant_id': str(row['grant_id']), 'session_id': str(row['session_id'])},
                timeout=min(.25,remaining))
            with tx() as conn:
                conn.execute('update spectator_revocations set delivered_at=clock_timestamp() where grant_id=%s',
                             (row['grant_id'],))
            delivered += 1
        except Exception:
            delay=min(300,2**min(row['attempts'],9))
            with tx() as conn:
                # One unavailable console must not occupy the whole batch with its peers.
                conn.execute('''update spectator_revocations set next_attempt_at=case when grant_id=%s
                    then clock_timestamp()+%s*interval '1 second'
                    else greatest(next_attempt_at,clock_timestamp()+%s*interval '1 second') end
                    where console_id=%s and delivered_at is null''',
                    (row['grant_id'],delay,delay,row['console_id']))
    return delivered


_wake=threading.Event()
IDLE_MAX_INTERVAL = 3.0  # sem revogações pendentes; wake_revocations() acorda no join/fim de sessão
_last_flush = {'claimed': True}


def wake_revocations():
    """Nonblocking notification only. A dedicated consumer owns all network I/O."""
    _wake.set()


class RevocationWorker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True,name='spectator-revocations')
        self._stopping=threading.Event()

    def run(self):
        from .spectators import REVIEW_APPROVED
        if not REVIEW_APPROVED:
            return
        from ..core.idle_backoff import IdleBackoff
        from .settings_store import use_worker_settings_cache
        use_worker_settings_cache()
        backoff = IdleBackoff(.5, IDLE_MAX_INTERVAL)
        while not self._stopping.is_set():
            _wake.clear()  # antes de consultar: wake_revocations() durante o ciclo não se perde
            busy = True
            try:
                flush_revocations()
                busy = _last_flush['claimed']
            except Exception:
                pass  # Durable claims expire; never fail the player's worker cycle.
            backoff.wait(_wake, busy)

    def request_stop(self):
        self._stopping.set()
        _wake.set()
