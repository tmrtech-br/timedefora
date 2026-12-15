"""Reconciliação manual do journal cloud; não despacha comandos ao console."""
import uuid
from datetime import datetime, timezone

from ..core.db import audit_event, one, tx
from ..core.errors import AppError, conflict, not_found
from ..gamebridge import AdapterError, get_adapter
from .consoles import console_ref
from .preparation import CLOUD_PAUSED


def _command(ref, action, payload=None):
    """Usa somente o contrato GameBridge; o adaptador cuida do protocolo do agente."""
    try:
        adapter = get_adapter(ref.method)
        if action == 'status':
            result = adapter.cloud_suspension_status(ref)
        else:
            result = adapter.release_cloud_suspension(ref, expected=payload['expected'],
                                                       request_id=payload['request_id'])
    except AdapterError as exc:
        raise AppError(409 if exc.code == 'suspension_changed' else 502, exc.code, exc.message) from None
    if not result.ok or result.simulated or not isinstance(result.data, dict):
        raise AppError(502, 'suspension_invalid_receipt', 'O adaptador não confirmou a operação no journal.')
    return result.data


def status(cid):
    with tx() as conn:
        if not one(conn, 'select id from consoles where id=%s and deleted_at is null', (cid,)):
            raise not_found('Console não encontrado.')
        ref = console_ref(conn, cid)
    if getattr(ref, 'method', None) == 'unconfigured':
        return {'active': False, 'blocked_until': None}
    try:
        result = _command(ref, 'status')
    except AppError as exc:
        if exc.code == 'cloud_binding_missing':
            return {'active': False, 'blocked_until': None, 'cloud_binding_missing': True}
        if exc.code in ('not_configured', 'unsupported_platform'):
            return {'active': False, 'blocked_until': None}
        raise
    return {'active': result['active'], 'blocked_until':
            datetime.fromtimestamp(result['blocked_until'], timezone.utc).isoformat() if result['active'] else None}


def release(cid, reason, principal):
    try:
        with tx(principal.user_id) as conn:
            # Mesmo lock usado pelo preparo/criação de sessão, incluindo aliases físicos.
            locked = conn.execute('''select id from consoles
                where id in (select public.physical_console_ids(%s)) order by id for update''', (cid,)).fetchall()
            if not locked or not one(conn, 'select id from consoles where id=%s and deleted_at is null', (cid,)):
                raise not_found('Console não encontrado.')
            if one(conn, """select 1 from game_sessions where console_id in
                (select public.physical_console_ids(%s)) and status in ('ready','active') limit 1""", (cid,)):
                raise conflict('active_session', 'Há uma sessão de jogo em andamento neste console.')
            ref = console_ref(conn, cid)
            current = _command(ref, 'status')
            if not current['active']:
                raise conflict('no_cloud_suspension', 'Este console não tem suspensão cloud ativa.')
            request_id = uuid.uuid4().hex
            receipt = _command(ref, 'release', {'expected': current, 'request_id': request_id})
            if receipt.get('released') is not True or receipt.get('request_id') != request_id:
                raise AppError(502, 'suspension_invalid_receipt', 'O agente não confirmou a liberação da suspensão.')
            conn.execute('''update console_preparations set attempt_until=null, last_message=''
                where console_id in (select public.physical_console_ids(%s))
                and status='pending' and starts_with(last_message, %s)''', (cid, CLOUD_PAUSED))
            audit_event(conn, 'console.cloud_suspension_released', 'consoles', cid, reason=reason,
                        details={'actor_user_id': principal.user_id, 'result': 'ok'})
    except AppError as exc:
        with tx(principal.user_id) as conn:
            audit_event(conn, 'console.cloud_suspension_released', 'consoles', cid, reason=reason,
                        details={'actor_user_id': principal.user_id, 'result': 'failed', 'error_code': exc.code})
        raise
    return {'ok': True}
