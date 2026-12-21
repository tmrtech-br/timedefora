"""Apuração do proprietário após o encerramento da sessão."""
from ..core.db import audit_event, all_, one
from . import owner_payouts


def settlement_base(reservation) -> int:
    """Com cupom, o proprietário recebe sobre o preço cheio (o desconto sai da parte da plataforma).
    Sem cupom vale o total: a reposição gratuita de uma sessão tem desconto integral e não gera repasse."""
    return reservation['price_cents'] if reservation.get('coupon_id') else reservation['total_cents']


def refresh(conn, reservation_id) -> None:
    reservation = one(conn, '''
        select * from reservations
        where id=%s and owner_user_id is not null for update
    ''', (reservation_id,))
    if not reservation:
        return
    session = one(conn, 'select id, ended_at, end_reason from game_sessions where reservation_id=%s',
                  (reservation_id,))
    if not session or session['ended_at'] is None:
        return
    # Mesma ordem de mark_paid/dispatch: repasse antes da apuração.
    # A reserva já está bloqueada, serializando as conclusões de estorno.
    conn.execute('''select p.id from owner_payouts p
                    join owner_settlements st on st.id=p.settlement_id
                    where st.reservation_id=%s for update of p''', (reservation_id,)).fetchall()
    previous = one(conn, 'select id, status, owner_cents, hold_reason from owner_settlements where reservation_id=%s for update',
                   (reservation_id,))
    refunded = one(conn, '''
        select coalesce(sum(rf.amount_cents),0) refunded_cents
        from refunds rf join payments p on p.id=rf.payment_id
        where p.reservation_id=%s and not p.is_duplicate and rf.status='completed'
    ''', (reservation_id,))['refunded_cents']
    if previous and previous['status'] == 'paid':
        if refunded > 0:
            audit_event(conn, 'owner.settlement_paid_refund_after', 'owner_settlements', previous['id'],
                        details={'reservation_id': str(reservation_id),
                                 'owner_cents': previous['owner_cents'], 'refunded_cents': refunded})
        return
    if previous:
        # schedule_due pode ter criado um repasse enquanto esperávamos a apuração.
        # Não espera por esse novo repasse segurando a apuração (ordem inversa).
        # Em contenção, a transação aborta e o estorno idempotente pode ser retomado.
        conn.execute('''select id from owner_payouts where settlement_id=%s
                        for update nowait''', (previous['id'],)).fetchall()
    incidents = all_(conn, '''
        select resolved_at, owner_fault, owner_approved_cents from service_incidents
        where reservation_id=%s
    ''', (reservation_id,))
    pending_cancel = bool(conn.execute('''
        select 1 from cancellation_requests cr
        where cr.reservation_id=%s and (
            cr.status='requested' or (cr.status='approved' and (
                exists (select 1 from refunds rf join payments p on p.id=rf.payment_id
                    where p.reservation_id=cr.reservation_id and not p.is_duplicate
                      and rf.status in ('requested', 'processing'))
                or (coalesce(cr.refund_cents, (select max(p.amount_cents) from payments p
                    where p.reservation_id=cr.reservation_id and not p.is_duplicate), 0) > 0
                and not exists (
                    select 1 from refunds rf join payments p on p.id=rf.payment_id
                    where p.reservation_id=cr.reservation_id and not p.is_duplicate
                      and rf.status='completed' and rf.cancellation_request_id=cr.id
                      and rf.amount_cents >= coalesce(cr.refund_cents, p.amount_cents)
                )
                and not exists (
                    select 1 from payments p where p.reservation_id=cr.reservation_id
                      and not p.is_duplicate and p.amount_cents <= (
                          select coalesce(sum(rf.amount_cents),0) from refunds rf
                          where rf.payment_id=p.id and rf.status='completed'
                      )
                )
                )
            ))
        ) limit 1
    ''', (reservation_id,)).fetchall())
    payment = one(conn, '''
        select 1 from payments where reservation_id=%s and not is_duplicate and status='approved'
    ''', (reservation_id,))
    base = settlement_base(reservation)
    total = reservation['total_cents']
    share = reservation['owner_share_bps']
    # O estorno reduz a base na mesma proporção do que foi devolvido ao jogador.
    kept, whole = (max(0, total - refunded), total) if total else (1, 1)
    amount = (base * share * kept + 5000 * whole) // (10000 * whole)
    if not total and base > 0:
        payment = True                              # cupom integral: não há pagamento a esperar
    console_approvals = [i['owner_approved_cents'] for i in incidents
                         if i['resolved_at'] and i['owner_fault'] == 'console'
                         and i['owner_approved_cents'] is not None]
    if any(i['resolved_at'] and i['owner_fault'] == 'renter' for i in incidents):
        status, amount = 'cancelled', 0
    elif any(i['resolved_at'] is None or i['owner_fault'] is None for i in incidents):
        status = 'held'
    elif pending_cancel:
        status = 'held'
    elif console_approvals and (payment or refunded > 0):
        # A decisão administrativa é um teto: o estorno também reduz o aprovado.
        # O teto não libera repasse sem pagamento aprovado ou estorno concluído.
        # No estorno integral, o pagamento já pode estar marcado como refunded.
        amount = min(amount, *console_approvals)
        status = 'eligible' if amount > 0 else 'cancelled'
    elif not base or (total and refunded >= total):
        status, amount = 'cancelled', 0
    elif not incidents and session['end_reason'] in ('failure', 'admin', 'no_show'):
        status = 'held'
    elif not payment:
        status = 'held'
    else:
        status = 'eligible'
        amounts = [i['owner_approved_cents'] for i in incidents if i['owner_approved_cents'] is not None]
        if amounts:
            amount = min(amount, *amounts)
        if not amount:
            status = 'cancelled'
    hold_reason = None
    if not total and base > 0 and status == 'eligible':
        status = 'held'
        hold_reason = 'Cupom integral, sem pagamento no provedor; revisão humana necessária.'
    if previous and previous['status'] == status and previous['owner_cents'] == amount and previous.get('hold_reason') == hold_reason:
        owner_payouts.cancel_stale(conn, settlement_id=previous['id'])
        return
    row = one(conn, '''
        insert into owner_settlements(session_id, reservation_id, owner_user_id, base_cents,
                                      owner_share_bps, owner_cents, status, hold_reason)
        values (%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (reservation_id) do update
        set base_cents=excluded.base_cents, owner_cents=excluded.owner_cents, status=excluded.status, hold_reason=excluded.hold_reason, updated_at=now()
        returning id
    ''', (session['id'], reservation_id, reservation['owner_user_id'], base, share, amount, status, hold_reason))
    audit_event(conn, 'owner.settlement_changed', 'owner_settlements', row['id'],
                details={'reservation_id': str(reservation_id), 'session_id': str(session['id']),
                         'from': previous['status'] if previous else None, 'to': status,
                         'owner_cents': amount})
    owner_payouts.cancel_stale(conn, settlement_id=row['id'])
