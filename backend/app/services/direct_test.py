"""Card 422 (parte 2): quando o teto do relé não cobre a venda, só vende para quem conecta direto.

Quem decide se conectou é o agente do console, nunca o navegador. O comprovante é
assinado, curto e preso à reserva, ao usuário e ao endereço de internet.
"""
import json
import math
import secrets
import uuid
from datetime import timedelta

from .. import turn
from ..config import settings
from ..core import security, timeutil
from ..core.db import tx
from ..core.errors import AppError, conflict, not_found
from ..gamebridge import AdapterError, get_adapter
from .consoles import console_ref

PROBE_TTL = timedelta(seconds=90)
PROOF_TTL = timedelta(minutes=10)
REFUND_REASON = 'Venda com conexão direta testada que não chegou a transmitir: falha da plataforma.'
_UNAVAILABLE = 'Não conseguimos testar agora. Tente em instantes.'


def required(conn, r, now=None) -> bool:
    """O orçamento livre do mês não cobre o que já foi vendido e ainda vai acontecer mais esta reserva?"""
    if not turn.enabled():
        return False
    now = now or timeutil.now()
    month = turn._month(r['starts_at'])
    start = now.replace(year=month.year, month=month.month, day=1, hour=0, minute=0, second=0, microsecond=0)
    row = conn.execute('select bytes from turn_usage where month=%s', (month,)).fetchone()
    used = turn.used_bytes(conn, month, now, row['bytes'] if row else 0)
    sold = conn.execute("""select coalesce(sum(minutes),0) as n from reservations where status='confirmed'
                           and ends_at > %s and starts_at >= %s and starts_at < %s and id <> %s""",
                        (now, start, turn._next_month(start), r['id'])).fetchone()['n']
    needed = math.ceil((int(sold) + r['minutes']) * settings.turn_reserve_gb_per_hour * 10**9 / 60)
    return settings.turn_monthly_limit_gb * 10**9 - used < needed


def stun_servers() -> list:
    result = []
    for server in settings.webrtc_ice_servers:
        value = server.get('urls')
        result += [{'urls': url} for url in ([value] if isinstance(value, str) else value or [])
                   if url.startswith('stun:')]
    return result


def _reservation(conn, user_id, rid):
    r = conn.execute('select * from reservations where id=%s', (rid,)).fetchone()
    if not r or str(r['user_id']) != str(user_id):
        raise not_found('Reserva não encontrada.')
    if r['status'] != 'pending_payment' or r['hold_expires_at'] <= timeutil.now():
        raise conflict('hold_expired', 'Esta reserva provisória expirou. Faça uma nova reserva.')
    return r


def info(user, rid) -> dict:
    with tx() as conn:
        r = _reservation(conn, user.user_id, rid)
        return {'required': required(conn, r), 'ice_servers': stun_servers()}


def _agent(user_id, rid):
    with tx() as conn:
        r = _reservation(conn, user_id, rid)
        ref = console_ref(conn, r['console_id'])
    return ref, get_adapter(ref.method)


def _call(adapter, ref, action, payload):
    try:
        return adapter.direct_probe(ref, action, payload)
    except AdapterError:
        raise AppError(503, 'direct_test_unavailable', _UNAVAILABLE) from None


def _seal(kind, rid, user_id, ip, ttl, **extra) -> str:
    return security.encrypt(json.dumps({'kind': kind, 'rid': str(rid), 'uid': str(user_id), 'ip': ip,
                                        'expires': (timeutil.now() + ttl).timestamp(), **extra}))


def _open(token, kind, rid, user_id, ip) -> dict | None:
    if not isinstance(token, str) or not 0 < len(token) <= 2048:
        return None
    try:
        data = json.loads(security.decrypt(token))
        if (data['kind'] != kind or data['rid'] != str(rid) or data['uid'] != str(user_id) or data['ip'] != ip
                or data['expires'] <= timeutil.now().timestamp()):
            return None
        return data
    except Exception:
        return None


def start(user, rid, sdp: str, ip: str) -> dict:
    security.rate_limit(f'direct-test:{user.user_id}', 10, 600)
    ref, adapter = _agent(user.user_id, rid)
    supported = getattr(adapter, 'direct_probe_supported', None)
    if not callable(supported) or supported(ref) is not True:
        raise AppError(503, 'direct_test_unavailable', _UNAVAILABLE)
    probe_id, nonce = str(uuid.uuid4()), secrets.token_urlsafe(18)
    answer = _call(adapter, ref, 'offer', {'probe_id': probe_id, 'sdp': sdp}).get('sdp')
    if not isinstance(answer, str) or not answer:
        raise AppError(503, 'direct_test_unavailable', _UNAVAILABLE)
    return {'answer': answer, 'nonce': nonce,
            'probe': _seal('probe', rid, user.user_id, ip, PROBE_TTL, pid=probe_id, nonce=nonce)}


def confirm(user, rid, probe: str, ip: str) -> dict:
    security.rate_limit(f'direct-confirm:{user.user_id}', 90, 600)
    data = _open(probe, 'probe', rid, user.user_id, ip)
    if not data:
        raise conflict('direct_test_expired', 'O teste expirou. Teste novamente.')
    ref, adapter = _agent(user.user_id, rid)
    status = _call(adapter, ref, 'status', {'probe_id': data['pid']})
    if status.get('connected') is not True or status.get('received') != data['nonce']:
        raise conflict('direct_test_pending', 'A conexão direta ainda não foi confirmada.')
    return {'proof': _seal('proof', rid, user.user_id, ip, PROOF_TTL)}


def proof_valid(proof, rid, user_id, ip) -> bool:
    return _open(proof, 'proof', rid, user_id, ip) is not None


def require_for_checkout(conn, r, user_id, proof, ip) -> None:
    """Chamado por start_checkout com a reserva travada, antes de criar ou reaproveitar o pagamento."""
    if not required(conn, r):
        return
    if not proof_valid(proof, r['id'], user_id, ip):
        raise conflict('direct_connection_required', 'É preciso testar sua conexão antes de pagar. Nada foi cobrado.')
    conn.execute('update reservations set direct_only_sale=true where id=%s', (r['id'],))


def never_reached_player(conn, s) -> bool:
    """Sessão de venda em modo direto: o jogador tentou entrar e nenhum quadro chegou ao navegador?

    Tentativa = entrada registrada ('joined') ou pedido de entrada do próprio dono no horário pago,
    mesmo recusado. Sem nenhum dos dois, é ausência por vontade própria: sem devolução automática.
    """
    if get_adapter(s['adapter_method']).simulated:
        return False
    events = {e['event_type'] for e in conn.execute(
        "select distinct event_type from session_events where session_id=%s and event_type in ('joined','player_video')",
        (s['id'],)).fetchall()}
    if 'player_video' in events:
        return False
    if 'joined' in events:
        return True
    return conn.execute('select direct_join_attempt_at from reservations where id=%s',
                        (s['reservation_id'],)).fetchone()['direct_join_attempt_at'] is not None


def refund_failed_sale(conn, reservation_id, *, reason=REFUND_REASON,
                       problem='conexão direta vendida não transmitiu', dedupe='direct-refund') -> bool:
    """Devolve o que foi pago; se não der, a equipe é avisada e o encerramento segue.

    True quando há estorno pedido ou já existente; nunca pede duas vezes o mesmo valor.
    """
    import logging
    from . import payments, preparation, recovery
    r = conn.execute('select * from reservations where id=%s', (reservation_id,)).fetchone()
    try:
        with conn.transaction():
            paid = recovery._paid(conn, r)
            if not paid:
                return False
            done = conn.execute("""select coalesce(sum(amount_cents),0) as n from refunds where payment_id=%s
                                   and status in ('requested','processing','completed')""", (paid['id'],)).fetchone()['n']
            root = recovery._root(conn, r)['minutes']
            amount = min(math.ceil(paid['amount_cents'] * r['minutes'] / root), paid['amount_cents'] - int(done))
            if amount > 0:
                payments.create_refund(conn, paid['id'], amount, reason, None)
        return amount > 0 or int(done) > 0
    except Exception:
        logging.getLogger(__name__).exception('Falha ao pedir o estorno da venda em modo direto.')
        preparation.notify_staff(conn, 'staff_incident', {
            'incidente': 'Estorno automático não saiu',
            'detalhe': f"Reserva {r['code']}: {problem}. Estornar manualmente."},
            dedupe=f'{dedupe}:{reservation_id}', link='/admin/reservas')
        return False
