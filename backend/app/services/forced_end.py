"""Card 475: pagamento devolvido por inteiro (painel, incidente ou provedor) encerra a partida conectada.
Card 483: o minuto só começa quando o provedor confirma a devolução (ou a contestação).

O prazo fica em game_sessions.forced_end_at, então sobrevive a reinício da API. Quem encerra é o worker;
o servidor também recusa controle e reentrada depois do prazo. Estorno parcial e pagamento duplicado não agendam.
"""
import threading
from datetime import timedelta

from ..core import timeutil
from ..core.db import after_commit, audit_event
from ..core.errors import conflict
from . import preparation
from .console_reconnect import lock_session

DELAY = timedelta(seconds=60)

wake = threading.Event()   # acorda o worker para agendar a espera pelo novo prazo
_next_deadline = None

# A reserva remarcada é paga pela reserva de origem: o pagamento vale para toda a cadeia.
_TREE = """with recursive tree as (
    select id from reservations where id=%s
    union select r.id from reservations r join tree t on r.rescheduled_from=t.id)"""
_CHAIN = """with recursive chain as (
    select id, rescheduled_from from reservations where id=%s
    union select r.id, r.rescheduled_from from reservations r join chain c on r.id=c.rescheduled_from)"""


def returned_payment(conn, reservation_id):
    """Pagamento principal revertido, ou com estornos comprometidos que somam o valor pago."""
    return conn.execute(_CHAIN + """
        select p.id, p.status from payments p
        left join refunds rf on rf.payment_id=p.id and rf.status in ('requested','processing','completed')
        where p.reservation_id in (select id from chain) and not p.is_duplicate
          and p.status in ('approved','refunded','charged_back')
        group by p.id, p.status, p.amount_cents
        having p.status <> 'approved' or coalesce(sum(rf.amount_cents),0) >= p.amount_cents
        limit 1""", (reservation_id,)).fetchone()


def _open_sessions(conn, reservation_id):
    return conn.execute(_TREE + """
        select id from game_sessions where reservation_id in (select id from tree)
          and status in ('ready','active') order by id""", (reservation_id,)).fetchall()


def sync(conn, reservation_id, source: str, by_user=None) -> None:
    """Agenda o encerramento quando a devolução total é confirmada. Estorno só pedido ou sem resposta não agenda.

    O chamador já travou a reserva. Repetir a chamada não reinicia o minuto.
    """
    for row in _open_sessions(conn, reservation_id):
        s = lock_session(conn, row['id'])
        if not s or s['status'] not in ('ready', 'active'):
            continue
        now = timeutil.now()
        payment = returned_payment(conn, s['reservation_id'])
        connected = s['status'] == 'active' and s['first_connected_at'] is not None
        if payment and payment['status'] != 'approved' and connected and s['forced_end_at'] is None:
            reservation = conn.execute('select rescheduled_from, code from reservations where id=%s', (s['reservation_id'],)).fetchone()
            if reservation and reservation['rescheduled_from']:
                audit_event(conn, 'payment.reversed_active_session', 'payments', payment['id'],
                            details={'reservation_id': str(s['reservation_id']), 'source': source})
                preparation.notify_staff(conn, 'staff_incident', {'incidente': 'Pagamento revertido com sessão em andamento',
                    'detalhe': f"Reserva {reservation['code']}: a sessão em andamento permanece ativa."},
                    dedupe=f"replacement-active-reversed:{payment['id']}:{s['id']}", link='/admin/sessoes')
                continue
            _schedule(conn, s, payment, source, by_user, now + DELAY)


def _schedule(conn, s, payment, source, by_user, deadline) -> None:
    conn.execute('update game_sessions set forced_end_at=%s where id=%s', (deadline, s['id']))
    conn.execute("insert into session_events(session_id, event_type) values (%s,'refund_end_scheduled')", (s['id'],))
    details = {'reservation_id': str(s['reservation_id']), 'payment_id': str(payment['id']), 'status': payment['status'],
               'source': source, 'requested_by': str(by_user) if by_user else None, 'forced_end_at': deadline.isoformat()}
    audit_event(conn, 'session.refund_end_scheduled', 'game_sessions', s['id'], details=details)
    audit_event(conn, 'payment.reversed_active_session', 'payments', payment['id'], details=details)
    code = conn.execute('select code from reservations where id=%s', (s['reservation_id'],)).fetchone()['code']
    cause = 'contestado (chargeback)' if payment['status'] == 'charged_back' else 'estornado'
    preparation.notify_staff(conn, 'staff_incident', {
        'incidente': f'Pagamento {cause} com sessão em andamento',
        'detalhe': f'Reserva {code}. O jogador foi avisado e a sessão será encerrada em 1 minuto'},
        dedupe=f"payment-reversed-active:{payment['id']}:{int(deadline.timestamp())}", link='/admin/sessoes')
    after_commit(conn, wake.set)


def require_confirmation(conn, payment_id, amount_cents: int, confirmed: bool) -> None:
    """409 quando este estorno completa o valor e há partida conectada ainda sem prazo. Chamar com a reserva travada."""
    if confirmed:
        return
    p = conn.execute('select * from payments where id=%s', (payment_id,)).fetchone()
    if not p or p['is_duplicate'] or p['status'] != 'approved':
        return
    done = conn.execute("""select coalesce(sum(amount_cents),0) s from refunds
                           where payment_id=%s and status in ('requested','processing','completed')""",
                        (payment_id,)).fetchone()['s']
    if done + amount_cents < p['amount_cents']:
        return
    live = conn.execute(_TREE + """
        select r.code, u.username, g.title, c.name console_name, s.contract_ends_at from game_sessions s
        join reservations r on r.id=s.reservation_id join users u on u.id=s.user_id
        join games g on g.id=r.game_id join consoles c on c.id=s.console_id
        where s.reservation_id in (select id from tree) and s.status='active'
          and r.rescheduled_from is null and s.first_connected_at is not null and s.forced_end_at is null
        limit 1""", (p['reservation_id'],)).fetchone()
    if live:
        raise conflict('active_session_confirmation_required',
                       'Há uma partida em andamento. Confirme que o estorno vai encerrá-la 1 minuto depois de confirmado.',
                       session={**live, 'contract_ends_at': live['contract_ends_at'].isoformat()})


def end_due(conn, now) -> int:
    """Passo do worker: encerra o que venceu, mesmo com o console fora do ar, e guarda o próximo prazo."""
    global _next_deadline
    from . import sessions
    from .payments import _close_reversed_reservation
    rows = conn.execute("""select id, forced_end_at from game_sessions
                           where forced_end_at is not null and status in ('ready','active')
                           order by forced_end_at""").fetchall()
    _next_deadline = next((r['forced_end_at'] for r in rows if r['forced_end_at'] > now), None)
    ended = 0
    for row in rows:
        from . import worker_isolation
        with worker_isolation.item(conn, 'sessão', row['id']):
            if row['forced_end_at'] > now:
                break
            s = lock_session(conn, row['id'], skip_locked=True)
            if not s or s['status'] not in ('ready', 'active') or not s['forced_end_at'] or s['forced_end_at'] > now:
                continue
            if s['first_connected_at'] is None:   # a entrada falhou: ninguém chegou a jogar
                conn.execute('update game_sessions set forced_end_at=null where id=%s', (s['id'],))
                payment = returned_payment(conn, s['reservation_id'])
                if payment and payment['status'] != 'approved':
                    r = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
                    _close_reversed_reservation(conn, r, 'refunded' if payment['status'] == 'refunded' else 'cancelled',
                                                'Pagamento revertido')
                continue
            sessions.end_session(conn, s, 'admin')
            ended += 1
    return ended


def wait_seconds(interval: float) -> float:
    """Espera do worker: nunca além do próximo prazo agendado."""
    if _next_deadline is None:
        return interval
    return max(1.0, min(interval, (_next_deadline - timeutil.now()).total_seconds()))
