"""Two-phase negotiation: never hold DB locks during agent networking."""
import time

from . import spectator_authority as authority
from .spectators import Denied


def offer(user_id, reservation_id, token, description):
    from ..core.db import tx
    from ..gamebridge import get_adapter
    from .consoles import console_ref
    with tx() as conn:
        grant = authority.validate(conn, user_id, reservation_id, token)
        ref = console_ref(conn, grant['console_id'])
    adapter = get_adapter(ref.method)
    payload = {'grant_id': str(grant['id']), 'session_id': str(grant['session_id']),
               'generation': grant['media_generation'], 'lease_until': time.time() + 2}
    result = adapter.spectator_call(ref, 'offer', {**payload, 'offer': description})
    try:
        with tx() as conn:
            current = authority.validate(conn, user_id, reservation_id, token)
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
        grant = authority.validate(conn, user_id, reservation_id, token)
        ref = console_ref(conn, grant['console_id'])
    result = get_adapter(ref.method).spectator_call(ref, 'renew', {
        'grant_id': str(grant['id']), 'session_id': str(grant['session_id']),
        'generation': grant['media_generation'], 'lease_until': time.time()+2})
    try:
        with tx() as conn:
            authority.validate(conn, user_id, reservation_id, token)
    except BaseException:
        get_adapter(ref.method).spectator_call(ref, 'close', {
            'grant_id': str(grant['id']), 'session_id': str(grant['session_id'])})
        raise
    return result


def flush_revocations():
    from .spectators import REVIEW_APPROVED
    if not REVIEW_APPROVED:
        return 0  # No agent contact while feature is under independent review.
    from ..core.db import tx
    from ..gamebridge import get_adapter
    from .consoles import console_ref
    with tx() as conn:
        rows = conn.execute('''select * from spectator_revocations where delivered_at is null
            order by created_at limit 50''').fetchall()
    delivered = 0
    for row in rows:
        try:
            with tx() as conn:
                ref = console_ref(conn, row['console_id'])
            get_adapter(ref.method).spectator_call(ref, 'close', {
                'grant_id': str(row['grant_id']), 'session_id': str(row['session_id'])})
            with tx() as conn:
                conn.execute('update spectator_revocations set delivered_at=clock_timestamp() where grant_id=%s',
                             (row['grant_id'],))
            delivered += 1
        except Exception:
            # Durable row retained for retry; local agent lease bounds network outage.
            continue
    return delivered
