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
    select rf.id, rf.status, rf.amount_cents, rf.reason, coalesce(rf.incident_id, ob.incident_id) incident_id, rf.provider_refund_id,
           rf.created_at, rf.completed_at,
           pm.amount_cents paid_cents, pm.method, pm.provider, pm.provider_environment, pm.approved_at,
           pm.is_duplicate, cr.id cancellation_id, cr.decision_notes,
           -- já devolvido por estornos anteriores a este, para o comprovante fechar
           (select coalesce(sum(x.amount_cents),0) from refunds x where x.payment_id=pm.id
              and x.status in ('requested','processing','completed')
              and (x.created_at, x.id) < (rf.created_at, rf.id))::int earlier_cents,
           (select coalesce(sum(x.amount_cents),0) from refunds x where x.payment_id=pm.id
              and x.status in ('requested','processing','completed')
              and x.created_at < r.created_at)::int before_reschedule_cents,
           r.code reservation_code, r.status reservation_status, r.starts_at, r.minutes, r.price_cents,
           r.rescheduled_from,
           (select s.seconds_used from game_sessions s where s.reservation_id=r.id) seconds_used,
           g.title game_title
    from refunds rf
    join payments pm on pm.id=rf.payment_id
    left join cancellation_requests cr on cr.id=rf.cancellation_request_id
    left join refund_obligations ob on ob.id=rf.obligation_id
    left join service_incidents i on i.id=coalesce(rf.incident_id, ob.incident_id)
    -- O estorno fica na venda original; o comprovante é da reserva remarcada que o motivou.
    left join lateral (
        with recursive chain as (
            select x.id, x.created_at from reservations x where x.rescheduled_from=rf.reservation_id
            union select x.id, x.created_at from reservations x join chain c on x.rescheduled_from=c.id
        ) select c.id from chain c where rf.cancellation_request_id is null and coalesce(rf.incident_id, ob.incident_id) is null
            and rf.reason like %s and c.created_at<=rf.created_at
          order by c.created_at desc limit 1) leaf on true
    join reservations r on r.id=coalesce(cr.reservation_id, i.reservation_id, leaf.id, rf.reservation_id)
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


def _split(row: dict, kind: str) -> dict:
    """Para onde foi o que não volta neste estorno. As parcelas somam exatamente o valor pago."""
    rest = max(0, row['paid_cents'] - row['earlier_cents'] - row['amount_cents'])
    used = retained = other = 0
    if row['rescheduled_from']:      # na remarcada, o que não veio no crédito já tinha sido jogado
        used = min(rest, max(0, row['paid_cents'] - row['price_cents'] - row['before_reschedule_cents']))
        rest -= used
    if kind == 'platform_failure' and (row['seconds_used'] or row['rescheduled_from']):
        used, rest = used + rest, 0
    elif kind == 'cancellation' and row['reservation_status'] == 'cancelled':
        retained, rest = rest, 0
    else:
        other = rest
    return {'earlier_cents': row['earlier_cents'], 'used_cents': used, 'retained_cents': retained,
            'unrefunded_cents': other}


def _receipt(row: dict, today: date) -> dict:
    kind = _kind(row)
    due = deadline(row['created_at'])
    pending = row['status'] in ('requested', 'processing')
    used = row['seconds_used']
    return {
        'id': row['id'], 'protocol': protocol(row['id'], row['created_at']), 'status': row['status'],
        'kind': kind, 'rule': _rule(row, kind),
        'amount_cents': row['amount_cents'], 'paid_cents': row['paid_cents'], **_split(row, kind),
        'minutes_total': row['minutes'] if kind == 'platform_failure' else None,
        'minutes_used': used // 60 if kind == 'platform_failure' and used is not None else None,
        'reservation_code': row['reservation_code'], 'game_title': row['game_title'], 'starts_at': row['starts_at'],
        'purchased_at': row['approved_at'], 'requested_at': row['created_at'], 'completed_at': row['completed_at'],
        'method': row['method'], 'provider': row['provider'], 'provider_environment': row['provider_environment'],
        'provider_refund_id': row['provider_refund_id'],
        'deadline_on': due, 'overdue': pending and today > due,
    }


def for_player(conn, user_id, *, refund_id=None, reservation_id=None) -> list[dict]:
    clause, params = '', [_PLATFORM_REASON + '%', user_id]
    if refund_id:
        clause, params = 'and rf.id=%s', [*params, refund_id]
    elif reservation_id:
        clause, params = 'and r.id=%s', [*params, reservation_id]
    today = timeutil.local(timeutil.now()).date()
    rows = conn.execute(_RECEIPTS.format(filter=clause), params).fetchall()
    return [_receipt(row, today) for row in rows]


# Venda = reserva que tem o pagamento; `tree` junta as remarcações dela. Ausência fica de fora (card 654).
# Os fatos da árvore são agregados uma vez, sem reler `tree` a cada venda.
_SALES = """
    with recursive sale as (
        select r.id, r.starts_at, r.status, pm.id payment_id, pm.amount_cents paid_cents, pm.method,
               pm.provider, pm.provider_environment
        from reservations r join payments pm on pm.reservation_id=r.id
        where not pm.is_duplicate and pm.status in ('approved','refunded') and pm.amount_cents>0 and {owner}
    ), tree(root_id, id) as (
        select id, id from sale
        union select t.root_id, r.id from reservations r join tree t on r.rescheduled_from=t.id
    ), facts as (
        select t.root_id,
            bool_or(x.status='no_show' or coalesce(gs.end_reason='no_show', false)) no_show,
            bool_or(coalesce(gs.seconds_used,0)>0) played
        from tree t join reservations x on x.id=t.id left join game_sessions gs on gs.reservation_id=x.id
        group by t.root_id
    ), cancelled as (
        select distinct on (t.root_id) t.root_id, c.id, c.decision_notes
        from tree t join reservations x on x.id=t.id join cancellation_requests c on c.reservation_id=t.id
        where c.status='approved' and x.status='cancelled'
        order by t.root_id, c.created_at desc
    ), part as ({part})
    select s.*, coalesce(m.refund_cents,0)::int refund_cents, coalesce(m.pending,false) refund_pending,
        coalesce(m.platform_failure,false) platform_failure,
        -- última recusa ainda sem novo estorno: é dinheiro devido ao jogador, não retido
        coalesce((select f.amount_cents from refunds f where f.payment_id=s.payment_id and f.status='failed'
            and not exists (select 1 from refunds n where n.payment_id=s.payment_id and n.status<>'failed'
                            and n.created_at>f.created_at)
            order by f.created_at desc, f.id limit 1),0)::int failed_cents,
        cr.decision_notes, cr.id cancellation_id, f.played, coalesce(p.cents,0)::int part_cents
    from sale s
    join facts f on f.root_id=s.id
    left join cancelled cr on cr.root_id=s.id
    left join part p on p.root_id=s.id
    left join lateral (select
            sum(rf.amount_cents) filter (where rf.status<>'failed') refund_cents,
            bool_or(rf.status in ('requested','processing')) pending,
            bool_or(rf.status<>'failed' and (coalesce(rf.incident_id, ob.incident_id) is not null or rf.reason like %s)) platform_failure
        from refunds rf left join refund_obligations ob on ob.id=rf.obligation_id where rf.payment_id=s.payment_id) m on true
    where not f.no_show and (cr.id is not null or coalesce(m.refund_cents,0)>0)
    order by s.starts_at desc, s.id limit 50"""

_OWNER_PART = """select t.root_id, sum(st.owner_cents) cents from tree t
    join owner_settlements st on st.reservation_id=t.id
    where st.owner_user_id=%s and st.status not in ('rejected','cancelled') group by t.root_id"""
_STREAMER_PART = """select c.reservation_id root_id, sum(c.amount_cents) cents from streamer_commissions c
    where c.streamer_id=%s and c.status not in ('rejected','cancelled','expired') group by c.reservation_id"""


def _happened(row: dict) -> str:
    message = _automatic_message(row['decision_notes'])
    if message:
        # Decide pela faixa gravada na decisão, não pelo que sobrou do pagamento.
        if 'ficam retidos' in message:
            return 'Jogador cancelou em cima da hora'
        if message.startswith('Reserva ligada a uma falha da plataforma'):
            return 'Falha da plataforma: sessão remarcada cancelada'
        if 'até 7 dias' in message:
            return 'Desistência em até 7 dias'
        if 'pelo menos' in message:
            return 'Jogador cancelou com antecedência'
        return 'Jogador cancelou a reserva'
    if row['cancellation_id']:
        return 'Cancelamento analisado pela equipe'
    return 'Falha da plataforma' if row['platform_failure'] else 'Devolução ao jogador'


def _sale(row: dict) -> dict:
    failed = min(row['failed_cents'], max(0, row['paid_cents'] - row['refund_cents']))
    left = max(0, row['paid_cents'] - row['refund_cents'] - failed)
    # Tempo jogado não é valor retido; sem cancelamento, o restante continua sendo da própria venda.
    used = left if row['played'] else 0
    kept = max(0, left - row['part_cents']) if row['cancellation_id'] and not row['played'] else 0
    # Sem o identificador do jogador nem o código da reserva: quem recebe só precisa dos valores.
    return {
        'what': _happened(row), 'starts_at': row['starts_at'], 'sale_cents': row['paid_cents'],
        'part_cents': row['part_cents'], 'platform_cents': kept, 'used_cents': used,
        'refund_cents': row['refund_cents'], 'refund_failed_cents': failed, 'refund_pending': row['refund_pending'],
        'method': row['method'], 'provider': row['provider'], 'provider_environment': row['provider_environment'],
    }


def _sales(conn, owner_clause: str, part: str, key) -> list[dict]:
    query = _SALES.format(owner=owner_clause, part=part)
    rows = conn.execute(query, (key, key, _PLATFORM_REASON + '%')).fetchall()
    return [_sale(row) for row in rows]


def for_owner(conn, owner_user_id) -> list[dict]:
    return _sales(conn, 'r.owner_user_id=%s', _OWNER_PART, owner_user_id)


def for_streamer(conn, streamer_id) -> list[dict]:
    return _sales(conn, 'exists (select 1 from coupon_redemptions c where c.reservation_id=r.id and c.streamer_id=%s)',
                  _STREAMER_PART, streamer_id)
