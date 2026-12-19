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
from .core.db import tx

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
# Card 422: uso medido pela Cloudflare. Folga e janela são margens de segurança contra
# atraso/amostragem da estatística; ajustar comparando com o painel da Cloudflare.
ANALYTICS_URL = 'https://api.cloudflare.com/client/v4/graphql'
ANALYTICS_QUERY = """query($accountTag: string!, $start: Date!, $end: Date!) {
  viewer { accounts(filter: {accountTag: $accountTag}) {
    callsTurnUsageAdaptiveGroups(filter: {date_geq: $start, date_leq: $end}, limit: 1) { sum { egressBytes } }
  } }
}"""
MEASURE_EVERY = timedelta(minutes=15)
MEASURE_MAX_AGE = timedelta(hours=6)
MEASURE_MARGIN_PERCENT = 10
OPEN_RESERVATION_GRACE = timedelta(hours=2)
_measure = {'attempt': None, 'error': None}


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


def measurement_enabled():
    return bool(enabled() and settings.cloudflare_account_id and settings.cloudflare_analytics_api_token)


def reset_measurement_state():
    _measure.update(attempt=None, error=None)


def _usage_sum(conn, month, column, open_after=None):
    """Soma jogador + espectador; `column` vem sempre de constante deste módulo."""
    total = 0
    for table in ('turn_session_usage', 'turn_spectator_usage'):
        sql, params = f'select coalesce(sum({column}),0) as n from {table} where month=%s', [month]
        if open_after is not None:
            sql, params = sql + ' and reserved_until > %s', params + [open_after]
        total += int(conn.execute(sql, params).fetchone()['n'])
    return total


def _fresh_measurement(conn, month, now):
    if not measurement_enabled():
        return None
    row = conn.execute('select measured_bytes, measured_at from turn_usage where month=%s', (month,)).fetchone()
    if not row or row['measured_at'] is None or now - row['measured_at'] > MEASURE_MAX_AGE:
        return None
    return row


def used_bytes(conn, month, now, stored):
    """Total que vale para o teto. Sem medição recente, é o cálculo antigo (`stored`)."""
    row = _fresh_measurement(conn, month, now)
    if not row:
        return stored
    measured = row['measured_bytes'] + row['measured_bytes'] * MEASURE_MARGIN_PERCENT // 100
    return measured + _usage_sum(conn, month, 'reserved_bytes', now - OPEN_RESERVATION_GRACE)


def _query_measured(month, today):
    """Bytes enviados pelo relé no mês (conta inteira) ou (None, motivo)."""
    token = _private_http.set(True)
    reason = 'transporte'
    try:
        response = httpx.post(
            ANALYTICS_URL, headers={'Authorization': 'Bearer ' + settings.cloudflare_analytics_api_token},
            json={'query': ANALYTICS_QUERY, 'variables': {
                'accountTag': settings.cloudflare_account_id, 'start': month.isoformat(), 'end': today.isoformat()}},
            timeout=5.0, follow_redirects=False)
        if response.status_code != 200:
            return None, f'http_{response.status_code}'
        reason = 'resposta_invalida'
        payload = response.json()
        if payload.get('errors'):
            return None, 'recusada'
        groups = payload['data']['viewer']['accounts'][0]['callsTurnUsageAdaptiveGroups']
        if groups == []:
            return None, 'sem_dados'
        value = groups[0]['sum']['egressBytes']
        if type(value) is not int or value < 0:
            return None, reason
        return value, None
    except Exception:
        return None, reason
    finally:
        _private_http.reset(token)


def refresh_measurement(now=None) -> bool:
    """Consulta a Cloudflare no máximo a cada 15 min. Chamar fora de transação (faz rede)."""
    if not measurement_enabled():
        return False
    now = now or timeutil.now()
    if _measure['attempt'] and now - _measure['attempt'] < MEASURE_EVERY:
        return False
    _measure['attempt'] = now
    month = _month(now)
    value, reason = _query_measured(month, now.astimezone(timezone.utc).date())
    with tx() as conn:
        reported = _usage_sum(conn, month, 'reported_bytes')
        if value == 0 and reported:
            value, reason = None, 'zero_com_uso'
        elif reason == 'sem_dados' and not reported:
            reason = None  # mês sem nenhum uso ainda: nada a medir, nada a avisar.
        if value is not None:
            _lock_month(conn, month)
            conn.execute('update turn_usage set measured_bytes=%s, measured_at=%s where month=%s', (value, now, month))
    _measure['error'] = reason
    if reason:
        log.warning('Medição TURN indisponível. motivo=%s', reason)
    return value is not None


def budget_status(conn, now=None) -> dict:
    """Situação do mês para o painel e para os avisos."""
    now = now or timeutil.now()
    month = _month(now)
    row = conn.execute('select bytes from turn_usage where month=%s', (month,)).fetchone()
    limit = settings.turn_monthly_limit_gb * 10**9
    used = used_bytes(conn, month, now, row['bytes'] if row else 0)
    free = max(0, limit - used)
    fresh = _fresh_measurement(conn, month, now)
    return {
        'enabled': enabled(), 'month': month.isoformat(), 'limit_bytes': limit, 'used_bytes': used, 'free_bytes': free,
        'reserved_bytes': _usage_sum(conn, month, 'reserved_bytes'),
        'reported_bytes': _usage_sum(conn, month, 'reported_bytes'),
        'measurement': 'off' if not measurement_enabled() else 'ok' if fresh else 'unavailable',
        'measured_bytes': fresh['measured_bytes'] if fresh else None,
        'measured_at': fresh['measured_at'] if fresh else None,
        'hours_left': round(free / (settings.turn_reserve_gb_per_hour * 10**9), 1),
        'resets_at': _next_month(now.astimezone(timezone.utc)),
    }


def _notify_admins(conn, key, situacao, detalhe):
    from .services import notifications
    admins = conn.execute("""select distinct u.id from users u
        join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null join roles ro on ro.id=ra.role_id
        where ro.code in ('admin','superadmin') and u.status='active' and u.deleted_at is null""").fetchall()
    for admin in admins:
        notifications.notify(conn, str(admin['id']), 'turn_budget_alert', {'situacao': situacao, 'detalhe': detalhe},
                             dedupe=f'{key}:{admin["id"]}', link='/admin')


def check_budget_alerts(now=None) -> None:
    """Um aviso em 70% e um no esgotamento por mês; um por dia se a medição parar."""
    if not enabled():
        return
    now = now or timeutil.now()
    with tx() as conn:
        status = budget_status(conn, now)
        limit, used, month = status['limit_bytes'], status['used_bytes'], status['month']
        if not limit:
            return
        summary = (f'Usado {used / 10**9:.0f} GB de {limit / 10**9:.0f} GB no mês; '
                   f'no pior caso restam {status["hours_left"]:.0f} h de sessão pelo relé.')
        # O sistema recusa quando a próxima hora não cabe, portanto antes dos 100%.
        if status['free_bytes'] < settings.turn_reserve_gb_per_hour * 10**9:
            _notify_admins(conn, f'turnfull:{month}', 'teto do mês esgotado',
                           summary + ' Novas sessões ficam só com conexão direta.')
        elif used * 10 >= limit * 7:
            _notify_admins(conn, f'turn70:{month}', '70% do teto do mês', summary)
        if status['measurement'] == 'unavailable' and _measure['error']:
            _notify_admins(conn, f'turnmeasure:{now.astimezone(timezone.utc).date()}', 'medição da Cloudflare parada',
                           f'Motivo: {_measure["error"]}. Voltou a valer o cálculo por reserva.')


def reserve_budget(conn, sid, now, end, *, spectator=False):
    """Reserva até o fim contratado + TTL, por mês UTC. Maior estimativa nunca é liberada por relato do cliente."""
    cursor = now.astimezone(timezone.utc)
    end = (end if spectator else max(end, now + timedelta(seconds=settings.turn_credential_ttl_s))).astimezone(timezone.utc)
    table, key = ("turn_spectator_usage", "grant_id") if spectator else ("turn_session_usage", "session_id")
    changes = []
    while cursor < end:
        month = _month(cursor)
        stop = min(end, _next_month(cursor))
        stored = _lock_month(conn, month)
        total = used_bytes(conn, month, timeutil.now(), stored)
        if spectator:
            conn.execute('insert into turn_spectator_usage(month, grant_id) values (%s,%s) on conflict do nothing', (month, sid))
            row = conn.execute('select * from turn_spectator_usage where month=%s and grant_id=%s', (month, sid)).fetchone()
        else:
            row = _session(conn, month, sid)
        start = max(cursor, row['reserved_until'] or cursor)
        estimate = math.ceil(max(0, (stop - start).total_seconds()) * (1 if spectator else settings.turn_reserve_gb_per_hour) * 10**9 / 3600)
        reserved = row['reserved_bytes'] + estimate
        delta = estimate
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
    if total and used_bytes(conn, _month(now), now, total['bytes']) >= settings.turn_monthly_limit_gb * 10**9:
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
    _session(conn, month, sid)
    # Card 422: o relato do navegador é só informativo. Nunca entra no total do mês,
    # senão um único POST esgotaria o teto para todos. O acumulado guardado também é
    # limitado à reserva da sessão, para não distorcer o painel.
    conn.execute('update turn_session_usage set reported_bytes=least(reported_bytes+%s, reserved_bytes) '
                 'where month=%s and session_id=%s',
                 (byte_count, month, sid))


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
