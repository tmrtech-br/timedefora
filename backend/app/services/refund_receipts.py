"""Card 657 (pacote 4): comprovante de reembolso do jogador e venda com reembolso de quem recebe.

Só leitura. O protocolo sai do identificador do próprio estorno (não há coluna nem sequência).
"""
from datetime import date, timedelta

from ..core import timeutil

REFUND_BUSINESS_DAYS = 5
_AUTOMATIC_NOTE = 'Aprovado automaticamente pela política comercial. '
_PLATFORM_REASON = 'Falha da plataforma'
# Feriados nacionais de data fixa (mês, dia); os móveis saem da Páscoa.
_FIXED_HOLIDAYS = {(1, 1), (4, 21), (5, 1), (9, 7), (10, 12), (11, 2), (11, 15), (11, 20), (12, 25)}


def protocol(refund_id, created_at) -> str:
    return f'RB-{timeutil.local(created_at).year}-{refund_id.hex[:10].upper()}'


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    w = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    month, day = divmod(h + w - 7 * ((a + 11 * h + 22 * w) // 451) + 114, 31)
    return date(year, month, day + 1)


def _business_day(day: date) -> bool:
    if day.weekday() >= 5 or (day.month, day.day) in _FIXED_HOLIDAYS:
        return False
    # Carnaval (segunda e terça), Sexta-feira Santa e Corpus Christi: sem expediente bancário.
    return (day - _easter(day.year)).days not in (-48, -47, -2, 60)


def deadline(requested_at) -> date:
    day = timeutil.local(requested_at).date()
    left = REFUND_BUSINESS_DAYS
    while left:
        day += timedelta(days=1)
        left -= _business_day(day)
    return day


_RECEIPTS = """
    select rf.id, rf.status, rf.amount_cents, rf.reason, rf.incident_id, rf.provider_refund_id,
           rf.created_at, rf.completed_at,
           pm.amount_cents paid_cents, pm.method, pm.provider, pm.provider_environment, pm.approved_at,
           pm.is_duplicate, cr.id cancellation_id, cr.decision_notes,
           (select coalesce(sum(x.amount_cents),0) from refunds x where x.payment_id=pm.id
              and x.status in ('requested','processing','completed'))::int committed_cents,
           r.code reservation_code, r.status reservation_status, r.starts_at, r.minutes,
           (select s.seconds_used from game_sessions s where s.reservation_id=r.id) seconds_used,
           g.title game_title
    from refunds rf
    join payments pm on pm.id=rf.payment_id
    left join cancellation_requests cr on cr.id=rf.cancellation_request_id
    -- reposição cancelada: o estorno é da venda original, mas o comprovante é da reserva cancelada
    join reservations r on r.id=coalesce(cr.reservation_id, rf.reservation_id)
    join games g on g.id=r.game_id
    where pm.user_id=%s {filter}
    order by rf.created_at desc, rf.id limit 100"""


def _kind(row: dict) -> str:
    if row['cancellation_id']:
        return 'cancellation'
    if row['incident_id'] or (row['reason'] or '').startswith(_PLATFORM_REASON):
        return 'platform_failure'
    return 'other'


def _automatic_message(notes: str | None) -> str | None:
    return notes[len(_AUTOMATIC_NOTE):] if (notes or '').startswith(_AUTOMATIC_NOTE) else None


def _rule(row: dict, kind: str) -> str:
    # Só textos do sistema: o motivo e as notas escritos pela equipe não saem no comprovante.
    if kind == 'cancellation':
        return _automatic_message(row['decision_notes']) or 'Devolução aprovada pela equipe após análise do pedido.'
    if kind == 'platform_failure':
        return 'Devolução por falha da plataforma.'
    if row['is_duplicate']:
        return 'Pagamento em duplicidade ou fora do prazo.'
    return 'Devolução feita pela equipe ou pelo sistema.'


def _receipt(row: dict, today: date) -> dict:
    kind = _kind(row)
    kept = None
    if kind == 'platform_failure' or (kind == 'cancellation' and row['reservation_status'] == 'cancelled'):
        kept = max(0, row['paid_cents'] - row['committed_cents'])
    due = deadline(row['created_at'])
    pending = row['status'] in ('requested', 'processing')
    used = row['seconds_used']
    return {
        'id': row['id'], 'protocol': protocol(row['id'], row['created_at']), 'status': row['status'],
        'kind': kind, 'rule': _rule(row, kind),
        'amount_cents': row['amount_cents'], 'paid_cents': row['paid_cents'], 'retained_cents': kept,
        'minutes_total': row['minutes'] if kind == 'platform_failure' else None,
        'minutes_used': used // 60 if kind == 'platform_failure' and used is not None else None,
        'reservation_code': row['reservation_code'], 'game_title': row['game_title'], 'starts_at': row['starts_at'],
        'purchased_at': row['approved_at'], 'requested_at': row['created_at'], 'completed_at': row['completed_at'],
        'method': row['method'], 'provider': row['provider'], 'provider_environment': row['provider_environment'],
        'provider_refund_id': row['provider_refund_id'],
        'deadline_on': due, 'overdue': pending and today > due,
    }


def for_player(conn, user_id, *, refund_id=None, reservation_id=None) -> list[dict]:
    clause, params = '', [user_id]
    if refund_id:
        clause, params = 'and rf.id=%s', [user_id, refund_id]
    elif reservation_id:
        clause, params = 'and r.id=%s', [user_id, reservation_id]
    today = timeutil.local(timeutil.now()).date()
    rows = conn.execute(_RECEIPTS.format(filter=clause), params).fetchall()
    return [_receipt(row, today) for row in rows]


# Venda = reserva que tem o pagamento; `tree` junta as remarcações dela. Ausência fica de fora (card 654).
_SALES = """
    with recursive sale as (
        select r.id, r.starts_at, r.status, pm.id payment_id, pm.amount_cents paid_cents, pm.method,
               pm.provider, pm.provider_environment
        from reservations r join payments pm on pm.reservation_id=r.id
        where not pm.is_duplicate and pm.status in ('approved','refunded') and pm.amount_cents>0 and {owner}
    ), tree(root_id, id) as (
        select id, id from sale
        union select t.root_id, r.id from reservations r join tree t on r.rescheduled_from=t.id
    )
    select s.*,
        (select coalesce(sum(rf.amount_cents),0) from refunds rf where rf.payment_id=s.payment_id
           and rf.status in ('requested','processing','completed'))::int refund_cents,
        exists (select 1 from refunds rf where rf.payment_id=s.payment_id
           and rf.status in ('requested','processing')) refund_pending,
        cr.decision_notes, cr.id cancellation_id,
        exists (select 1 from refunds rf where rf.payment_id=s.payment_id and rf.status<>'failed'
           and (rf.incident_id is not null or rf.reason like %s)) platform_failure,
        ({part})::int part_cents
    from sale s
    left join lateral (select c.id, c.decision_notes from cancellation_requests c join tree t on t.id=c.reservation_id
        join reservations x on x.id=c.reservation_id
        where t.root_id=s.id and c.status='approved' and x.status='cancelled'
        order by c.created_at desc limit 1) cr on true
    where not exists (select 1 from tree t join reservations x on x.id=t.id
                      left join game_sessions gs on gs.reservation_id=x.id
                      where t.root_id=s.id and (x.status='no_show' or gs.end_reason='no_show'))
      and (cr.id is not null or exists (select 1 from refunds rf where rf.payment_id=s.payment_id
                                        and rf.status in ('requested','processing','completed')))
    order by s.starts_at desc, s.id limit 50"""

_OWNER_PART = """select coalesce(sum(st.owner_cents),0) from owner_settlements st join tree t on t.id=st.reservation_id
    where t.root_id=s.id and st.owner_user_id=%s and st.status not in ('rejected','cancelled')"""
_STREAMER_PART = """select coalesce(sum(c.amount_cents),0) from streamer_commissions c
    where c.reservation_id=s.id and c.streamer_id=%s and c.status not in ('rejected','cancelled','expired')"""


def _happened(row: dict, retained_after_refund: int) -> str:
    message = _automatic_message(row['decision_notes'])
    if message:
        if retained_after_refund:
            return 'Jogador cancelou em cima da hora'
        return 'Desistência em até 7 dias' if 'até 7 dias' in message else 'Jogador cancelou com antecedência'
    if row['cancellation_id']:
        return 'Cancelamento analisado pela equipe'
    return 'Falha da plataforma' if row['platform_failure'] else 'Devolução ao jogador'


def _sale(row: dict) -> dict:
    left = max(0, row['paid_cents'] - row['refund_cents'])
    # Sem o identificador do jogador nem o código da reserva: quem recebe só precisa dos valores.
    return {
        'what': _happened(row, left), 'starts_at': row['starts_at'], 'sale_cents': row['paid_cents'],
        'part_cents': row['part_cents'], 'platform_cents': max(0, left - row['part_cents']),
        'refund_cents': row['refund_cents'], 'refund_pending': row['refund_pending'],
        'method': row['method'], 'provider': row['provider'], 'provider_environment': row['provider_environment'],
    }


def _sales(conn, owner_clause: str, part: str, key) -> list[dict]:
    query = _SALES.format(owner=owner_clause, part=part)
    rows = conn.execute(query, (key, _PLATFORM_REASON + '%', key)).fetchall()
    return [_sale(row) for row in rows]


def for_owner(conn, owner_user_id) -> list[dict]:
    return _sales(conn, 'r.owner_user_id=%s', _OWNER_PART, owner_user_id)


def for_streamer(conn, streamer_id) -> list[dict]:
    return _sales(conn, 'exists (select 1 from coupon_redemptions c where c.reservation_id=r.id and c.streamer_id=%s)',
                  _STREAMER_PART, streamer_id)
