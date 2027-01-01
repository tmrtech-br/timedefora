"""Critério conservador de liberação de uma obrigação financeira."""


def may_release(amount_due, attempts, manual_resolution, active_reversal):
    """Avalia somente tentativas previamente vinculadas à mesma obrigação."""
    if not isinstance(amount_due, int) or isinstance(amount_due, bool) or amount_due <= 0 or active_reversal is not False:
        return False
    confirmed = {}
    for attempt in attempts:
        status = attempt.get('status')
        amount = attempt.get('amount_cents')
        if status not in ('requested', 'processing', 'failed', 'completed'):
            return False
        if status in ('requested', 'processing'):
            return False
        if status == 'completed':
            provider_id = attempt.get('provider_refund_id')
            if not provider_id or not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
                return False
            if provider_id in confirmed and confirmed[provider_id] != amount:
                return False
            confirmed[provider_id] = amount
    return manual_resolution is True or sum(confirmed.values()) >= amount_due



def for_new_attempt(conn, payment, amount, *, incident_id=None, claimant_id=None, obligation_id=None, due_amount=None, available_amount=None):
    """Cria ou vincula a obrigação sob a trava já adquirida do pagamento."""
    from ..core.db import insert
    from ..core.errors import conflict

    if due_amount is not None and due_amount < amount:
        raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
    reservation_id = claimant_id or payment['reservation_id']
    if incident_id:
        incident = conn.execute('select reservation_id from service_incidents where id=%s for update', (incident_id,)).fetchone()
        if not incident or not incident['reservation_id']:
            raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
        reservation_id = incident['reservation_id']
    belongs = conn.execute('''with recursive tree(id) as (
        select id from reservations where id=%s
        union select r.id from reservations r join tree t on r.rescheduled_from=t.id)
        select 1 from tree where id=%s''', (payment['reservation_id'], reservation_id)).fetchone()
    if not belongs:
        raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
    obligation = None
    if obligation_id:
        obligation = conn.execute('select * from refund_obligations where id=%s for update', (obligation_id,)).fetchone()
        if (not obligation or str(obligation['payment_id']) != str(payment['id'])
                or str(obligation['reservation_id']) != str(reservation_id)
                or str(obligation['incident_id']) != str(incident_id)):
            raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
    elif incident_id:
        obligation = conn.execute('select * from refund_obligations where incident_id=%s for update', (incident_id,)).fetchone()
        if obligation and (str(obligation['payment_id']) != str(payment['id'])
                           or str(obligation['reservation_id']) != str(reservation_id)):
            raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
    if obligation and due_amount is not None and due_amount != obligation['amount_due_cents']:
        raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
    if not obligation:
        if due_amount is not None and available_amount is not None and due_amount > available_amount:
            raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
        if str(reservation_id) != str(payment['reservation_id']):
            from . import refund_policy
            reservation = conn.execute('select * from reservations where id=%s', (reservation_id,)).fetchone()
            source, credit = refund_policy.balance(conn, reservation)
            if not source or str(source['id']) != str(payment['id']) or (due_amount or amount) > credit:
                raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
        if incident_id and conn.execute('select 1 from refunds where incident_id=%s and obligation_id is null',
                                        (incident_id,)).fetchone():
            raise conflict('refund_obligation_ambiguous', 'O reembolso está em análise pela equipe.')
        obligation = insert(conn, 'refund_obligations', {'payment_id': payment['id'],
            'reservation_id': reservation_id, 'incident_id': incident_id, 'amount_due_cents': due_amount or amount})
    if conn.execute('select id from refund_obligation_resolutions where obligation_id=%s', (obligation['id'],)).fetchone():
        raise conflict('refund_obligation_in_progress', 'O reembolso está em análise pela equipe.')
    totals = conn.execute('''select coalesce(sum(amount_cents) filter (where status='completed'),0) confirmed,
        coalesce(bool_or(status in ('requested','processing')),false) pending
        from refunds where obligation_id=%s''', (obligation['id'],)).fetchone()
    if totals['pending'] or amount + totals['confirmed'] > obligation['amount_due_cents']:
        raise conflict('refund_obligation_in_progress', 'O reembolso está em análise pela equipe.')
    return obligation


def lock_chain(conn, reservation_id):
    """Trava a árvore de remarcações e pagamentos em ordem determinística."""
    from ..core.errors import conflict
    current = reservation_id
    seen = set()
    while current:
        if str(current) in seen:
            raise conflict('refund_chain_uncertain', 'Sua reserva está em análise. Fale com o suporte.')
        seen.add(str(current))
        row = conn.execute('select id, rescheduled_from from reservations where id=%s', (current,)).fetchone()
        if not row:
            raise conflict('refund_chain_uncertain', 'Sua reserva está em análise. Fale com o suporte.')
        current = row['rescheduled_from']
    root = row['id']
    # Os escritores financeiros já travam a raiz primeiro; manter a mesma ordem.
    if not conn.execute('select id from reservations where id=%s for update', (root,)).fetchone():
        raise conflict('refund_chain_uncertain', 'Sua reserva está em análise. Fale com o suporte.')
    tree = conn.execute('''with recursive tree(id) as (
        select id from reservations where id=%s
        union select r.id from reservations r join tree t on r.rescheduled_from=t.id)
        select id from tree''', (root,)).fetchall()
    ids = [r['id'] for r in tree]
    if not seen.issubset({str(v) for v in ids}):
        raise conflict('refund_chain_uncertain', 'Sua reserva está em análise. Fale com o suporte.')
    locked = conn.execute('select * from reservations where id=any(%s) order by id for update', (ids,)).fetchall()
    if len(locked) != len(ids):
        raise conflict('refund_chain_uncertain', 'Sua reserva está em análise. Fale com o suporte.')
    latest = conn.execute('''with recursive tree(id) as (
        select id from reservations where id=%s
        union select r.id from reservations r join tree t on r.rescheduled_from=t.id)
        select id from tree''', (root,)).fetchall()
    if {str(r['id']) for r in latest} != {str(value) for value in ids}:
        raise conflict('refund_chain_uncertain', 'Sua reserva está em análise. Fale com o suporte.')
    payments = conn.execute('select * from payments where reservation_id=any(%s) and not is_duplicate order by id for update',
                            (ids,)).fetchall()
    return locked, payments


def chain_blocked(conn, reservation_id, *, include_original=False):
    """A chamada também serializa com alterações financeiras da árvore."""
    from ..core.errors import AppError
    try:
        reservations, payments = lock_chain(conn, reservation_id)
    except AppError as exc:
        if exc.code == 'refund_chain_uncertain':
            return True
        raise
    current = next((r for r in reservations if str(r['id']) == str(reservation_id)), None)
    if not current or (not include_original and not current['rescheduled_from']):
        return False
    payment_ids = [p['id'] for p in payments]
    if any(p['status'] in ('refunded', 'charged_back') for p in payments):
        return True
    if conn.execute('''select 1 from refund_external_uncertainties where payment_id=any(%s)
                       and cleared_at is null limit 1''', (payment_ids,)).fetchone():
        return True
    if conn.execute('''select 1 from refunds where payment_id=any(%s) and (obligation_id is null or legacy_uncertain) limit 1''',
                    (payment_ids,)).fetchone():
        return True
    obligations = conn.execute('select * from refund_obligations where payment_id=any(%s) order by id for update',
                               (payment_ids,)).fetchall()
    for obligation in obligations:
        attempts = conn.execute('select * from refunds where obligation_id=%s order by id for update',
                                (obligation['id'],)).fetchall()
        resolution = conn.execute('select 1 from refund_obligation_resolutions where obligation_id=%s',
                                  (obligation['id'],)).fetchone()
        if not may_release(obligation['amount_due_cents'], attempts, bool(resolution), False):
            return True
    return False


def retry_for_cancellation(conn, payment_id, reservation_id, amount):
    """Opção inequívoca para o usuário confirmar ao cancelar a mesma reserva."""
    if not payment_id or not amount:
        return None
    rows = conn.execute("""select ob.id from refund_obligations ob
        where ob.payment_id=%s and ob.reservation_id=%s and ob.incident_id is null
          and ob.amount_due_cents - coalesce((select sum(x.amount_cents) from refunds x
              where x.obligation_id=ob.id and x.status='completed'),0) = %s
          and exists (select 1 from refunds x where x.obligation_id=ob.id and x.status='failed')
          and not exists (select 1 from refunds x where x.obligation_id=ob.id and x.status in ('requested','processing'))
          and not exists (select 1 from refund_obligation_resolutions rs where rs.obligation_id=ob.id)
        order by ob.id limit 2""", (payment_id, reservation_id, amount)).fetchall()
    return str(rows[0]['id']) if len(rows) == 1 else None
