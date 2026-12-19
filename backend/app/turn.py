"""Credenciais efêmeras e orçamento TURN; nunca registrar payloads ou exceções externas."""
import json
import logging
import math
from datetime import timedelta, timezone
from urllib.parse import quote, urlsplit
from contextvars import ContextVar

import httpx

from .config import settings
from .core import security, timeutil

log = logging.getLogger(__name__)
_private_http = ContextVar('turn_private_http', default=False)
_previous_factory = logging.getLogRecordFactory()


def _log_factory(*args, **kwargs):
    record = _previous_factory(*args, **kwargs)
    if _private_http.get() and record.name.startswith(('httpx', 'httpcore')):
        record.msg, record.args = 'Diagnóstico HTTP TURN omitido.', ()
        record.exc_info = record.exc_text = record.stack_info = None
    return record


logging.setLogRecordFactory(_log_factory)
# 6 GB decimais/h (padrão): 6 Mbps de vídeo contados nos dois sentidos, áudio e overhead. Ajustável por TURN_RESERVE_GB_PER_HOUR.
CONSERVATIVE_BYTES_PER_HOUR = 6 * 10**9


def enabled():
    return bool(settings.turn_enabled and settings.cloudflare_turn_key_id and settings.cloudflare_turn_api_token)


def _servers(payload):
    if not isinstance(payload, list) or not 1 <= len(payload) <= 16:
        return None
    result = []
    for item in payload:
        if not isinstance(item, dict):
            return None
        urls = item.get('urls')
        urls = [urls] if isinstance(urls, str) else urls
        if not isinstance(urls, list) or not urls or len(urls) > 16:
            return None
        relay = []
        for url in urls:
            if not isinstance(url, str) or len(url) > 512 or any(ord(c) < 33 or ord(c) == 127 for c in url):
                return None
            scheme, sep, address = url.partition(':')
            if not sep or scheme not in ('stun', 'turn', 'turns'):
                return None
            try:
                parsed = urlsplit('//' + address)
                if not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.fragment:
                    return None
                port = parsed.port
            except ValueError:
                return None
            if parsed.query not in ('', 'transport=udp', 'transport=tcp'):
                return None
            if scheme == 'turns' and parsed.query == 'transport=udp':
                return None
            if scheme in ('turn', 'turns') and port in (3478, 443, 5349):
                relay.append(url)
        if relay:
            if any(not isinstance(item.get(k), str) or not 1 <= len(item[k]) <= 2048
                   for k in ('username', 'credential')):
                return None
            result.append({'urls': relay, 'username': item['username'], 'credential': item['credential']})
    return result or None


def fetch_servers(ttl=None):
    token = _private_http.set(True)
    reason = 'transporte'
    try:
        response = httpx.post(
            'https://rtc.live.cloudflare.com/v1/turn/keys/'
            + quote(settings.cloudflare_turn_key_id, safe='') + '/credentials/generate-ice-servers',
            headers={'Authorization': 'Bearer ' + settings.cloudflare_turn_api_token},
            json={'ttl': settings.turn_credential_ttl_s if ttl is None else ttl}, timeout=3.0, follow_redirects=False)
        if response.status_code not in (200, 201):
            reason = f'http_{response.status_code}'
            raise ValueError('status')
        reason = 'resposta_invalida'
        payload = response.json()
        result = _servers(payload.get('iceServers') if isinstance(payload, dict) else None)
        if result is None:
            raise ValueError('shape')
        return result
    except Exception:
        # Só o código fixo e o TTL pedido: nunca payload, URL, chave ou exceção externa.
        log.warning('TURN indisponível; usando configuração ICE padrão. motivo=%s ttl=%s',
                    reason, settings.turn_credential_ttl_s if ttl is None else ttl)
        return None
    finally:
        _private_http.reset(token)


def _month(n):
    return n.astimezone(timezone.utc).date().replace(day=1)


def _next_month(n):
    return (n.replace(day=28) + timedelta(days=4)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _lock_month(conn, month):
    conn.execute('insert into turn_usage(month) values (%s) on conflict do nothing', (month,))
    return conn.execute('select bytes from turn_usage where month=%s for update', (month,)).fetchone()['bytes']


def _session(conn, month, sid):
    conn.execute('insert into turn_session_usage(month, session_id) values (%s,%s) on conflict do nothing', (month, sid))
    return conn.execute('select * from turn_session_usage where month=%s and session_id=%s', (month, sid)).fetchone()


def reserve_budget(conn, sid, now, end, *, spectator=False):
    """Reserva até o fim contratado + TTL, por mês UTC. Maior estimativa nunca é liberada por relato do cliente."""
    cursor = now.astimezone(timezone.utc)
    end = (end if spectator else max(end, now + timedelta(seconds=settings.turn_credential_ttl_s))).astimezone(timezone.utc)
    table, key = ("turn_spectator_usage", "grant_id") if spectator else ("turn_session_usage", "session_id")
    changes = []
    while cursor < end:
        month = _month(cursor)
        stop = min(end, _next_month(cursor))
        total = _lock_month(conn, month)
        if spectator:
            conn.execute('insert into turn_spectator_usage(month, grant_id) values (%s,%s) on conflict do nothing', (month, sid))
            row = conn.execute('select * from turn_spectator_usage where month=%s and grant_id=%s', (month, sid)).fetchone()
        else:
            row = _session(conn, month, sid)
        start = max(cursor, row['reserved_until'] or cursor)
        estimate = math.ceil(max(0, (stop - start).total_seconds()) * (1 if spectator else settings.turn_reserve_gb_per_hour) * 10**9 / 3600)
        reserved = row['reserved_bytes'] + estimate
        delta = max(row['reported_bytes'], reserved) - max(row['reported_bytes'], row['reserved_bytes'])
        if total >= settings.turn_monthly_limit_gb * 10**9 or total + delta > settings.turn_monthly_limit_gb * 10**9:
            log.warning('Teto mensal TURN atingido; novas credenciais desativadas.')
            return False
        changes.append((month, reserved, delta, max(stop, row['reserved_until'] or stop)))
        cursor = stop
    for month, reserved, delta, until in changes:
        conn.execute(f'update {table} set reserved_bytes=%s, reserved_until=%s where month=%s and {key}=%s', (reserved, until, month, sid))
        conn.execute('update turn_usage set bytes=bytes+%s where month=%s', (delta, month))
    return True


def prepare_configuration(conn, sid, session, now=None) -> bool:
    """Valida se TURN está habilitado, dentro do teto mensal e dos rate limits antes da chamada externa."""
    if not enabled():
        return False
    now = now or timeutil.now()
    total = conn.execute('select bytes from turn_usage where month=%s', (_month(now),)).fetchone()
    if total and total['bytes'] >= settings.turn_monthly_limit_gb * 10**9:
        log.warning('Teto mensal TURN atingido; novas credenciais desativadas.')
        return False
    # Limites independentes dos pedidos WebRTC/input: 429 nunca revoga sessão ativa.
    security.rate_limit(f'turn-session:{sid}', settings.turn_cred_rate_per_min, 60)
    security.rate_limit(f'turn-user:{session["user_id"]}', settings.turn_cred_rate_per_min, 60)
    return True


def build_configuration_payload(sid, servers: list, now=None) -> dict:
    """Monta e criptografa o ticket TURN (cálculo puro, sem conexão de banco)."""
    now = now or timeutil.now()
    merged = settings.webrtc_ice_servers + servers
    ticket = security.encrypt(json.dumps({
        'sid': str(sid),
        'expires': (now + timedelta(seconds=settings.turn_credential_ttl_s)).timestamp(),
        'ice_servers': merged,
    }))
    return {'ice_servers': merged, 'turn_ticket': ticket}


def configuration(conn, sid, session):
    default = {'ice_servers': settings.webrtc_ice_servers}
    now = timeutil.now()
    if not prepare_configuration(conn, sid, session, now):
        return default
    servers = fetch_servers()
    if not servers:
        return default
    if not reserve_budget(conn, sid, now, session['contract_ends_at'] + timedelta(seconds=settings.turn_credential_ttl_s)):
        return default
    return build_configuration_payload(sid, servers, now)


def offer_servers(sid, ticket):
    if not enabled() or not isinstance(ticket, str) or len(ticket) > 65536:
        return None
    try:
        data = json.loads(security.decrypt(ticket))
        if data['sid'] != str(sid) or data['expires'] <= timeutil.now().timestamp():
            return None
        return data['ice_servers']
    except Exception:
        return None


def report_usage(conn, sid, report_id, via_relay, byte_count):
    month = _month(timeutil.now())
    _lock_month(conn, month)
    # Chave global por sessão/relatório: repetir após virada do mês também não soma.
    inserted = conn.execute('insert into turn_reports(session_id, report_id) values (%s,%s) '
                            'on conflict do nothing returning report_id', (sid, report_id)).fetchone()
    if not inserted or not via_relay:
        return
    row = _session(conn, month, sid)
    reported = row['reported_bytes'] + byte_count
    delta = max(reported, row['reserved_bytes']) - max(row['reported_bytes'], row['reserved_bytes'])
    conn.execute('update turn_session_usage set reported_bytes=%s where month=%s and session_id=%s', (reported, month, sid))
    conn.execute('update turn_usage set bytes=bytes+%s where month=%s', (delta, month))


def prepare_spectator_configuration(conn, grant, now=None):
    """Reserve 1 GB/h per validated grant, sharing the global monthly lock."""
    if not enabled():
        return 0
    now = now or timeutil.now()
    if (grant['expires_at'] - now).total_seconds() < 4 or grant.get('revoked_at') is not None:
        return 0
    # A concessão é renovada enquanto houver direito: a credencial (só acesso ao
    # relay; o vídeo continua preso à lease do agente) usa o mesmo TTL do jogador,
    # piso de 60 s. O ticket da oferta continua limitado pela concessão.
    ttl = settings.turn_credential_ttl_s
    from .core.errors import AppError
    try:
        ready = prepare_configuration(conn, 'spectator:' + str(grant['id']), grant, now)
    except AppError as exc:
        if exc.status != 429:
            raise
        return 0  # TURN rate limiting must not revoke an admitted spectator.
    if not ready:
        return 0
    if not reserve_budget(conn, grant['id'], now, now + timedelta(seconds=ttl), spectator=True):
        return 0
    return ttl


def build_spectator_configuration(grant, servers, ttl, now):
    merged = settings.webrtc_ice_servers + servers
    ticket = security.encrypt(json.dumps({
        'spectator_grant': str(grant['id']),
        'expires': min(now + timedelta(seconds=ttl), grant['expires_at']).timestamp(),
        'ice_servers': merged}))
    return {'ice_servers': merged, 'turn_ticket': ticket}


def spectator_offer_servers(grant, ticket):
    if not enabled() or not isinstance(ticket, str) or len(ticket) > 65536:
        return None
    try:
        data = json.loads(security.decrypt(ticket))
        now = timeutil.now()
        if (data['spectator_grant'] != str(grant['id']) or data['expires'] <= now.timestamp()
                or data['expires'] > grant['expires_at'].timestamp()
                or grant['expires_at'] <= now or grant.get('revoked_at') is not None):
            return None
        return data['ice_servers']
    except Exception:
        return None
