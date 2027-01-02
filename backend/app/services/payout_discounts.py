"""Card 661: descontos no repasse Pix de proprietário e streamer (aviso, contestação, decisão e compensação).

Nada aqui move dinheiro: o desconto só muda o valor líquido do repasse que a equipe registra.
Ordem de travas: as do repasse (prazo, reserva, repasse, apuração) primeiro e a da pessoa beneficiária por último.

Ganchos dos pacotes seguintes: `register_portal_notice` (aviso visível no portal) e `register_email_sent`
(e-mail aceito para envio). Sem os dois o prazo não começa e nada é descontado.
"""
from __future__ import annotations

from datetime import date, datetime

from ..core import timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.errors import conflict, not_found, unprocessable
from .payout_discount_rules import can_contest, contest_due, decision_due, next_status, plan
from .settings_store import get_settings

_BENEFICIARY = {'owner': 'owner_user_id', 'streamer': 'streamer_id'}
_MINE = '''(d.owner_user_id=%(user)s
    or d.streamer_id in (select id from streamers where user_id=%(user)s))'''


def lock(conn, kind: str, beneficiary_id) -> None:
    """Serializa tudo o que muda o saldo de uma pessoa."""
    conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 661))', (f'{kind}:{beneficiary_id}',))


def _holidays(conn) -> set[date]:
    """Calendário de feriados nacionais já usado pela análise de comissões."""
    value = get_settings(conn).get('streamer_review_holidays')
    try:
        return {date.fromisoformat(v) for v in value or []}
    except (TypeError, ValueError):
        return set()        # calendário ilegível: nenhum prazo é calculado


def _event(conn, item_id, event: str, *, actor=None, cents=None, owner_payout_id=None, streamer_payout_id=None) -> None:
    insert(conn, 'payout_discount_events', {
        'discount_id': item_id, 'event': event, 'actor_user_id': actor, 'cents': cents,
        'owner_payout_id': owner_payout_id, 'streamer_payout_id': streamer_payout_id, 'occurred_at': timeutil.now()})


def _set(conn, item: dict, **values) -> dict:
    assignments = ', '.join(f'{column}=%({column})s' for column in values)   # colunas fixas no código
    conn.execute(f'update payout_discounts set {assignments} where id=%(id)s', {**values, 'id': item['id']})
    return {**item, **values}


def _sale(conn, reservation_id) -> list:
    """A venda: reserva original e remarcações, todas pagas pelo mesmo pagamento."""
    from .streamer_commissions import _chain

    root = one(conn, '''with recursive up as (
            select id, rescheduled_from from reservations where id=%s
            union select r.id, r.rescheduled_from from reservations r join up on r.id=up.rescheduled_from)
        select id from up where rescheduled_from is null''', (reservation_id,))
    if not root:
        raise not_found('Venda não encontrada.')
    return [root['id'], *(i for i in _chain(conn, root['id']) if i != root['id'])]


def _blocked(conn, reservation_id) -> bool:
    """Incidente, cancelamento ou remarcação em aberto: valor contestado não é liberado por prazo."""
    from .streamer_commissions import _facts

    chain = _sale(conn, reservation_id)
    facts = _facts(conn, chain[0], chain)
    return (any(i['resolved_at'] is None or i['owner_fault'] is None for i in facts['incidents'])
            or bool(facts['pending_cancel']) or facts['replacement'] in ('awaiting', 'undelivered'))


def _status_now(conn, item: dict, now: datetime) -> str:
    blocked = item['status'] == 'contested' and _blocked(conn, item['reservation_id'])
    return next_status(item, now, blocked=blocked)


def _refresh(conn, item: dict) -> dict:
    """Aplica o que os prazos já determinam. Chamar com a pessoa travada e a linha bloqueada."""
    now = timeutil.now()
    if item['status'] == 'pending_notice':
        due = contest_due(item['portal_visible_at'], item['email_sent_at'], _holidays(conn))
        if due:
            item = _set(conn, item, status='open', contest_due=due)
            _event(conn, item['id'], 'opened')
    elif item['status'] == 'contested' and item['decision_due'] is None:
        due = decision_due(item['contested_at'], _holidays(conn))
        if due:
            item = _set(conn, item, decision_due=due)
    status = _status_now(conn, item, now)
    if status != item['status']:
        item = _set(conn, item, status=status)
        _event(conn, item['id'], status)
    return item


def _locked(conn, item_id) -> dict:
    found = one(conn, '''select beneficiary_kind, coalesce(owner_user_id, streamer_id) beneficiary
                         from payout_discounts where id=%s''', (item_id,))
    if not found:
        raise not_found('Desconto não encontrado.')
    lock(conn, found['beneficiary_kind'], found['beneficiary'])
    return one(conn, 'select * from payout_discounts where id=%s for update', (item_id,))


def _items(conn, kind: str, beneficiary_id, *, for_update: bool = False) -> list[dict]:
    column = _BENEFICIARY[kind]
    suffix = ' for update' if for_update else ''
    return all_(conn, f'select * from payout_discounts where {column}=%s order by created_at, id{suffix}',
                (beneficiary_id,))


def _source_belongs(conn, source_type: str, source_id, chain: list) -> bool:
    queries = {
        'refund': '''select 1 from refunds rf join payments p on p.id=rf.payment_id
            where rf.id=%s and rf.status='completed' and not p.is_duplicate and p.reservation_id=any(%s)''',
        'payment_reversal': '''select 1 from payments p where p.id=%s and not p.is_duplicate
            and p.status in ('refunded','charged_back') and p.reservation_id=any(%s)''',
        'incident': 'select 1 from service_incidents i where i.id=%s and i.reservation_id=any(%s)',
    }
    return source_type in queries and bool(one(conn, queries[source_type], (source_id, chain)))


def _paid_cents(conn, kind: str, beneficiary_id, chain: list) -> int:
    """Quanto a pessoa já recebeu por esta venda (bruto)."""
    if kind == 'owner':
        sql = '''select coalesce(sum(p.amount_cents + p.discount_cents),0) n from owner_payouts p
            join owner_settlements st on st.id=p.settlement_id
            where p.owner_user_id=%s and st.reservation_id=any(%s) and p.status='paid' '''
    else:
        sql = '''select coalesce(sum(amount_cents),0) n from streamer_commissions
            where streamer_id=%s and reservation_id=any(%s) and status='paid' '''
    return one(conn, sql, (beneficiary_id, chain))['n']


def create(conn, *, beneficiary_kind: str, beneficiary_id, reservation_id, source_type: str, source_id,
           amount_cents: int, reason: str, by_user) -> tuple[dict, bool]:
    """Devolve (item, criado). Só para venda já paga: a que ainda não foi paga é recalculada pela apuração."""
    if beneficiary_kind not in _BENEFICIARY:
        raise unprocessable('validation_error', 'Beneficiário inválido.')
    if type(amount_cents) is not int or amount_cents <= 0:
        raise unprocessable('validation_error', 'Informe o valor em centavos, maior que zero.')
    reason = (reason or '').strip()
    if not 5 <= len(reason) <= 500:
        raise unprocessable('validation_error', 'Descreva o motivo em 5 a 500 caracteres.')
    column = _BENEFICIARY[beneficiary_kind]
    lock(conn, beneficiary_kind, beneficiary_id)
    chain = _sale(conn, reservation_id)
    if not _source_belongs(conn, source_type, source_id, chain):
        raise unprocessable('invalid_source', 'O evento informado não pertence a esta venda ou não está concluído.')
    existing = one(conn, f'''select * from payout_discounts where {column}=%s and source_type=%s and source_id=%s
                             and status<>'released' ''', (beneficiary_id, source_type, source_id))
    if existing:
        if existing['amount_cents'] != amount_cents or existing['reservation_id'] not in chain:
            raise conflict('discount_conflict', 'Este evento já tem um desconto com outros dados.')
        return existing, False
    paid = _paid_cents(conn, beneficiary_kind, beneficiary_id, chain)
    if not paid:
        raise conflict('sale_not_paid', 'Não há repasse pago desta venda para esta pessoa.')
    used = one(conn, f'''select coalesce(sum(case status when 'released' then 0 when 'decided' then approved_cents
                                                   else amount_cents end),0) n
                         from payout_discounts where {column}=%s and reservation_id=any(%s)''',
               (beneficiary_id, chain))['n']
    if amount_cents > paid - used:
        raise conflict('amount_exceeds_paid', 'O valor passa do que ainda pode ser descontado desta venda.',
                       available_cents=max(0, paid - used))
    item = insert(conn, 'payout_discounts', {
        'beneficiary_kind': beneficiary_kind, column: beneficiary_id, 'reservation_id': reservation_id,
        'source_type': source_type, 'source_id': source_id, 'reason': reason, 'amount_cents': amount_cents,
        'created_by': by_user, 'created_at': timeutil.now()})
    _event(conn, item['id'], 'created', actor=by_user, cents=amount_cents)
    audit_event(conn, 'payment.payout_discount_created', 'payout_discounts', item['id'],
                details={'reservation_id': str(reservation_id), 'amount_cents': amount_cents,
                         'source_type': source_type, 'source_id': str(source_id)})
    return item, True


def _register_notice(conn, item_id, column: str, event: str, at: datetime | None) -> dict:
    item = _locked(conn, item_id)
    if item[column] is None:
        item = _set(conn, item, **{column: at or timeutil.now()})
        _event(conn, item['id'], event)
    return _refresh(conn, item)


def register_portal_notice(conn, item_id, at: datetime | None = None) -> dict:
    """Gancho: o aviso ficou visível no portal. Vale a primeira vez."""
    return _register_notice(conn, item_id, 'portal_visible_at', 'portal_visible', at)


def register_email_sent(conn, item_id, at: datetime | None = None) -> dict:
    """Gancho: o e-mail do aviso foi enviado (falha de envio não chama; o reenvio chama quando der certo)."""
    return _register_notice(conn, item_id, 'email_sent_at', 'email_sent', at)


def contest(conn, item_id, *, user_id, text: str) -> dict:
    text = (text or '').strip()
    if not 5 <= len(text) <= 500:
        raise unprocessable('validation_error', 'Escreva a contestação em 5 a 500 caracteres.')
    mine = one(conn, f'''select 1 from payout_discounts d where d.id=%(id)s and d.portal_visible_at is not null
                         and {_MINE}''', {'id': item_id, 'user': user_id})
    if not mine:
        raise not_found('Desconto não encontrado.')
    item = _refresh(conn, _locked(conn, item_id))
    if item['status'] == 'contested':
        return item
    now = timeutil.now()
    if not can_contest(item, now):
        raise conflict('contest_window_closed', 'O prazo para contestar este desconto terminou.')
    item = _set(conn, item, status='contested', contested_at=now, contest_text=text,
                decision_due=decision_due(now, _holidays(conn)))
    _event(conn, item['id'], 'contested', actor=user_id)
    audit_event(conn, 'payment.payout_discount_contested', 'payout_discounts', item['id'])
    return item


def decide(conn, item_id, *, approved_cents: int, note: str, by_user) -> dict:
    """Aceita (valor cheio), reduz ou recusa (zero) o desconto contestado."""
    note = (note or '').strip()
    if not 5 <= len(note) <= 500:
        raise unprocessable('validation_error', 'Explique a decisão em 5 a 500 caracteres.')
    item = _refresh(conn, _locked(conn, item_id))
    if item['status'] == 'decided' and item['approved_cents'] == approved_cents:
        return item
    if item['status'] != 'contested':
        raise conflict('not_contested', 'Este desconto não está aguardando decisão.')
    if type(approved_cents) is not int or not 0 <= approved_cents <= item['amount_cents']:
        raise unprocessable('validation_error', 'O valor aprovado vai de zero até o valor do desconto.')
    item = _set(conn, item, status='decided', approved_cents=approved_cents, decided_at=timeutil.now(),
                decided_by=by_user, decision_text=note)
    _event(conn, item['id'], 'decided', actor=by_user, cents=approved_cents)
    audit_event(conn, 'payment.payout_discount_decided', 'payout_discounts', item['id'],
                details={'approved_cents': approved_cents, 'amount_cents': item['amount_cents']})
    return item


def preview(conn, kind: str, beneficiary_id, gross_cents: int) -> int:
    """Quanto o próximo repasse reteria (negativo: devolveria), sem gravar nada."""
    now = timeutil.now()
    items = [{**i, 'status': _status_now(conn, i, now)} for i in _items(conn, kind, beneficiary_id)]
    return sum(cents for _, cents in plan(items, gross_cents))


def apply(conn, kind: str, beneficiary_id, gross_cents: int, *, owner_payout_id=None,
          streamer_payout_id=None) -> int:
    """Registra no repasse o que foi retido ou devolvido e devolve o total (líquido = bruto - total).
    Chamar na mesma transação que marca o repasse como pago."""
    lock(conn, kind, beneficiary_id)
    items = [_refresh(conn, i) for i in _items(conn, kind, beneficiary_id, for_update=True)]
    applied = {i['id']: i['applied_cents'] for i in items}
    moves = plan(items, gross_cents)
    for item_id, cents in moves:
        conn.execute('update payout_discounts set applied_cents=%s where id=%s', (applied[item_id] + cents, item_id))
        _event(conn, item_id, 'applied' if cents > 0 else 'returned', cents=abs(cents),
               owner_payout_id=owner_payout_id, streamer_payout_id=streamer_payout_id)
        audit_event(conn, 'payment.payout_discount_applied', 'payout_discounts', item_id,
                    details={'cents': cents})
    return sum(cents for _, cents in moves)


def advance_due(limit: int = 500) -> int:
    """Job: confirma o que não foi contestado e libera o que passou do prazo de decisão. Repetível."""
    with tx() as conn:
        ids = [r['id'] for r in all_(conn, '''select id from payout_discounts
            where status in ('pending_notice','open','contested') and portal_visible_at is not null
            order by created_at limit %s''', (limit,))]
    changed = 0
    for item_id in ids:
        with tx() as conn:       # uma transação por item: uma falha não segura os demais
            item = _locked(conn, item_id)
            changed += _refresh(conn, item)['status'] != item['status']
    return changed


_PUBLIC = '''d.id, d.beneficiary_kind, d.reservation_id, r.code reservation_code, d.reason, d.amount_cents,
    d.status, d.approved_cents, d.applied_cents, d.contest_due, d.contested_at, d.contest_text, d.decision_due,
    d.decided_at, d.decision_text, d.portal_visible_at, d.created_at'''


def mine(conn, user_id) -> list[dict]:
    """O que a própria pessoa vê: só descontos já avisados no portal."""
    return all_(conn, f'''select {_PUBLIC} from payout_discounts d join reservations r on r.id=d.reservation_id
        where d.portal_visible_at is not null and {_MINE} order by d.created_at desc limit 200''', {'user': user_id})


def listing(conn) -> list[dict]:
    return all_(conn, f'''select {_PUBLIC}, d.owner_user_id, d.streamer_id, d.source_type, d.source_id,
               d.email_sent_at, d.created_by, d.decided_by
        from payout_discounts d join reservations r on r.id=d.reservation_id
        order by d.created_at desc limit 500''')


def export_for_user(conn, user_id) -> list[dict]:
    """Portabilidade (LGPD): os descontos da própria pessoa, sem dados da equipe."""
    return all_(conn, f'''select d.reason, d.amount_cents, d.status, d.approved_cents, d.applied_cents,
        d.contest_text, d.decision_text, d.created_at from payout_discounts d where {_MINE}
        order by d.created_at''', {'user': user_id})


def scrub_user(conn, user_id) -> None:
    """Exclusão de conta: apaga o texto livre da pessoa; valores e histórico ficam (obrigação financeira)."""
    conn.execute(f'update payout_discounts d set contest_text=null where d.contest_text is not null and {_MINE}',
                 {'user': user_id})
