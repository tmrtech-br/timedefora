"""Reconciliação manual do journal cloud; não despacha comandos ao console."""
import math
import uuid
from datetime import datetime, timezone

import httpx

from ..core.db import audit_event, one, tx
from ..core.errors import AppError, conflict, not_found
from ..gamebridge import AdapterError
from ..gamebridge.agent_client import AgentDelegatingAdapter
from .consoles import console_ref
from .preparation import CLOUD_PAUSED

CAPABILITY = 'cloud_suspension_v1'


def _command(ref, action, payload=None):
    """Canal somente de journal, fora do despacho de transporte/operational_leases."""
    try:
        AgentDelegatingAdapter()._check(ref)
    except AdapterError as exc:
        raise AppError(502, exc.code, exc.message) from None
    headers = {'Authorization': f'Bearer {ref.agent_token}'}
    base = ref.agent_endpoint.rstrip('/')
    try:
        probe = httpx.get(base + '/', headers=headers, timeout=5)
        capabilities = probe.json().get('capabilities')
        if probe.status_code != 200:
            raise AppError(502, 'agent_unavailable', 'Agente indisponível para consultar a suspensão.')
        if not isinstance(capabilities, list) or CAPABILITY not in capabilities:
            raise AppError(502, 'not_implemented', 'Atualize o agente para reconciliar a suspensão cloud.')
        response = httpx.post(f'{base}/v1/cloud-suspensions/{ref.console_id}/{action}',
            headers=headers, timeout=5, json={'target': {
                'console_identifier': (ref.settings or {}).get('console_identifier')}, **(payload or {})})
        result = response.json()
        if response.status_code == 409:
            raise conflict('suspension_changed', 'A suspensão mudou ou está ocupada; consulte novamente.')
        if response.status_code != 200 or result.get('ok') is not True or result.get('simulated') is not False:
            raise AppError(502, 'suspension_agent_error', 'O agente não confirmou a operação no journal.')
        data = result.get('data')
        if not isinstance(data, dict):
            raise ValueError()
        if action == 'status':
            if type(data.get('active')) is not bool:
                raise ValueError()
            if data['active']:
                until = data.get('blocked_until')
                if (type(until) not in (int, float) or not math.isfinite(until)
                        or not isinstance(data.get('operation_id'), str) or not data['operation_id']):
                    raise ValueError()
                datetime.fromtimestamp(until, timezone.utc)
        return data
    except httpx.HTTPError:
        raise AppError(502, 'agent_unavailable', 'Agente indisponível; suspensão preservada.') from None
    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
        raise AppError(502, 'suspension_invalid_receipt', 'Resposta inválida do agente; consulte novamente.') from None


def status(cid):
    with tx() as conn:
        if not one(conn, 'select id from consoles where id=%s and deleted_at is null', (cid,)):
            raise not_found('Console não encontrado.')
        ref = console_ref(conn, cid)
    result = _command(ref, 'status')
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
