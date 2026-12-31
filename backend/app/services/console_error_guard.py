"""Evidência autenticada do agente, cobrança pelo ledger existente e suporte privado."""
import base64
import logging
import math
import uuid
from datetime import timedelta
from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import insert, tx

log = logging.getLogger('locaplay.console_error_guard')


def billing_status(data, session_id, *, multiplayer=False, guest_recovery=False):
    if (not isinstance(data, dict) or data.get('session_id') != str(session_id)
            or data.get('session_active') is not True):
        return None
    lost = data.get('guest_lost_seconds')
    if multiplayer and data.get('guest_seat_state') == 'lost':
        if (data.get('streaming') is False and type(lost) in (float, int)
                and math.isfinite(lost) and 0 <= lost <= 86400):
            return {**data, 'streaming': False, 'seconds_without_video': lost}
        return None
    evidence = data.get('console_error')
    if (multiplayer and guest_recovery and data.get('guest_seat_state') == 'active' and data.get('streaming') is True
            and isinstance(evidence, dict) and evidence.get('result') != 'erro_confirmado'
            and type(evidence.get('seconds')) in (int, float) and evidence['seconds'] == 0):
        seconds = data.get('seconds_without_video')
        if type(seconds) in (float, int) and math.isfinite(seconds) and 0 <= seconds <= 86400:
            return data
    if not isinstance(evidence, dict) or evidence.get('result') not in ('erro_confirmado', 'ok'):
        return None
    seconds = evidence.get('seconds')
    if type(seconds) not in (float, int) or not math.isfinite(seconds) or not 0 <= seconds <= 86400:
        return None
    return {**data, 'streaming': evidence['result'] == 'ok',
            'seconds_without_video': seconds,
            'outages': evidence.get('outages') if isinstance(evidence.get('outages'), list) else []}


def evidence_visible(row, is_staff):
    return ((not row.get('staff_only') or is_staff)
            and (not row.get('expires_at') or timeutil.now() < row['expires_at']))


def _reported(conn, s):
    return conn.execute("""select id from support_tickets where user_id=%s
            and technical_context->>'console_error_session'=%s""", (s['user_id'], str(s['id']))).fetchone()


def _has_evidence(conn, ticket):
    return bool(ticket and conn.execute('select 1 from support_attachments where ticket_id=%s and staff_only',
                                       (ticket['id'],)).fetchone())


def report_inconclusive(session_id, data):
    """Uma imagem por sessão, sem I/O de storage durante locks do ledger."""
    from . import support_attachments as attachments
    from .preparation import notify_staff
    from .settings_store import get_settings
    from .console_reconnect import lock_session
    if (not isinstance(data, dict) or data.get('session_id') != str(session_id)
            or data.get('session_active') is not True):
        return
    evidence = data.get('console_error')
    if not isinstance(evidence, dict) or evidence.get('result') != 'inconclusivo':
        return
    with tx() as conn:
        if get_settings(conn).get('console_error_guard_enabled') is not True:
            return
        s = conn.execute('select * from game_sessions where id=%s', (session_id,)).fetchone()
        if not s or s['status'] not in ('ready', 'active') or _has_evidence(conn, _reported(conn, s)):
            return
    encoded = evidence.get('screenshot')
    key = None
    sanitized = None
    try:
        if not isinstance(encoded, str) or len(encoded) > 1400000:
            raise ValueError('Captura ausente ou acima do limite')
        raw = base64.b64decode(encoded, validate=True)
        sanitized, mime, ext, sha = attachments.validate_and_sanitize_image(raw)
        key = f'console-error/{uuid.uuid4()}.{ext}'
        attachments.save_object(key, sanitized, mime)
    except Exception:
        log.warning('Captura inconclusiva indisponível para suporte; sem pausa.')
        sanitized = None
    stored = False
    try:
        with tx() as conn:
            s = lock_session(conn, session_id)
            if (not s or s['status'] not in ('ready', 'active')
                    or get_settings(conn).get('console_error_guard_enabled') is not True):
                return
            ticket = _reported(conn, s)
            if _has_evidence(conn, ticket):
                return
            if not ticket:
                ticket = insert(conn, 'support_tickets', {'user_id': s['user_id'],
                    'subject': 'Diagnóstico inconclusivo do console', 'category': 'tecnico',
                    'reservation_id': s['reservation_id'],
                    'technical_context': Jsonb({'console_error_session': str(s['id'])})})
            if sanitized is not None:
                insert(conn, 'support_attachments', {'ticket_id': ticket['id'], 'user_id': s['user_id'],
                    'storage_key': key, 'mime_type': mime, 'size_bytes': len(sanitized), 'sha256': sha,
                    'staff_only': True, 'expires_at': timeutil.now() + timedelta(hours=24)})
            notify_staff(conn, 'staff_console_diagnostic', {},
                dedupe=f"console_error:{s['id']}", link=f"/suporte/{ticket['id']}?auditoria=1")
        stored = sanitized is not None
    finally:
        if not stored and key:
            try:
                attachments.delete_object(key)
            except Exception:
                log.warning('Falha ao limpar captura não vinculada ao suporte.')
