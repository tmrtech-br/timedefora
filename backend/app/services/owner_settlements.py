"""Apuração do proprietário após o encerramento da sessão e revisão administrativa de apurações retidas."""
from __future__ import annotations

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import all_, audit_event, one
from ..core.errors import conflict, not_found, unprocessable
from . import notifications, owner_payouts, streamer_commissions

FULL_COUPON_HOLD_REASON = 'Cupom integral, sem pagamento no provedor; revisão humana necessária.'
SESSION_END_HOLD_REASON = 'Sessão encerrada sem conclusão normal; revisão humana necessária.'
OPEN_INCIDENT_HOLD_REASON = 'Incidente aberto ou aguardando definição de responsabilidade.'
PENDING_CANCEL_HOLD_REASON = 'Cancelamento ou estorno pendente de conclusão.'
PENDING_REFUND_HOLD_REASON = 'Há estorno pendente ou com falha aguardando conclusão.'
MISSING_PAYMENT_HOLD_REASON = 'Pagamento não identificado ou não aprovado.'
FAILED_REFUND_HOLD_REASON = ('Estorno recusado pelo provedor: o valor pode não ter voltado ao jogador. '
                             'Confira no provedor do pagamento antes de liberar ou rejeitar.')
ORIGIN_CHECK_HOLD_REASON = 'Origem do pagamento a conferir'
ORIGIN_TEST_HOLD_REASON = 'Pagamento de teste ou simulação.'
CHARGEBACK_HOLD_REASON = 'Pagamento contestado (chargeback).'

OWNER_SETTLEMENT_MESSAGES: dict[str, str] = {
    'held': 'Em análise pela equipe.',
    'eligible': 'Liberada para agendamento de repasse.',
    'paid': 'Repasse pago.',
    'rejected': 'Apuração encerrada sem repasse após revisão.',
    'cancelled': 'Apuração encerrada sem repasse.',
}


def owner_status_message(status: str | None) -> str | None:
    """Mensagem neutra para o portal do proprietário, sem expor motivos internos."""
    if not status:
        return None
    return OWNER_SETTLEMENT_MESSAGES.get(status)


def settlement_base(reservation) -> int:
    """Com cupom, o proprietário recebe sobre o preço cheio (o desconto sai da parte da plataforma).
    Sem cupom vale o total: a reposição gratuita de uma sessão tem desconto integral e não gera repasse.
    O dono confirmou a manutenção desta base para multiplayer, segundo o coordenador.
    """
    return reservation['price_cents'] if reservation.get('coupon_id') else reservation['total_cents']


# Condição sobre `cancellation_requests cr`, compartilhada entre o recálculo e a fila de revisão.
_PENDING_CANCEL_CONDITION = '''(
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
        )'''


def _has_pending_cancel(conn, reservation_id) -> bool:
    return bool(conn.execute(f'''
        select 1 from cancellation_requests cr
        where cr.reservation_id=%s and {_PENDING_CANCEL_CONDITION} limit 1
    ''', (reservation_id,)).fetchall())


def _has_open_full_refund(conn, reservation_id) -> bool:
    """Mesmo critério de payments.full_refund_pending: estornos comprometidos somam o total e falta confirmação."""
    return bool(conn.execute('''select 1 from payments p join refunds rf on rf.payment_id=p.id
        where p.reservation_id=%s and not p.is_duplicate and p.status='approved'
          and rf.status in ('requested','processing','completed')
        group by p.id, p.amount_cents
        having sum(rf.amount_cents) >= p.amount_cents
           and sum(case when rf.status in ('requested','processing') then 1 else 0 end) > 0''',
        (reservation_id,)).fetchall())


def _refund_rows(conn, condition: str, param) -> list[dict]:
    """Estornos concluídos/recusados, do mais antigo ao mais novo. `condition` é fixa no código (nunca entrada)."""
    return conn.execute(f'''
        select p.reservation_id, rf.id, rf.payment_id, rf.status, rf.amount_cents
        from refunds rf join payments p on p.id=rf.payment_id
        where {condition} and not p.is_duplicate and p.status<>'refunded'
          and rf.status in ('failed','completed')
        order by rf.created_at, (rf.status='completed'), rf.id''', (param,)).fetchall()


def _uncovered_from_rows(rows: list, released_causes) -> list[str]:
    released = {c.split(':', 1)[1] for c in released_causes if c.startswith('failed_refund:')}
    failed, completed, uncovered = {}, {}, []
    for row in reversed(rows):   # do mais novo ao mais antigo: só conclusão posterior cobre
        key = row['payment_id']
        if row['status'] == 'completed':
            completed[key] = completed.get(key, 0) + row['amount_cents']
        elif str(row['id']) not in released:
            failed[key] = failed.get(key, 0) + row['amount_cents']
            if failed[key] > completed.get(key, 0):
                uncovered.append(str(row['id']))
    return uncovered


def _uncovered_failed_refunds(conn, reservation_id, released_causes) -> list[str]:
    """Card 482: estornos recusados que ainda retêm o repasse.

    Uma recusa sai da conta quando o admin a liberou (a liberação grava o id do estorno, então não vale para
    recusas futuras) ou quando os estornos concluídos depois dela cobrem a SOMA das recusas. Pagamento
    devolvido por inteiro não retém.
    """
    return _uncovered_from_rows(_refund_rows(conn, 'p.reservation_id=%s', reservation_id), released_causes)


def _compute_outcome(reservation, session, incidents: list[dict], pending_cancel: bool,
                     payment: bool, refunded: int, released_causes: set[str],
                     failed_refund: bool = False) -> tuple[int, int, str, str | None]:
    base = settlement_base(reservation)
    total = reservation['total_cents']
    share = reservation['owner_share_bps']
    # O estorno reduz a base na mesma proporção do que foi devolvido ao jogador.
    kept, whole = (max(0, total - refunded), total) if total else (1, 1)
    amount = (base * share * kept + 5000 * whole) // (10000 * whole)
    has_payment = bool(payment)
    if not total and base > 0:
        has_payment = True                              # cupom integral: não há pagamento a esperar
    console_approvals = [i['owner_approved_cents'] for i in incidents
                         if i['resolved_at'] and i['owner_fault'] == 'console'
                         and i['owner_approved_cents'] is not None]
    hold_reason: str | None = None
    if any(i['resolved_at'] and i['owner_fault'] == 'renter' for i in incidents):
        status, amount = 'cancelled', 0
    elif any(i['resolved_at'] is None or i['owner_fault'] is None for i in incidents):
        status = 'held'
    elif pending_cancel:
        status = 'held'
    elif console_approvals and (has_payment or refunded > 0):
        # A decisão administrativa é um teto: o estorno também reduz o aprovado.
        # O teto não libera repasse sem pagamento aprovado ou estorno concluído.
        # No estorno integral, o pagamento já pode estar marcado como refunded.
        amount = min(amount, *console_approvals)
        status = 'eligible' if amount > 0 else 'cancelled'
    elif not base or (total and refunded >= total):
        status, amount = 'cancelled', 0
    elif (not incidents
          and (session['end_reason'] in ('failure', 'admin')
               or (session['end_reason'] == 'no_show' and not session.get('absence_policy_657')))
          and 'session_end_review' not in released_causes):
        status = 'held'
    elif not has_payment:
        status = 'held'
    else:
        status = 'eligible'
        amounts = [i['owner_approved_cents'] for i in incidents if i['owner_approved_cents'] is not None]
        if amounts:
            amount = min(amount, *amounts)
        if not amount:
            status = 'cancelled'
    if not total and base > 0 and status == 'eligible' and 'full_coupon' not in released_causes:
        status = 'held'
        hold_reason = FULL_COUPON_HOLD_REASON
    if failed_refund and status == 'eligible':           # regra do dono: estorno falhou, repasse retido
        status, hold_reason = 'held', FAILED_REFUND_HOLD_REASON
    return base, amount, status, hold_reason


def kept_by_platform(conn, reservation_id) -> bool:
    """Card 657: cancelamento automático do jogador antes de qualquer conexão. O que ficou retido é só da
    plataforma, com ou sem console preparado: não há repasse nem comissão (a divisão é o card 673)."""
    return bool(conn.execute('''
        select 1 from cancellation_requests cr
        where cr.reservation_id=%s and cr.status='approved' and cr.decided_by is null
          and not exists (select 1 from game_sessions s
                          where s.reservation_id=cr.reservation_id and s.first_connected_at is not null)
        limit 1''', (reservation_id,)).fetchall())


def refresh(conn, reservation_id, *, refund_refused: bool = False) -> None:
    # A reserva vem antes da trava da venda: evita que duas primeiras apurações
    # adquiram KEY SHARE e uma espere a outra ao converter para FOR UPDATE.
    conn.execute('select id from reservations where id=%s for update', (reservation_id,))
    # Card 499: a comissão do streamer acompanha os mesmos eventos, inclusive em console da plataforma.
    streamer_commissions.refresh(conn, reservation_id, refund_refused=refund_refused)
    reservation = one(conn, '''
        select * from reservations
        where id=%s and owner_user_id is not null for update
    ''', (reservation_id,))
    if not reservation:
        return
    session = one(conn, "select s.id, s.ended_at, s.end_reason, exists (select 1 from session_events e where e.session_id=s.id and e.event_type='absence_policy_657') absence_policy_657 from game_sessions s where s.reservation_id=%s",
                  (reservation_id,))
    if not session or session['ended_at'] is None:
        return
    # Mesma ordem de mark_paid/dispatch: repasse antes da apuração.
    # A reserva já está bloqueada, serializando as conclusões de estorno.
    conn.execute('''select p.id from owner_payouts p
                    join owner_settlements st on st.id=p.settlement_id
                    where st.reservation_id=%s for update of p''', (reservation_id,)).fetchall()
    previous = one(conn, '''
        select id, status, owner_cents, hold_reason, version, released_causes
        from owner_settlements where reservation_id=%s for update
    ''', (reservation_id,))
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
    if previous and previous['status'] == 'rejected':
        # Rejeição é definitiva e nunca é reaberta por recálculo.
        owner_payouts.cancel_stale(conn, settlement_id=previous['id'])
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
    # Card 483: estorno total pedido e ainda sem resposta do provedor retém a apuração até a confirmação.
    pending_cancel = _has_pending_cancel(conn, reservation_id) or _has_open_full_refund(conn, reservation_id)
    payment = one(conn, '''
        select 1 from payments where reservation_id=%s and not is_duplicate and status='approved'
    ''', (reservation_id,))
    released_causes = set(previous.get('released_causes') or ()) if previous else set()
    share = reservation['owner_share_bps']
    base, amount, status, hold_reason = _compute_outcome(
        reservation, session, incidents, pending_cancel, bool(payment), refunded, released_causes,
        # Apuração já elegível só é retida no momento da recusa; recálculos não reavaliam falhas antigas.
        (refund_refused or not previous or previous['status'] != 'eligible')
        and bool(_uncovered_failed_refunds(conn, reservation_id, released_causes)))
    if reservation.get('status') == 'cancelled' and kept_by_platform(conn, reservation_id):
        amount, status, hold_reason = 0, 'cancelled', None
    if previous and previous['status'] == status and previous['owner_cents'] == amount and previous.get('hold_reason') == hold_reason:
        owner_payouts.cancel_stale(conn, settlement_id=previous['id'])
        return
    row = one(conn, '''
        insert into owner_settlements(session_id, reservation_id, owner_user_id, base_cents,
                                      owner_share_bps, owner_cents, status, hold_reason)
        values (%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (reservation_id) do update
        set base_cents=excluded.base_cents, owner_cents=excluded.owner_cents,
            status=excluded.status, hold_reason=excluded.hold_reason,
            version=owner_settlements.version + 1, updated_at=now()
        returning id
    ''', (session['id'], reservation_id, reservation['owner_user_id'], base, share, amount, status, hold_reason))
    audit_event(conn, 'owner.settlement_changed', 'owner_settlements', row['id'],
                details={'reservation_id': str(reservation_id), 'session_id': str(session['id']),
                         'from': previous['status'] if previous else None, 'to': status,
                         'owner_cents': amount})
    owner_payouts.cancel_stale(conn, settlement_id=row['id'])


def _coupon_origin(row: dict) -> str:
    """Origem de um cupom integral, que não gera pagamento. Nunca 'real': 'coupon' (custeado pela
    plataforma) exige sessão não simulada e reserva feita depois do início dos pagamentos reais."""
    if not row['is_coupon_candidate']:
        return 'check'
    if row['adapter_method'] == 'simulated':
        return 'test'
    return 'coupon' if row['after_real_since'] else 'check'


def _settlement_origin(row: dict) -> tuple[str, bool]:
    if row['is_real']:
        return 'real', bool(row['is_real_payable'])
    if row['is_test']:
        return 'test', False
    return _coupon_origin(row), False


def _review_facts(conn, settlement_ids: list) -> dict:
    """Card 484: tudo o que a revisão precisa de várias apurações em três consultas, sem consulta por linha."""
    if not settlement_ids:
        return {}
    rows = all_(conn, f'''
        select st.id, st.reservation_id,
               exists (select 1 from cancellation_requests cr
                   where cr.reservation_id=st.reservation_id and {_PENDING_CANCEL_CONDITION}) pending_cancel,
               exists (select 1 from refunds rf join payments p on p.id=rf.payment_id
                   where p.reservation_id=st.reservation_id and not p.is_duplicate
                     and rf.status in ('requested', 'processing')) pending_refund,
               exists (select 1 from payments p where p.reservation_id=st.reservation_id
                   and not p.is_duplicate and p.status='charged_back') has_chargeback,
               exists (select 1 from payments p where p.reservation_id=st.reservation_id
                   and not p.is_duplicate and p.status='approved') approved_payment,
               (select coalesce(sum(rf.amount_cents),0) from refunds rf join payments p on p.id=rf.payment_id
                   where p.reservation_id=st.reservation_id and not p.is_duplicate and rf.status='completed') refunded,
               ({owner_payouts.REAL_SETTLEMENT}) is_real,
               ({owner_payouts.REAL_PAYABLE_SETTLEMENT}) is_real_payable,
               ({owner_payouts.TEST_ONLY_SETTLEMENT}) is_test,
               ({owner_payouts.COUPON_FUNDED_SETTLEMENT}) coupon_funded,
               (s.id is not null and r.coupon_id is not null and r.total_cents=0 and r.price_cents>0
                   and not exists (select 1 from payments p where p.reservation_id=r.id)) is_coupon_candidate,
               s.adapter_method,
               r.created_at >= coalesce((select (value #>> '{{}}')::timestamptz from global_settings
                   where key='payments_real_since'), 'infinity'::timestamptz) after_real_since
        from owner_settlements st
        join reservations r on r.id=st.reservation_id
        left join game_sessions s on s.id=st.session_id
        where st.id = any(%s)
    ''', (settlement_ids,))
    reservation_ids = [row['reservation_id'] for row in rows]
    incidents: dict = {rid: [] for rid in reservation_ids}
    for i in all_(conn, '''
        select reservation_id, resolved_at, owner_fault, owner_approved_cents from service_incidents
        where reservation_id = any(%s)
    ''', (reservation_ids,)):
        incidents[i.pop('reservation_id')].append(i)
    refunds: dict = {rid: [] for rid in reservation_ids}
    for row in _refund_rows(conn, 'p.reservation_id = any(%s)', reservation_ids):
        refunds[row['reservation_id']].append(row)
    return {row['id']: {**row, 'incidents': incidents[row['reservation_id']],
                        'refund_rows': refunds[row['reservation_id']]} for row in rows}


def _evaluate_review_state(st: dict, reservation: dict, session: dict | None,
                           payouts: list[dict], facts: dict) -> dict:
    incidents = facts['incidents']
    has_open_incident = any(i['resolved_at'] is None or i['owner_fault'] is None for i in incidents)
    has_renter_fault = any(i['resolved_at'] and i['owner_fault'] == 'renter' for i in incidents)
    pending_cancel = facts['pending_cancel']
    pending_refund = facts['pending_refund']
    has_chargeback = facts['has_chargeback']
    approved_payment = facts['approved_payment']
    refunded = facts['refunded']
    origin, is_real_payable = _settlement_origin(facts)
    # Card 584: origem só de teste pode ser liberada apenas no ambiente de teste, para quem está na lista.
    test_release = bool(origin == 'test' and facts['is_test'] and approved_payment
                        and owner_payouts.test_allowed(st['owner_user_id']))
    coupon_funded = facts['coupon_funded']
    released_causes = set(st.get('released_causes') or ())
    failed_refunds = _uncovered_from_rows(facts['refund_rows'], released_causes)
    is_full_coupon = not reservation['total_cents'] and settlement_base(reservation) > 0
    has_processing_or_paid = any(p['status'] in ('processing', 'paid') for p in payouts)
    latest_payout_status = payouts[0]['status'] if payouts else None

    # Determina a causa principal e o motivo exibido ao admin.
    if has_open_incident:
        cause, fallback_reason = 'open_incident', OPEN_INCIDENT_HOLD_REASON
    elif pending_cancel:
        cause, fallback_reason = 'pending_cancellation', PENDING_CANCEL_HOLD_REASON
    elif pending_refund:
        cause, fallback_reason = 'pending_refund', PENDING_REFUND_HOLD_REASON
    elif has_chargeback:
        cause, fallback_reason = 'chargeback', CHARGEBACK_HOLD_REASON
    elif failed_refunds:
        cause, fallback_reason = 'failed_refund', FAILED_REFUND_HOLD_REASON
    elif is_full_coupon and 'full_coupon' not in released_causes:
        cause, fallback_reason = 'full_coupon', FULL_COUPON_HOLD_REASON
    elif not approved_payment and not is_full_coupon:
        cause, fallback_reason = 'missing_payment', MISSING_PAYMENT_HOLD_REASON
    elif (not incidents
          and session
          and (session['end_reason'] in ('failure', 'admin')
               or (session['end_reason'] == 'no_show' and not session.get('absence_policy_657')))
          and 'session_end_review' not in released_causes):
        cause, fallback_reason = 'session_end_review', SESSION_END_HOLD_REASON
    elif origin == 'check':
        cause, fallback_reason = 'origin_check', ORIGIN_CHECK_HOLD_REASON
    elif origin == 'test':
        cause, fallback_reason = 'origin_test', ORIGIN_TEST_HOLD_REASON
    elif st['status'] == 'held':
        cause, fallback_reason = 'manual_hold', 'Apuração retida para revisão humana.'
    else:
        cause, fallback_reason = 'none', ORIGIN_CHECK_HOLD_REASON

    # Elegibilidade para liberação.
    release_block_code: str | None = None
    release_block_reason: str | None = None
    if st['status'] == 'rejected':
        release_block_code = 'settlement_already_rejected'
        release_block_reason = 'Esta apuração foi rejeitada definitivamente e não pode ser reaberta.'
    elif st['status'] == 'paid' or has_processing_or_paid:
        release_block_code = 'payout_in_progress_or_paid'
        release_block_reason = 'Já existe repasse em processamento ou pago para esta apuração.'
    elif st['status'] != 'held':
        release_block_code = 'settlement_not_held'
        release_block_reason = 'Somente apurações retidas podem ser liberadas.'
    elif st['owner_cents'] <= 0:
        release_block_code = 'zero_amount'
        release_block_reason = 'Apuração sem valor positivo não pode ser liberada.'
    elif has_open_incident:
        release_block_code = 'open_incident_blocks_release'
        release_block_reason = 'Há incidente aberto ou sem responsabilidade definida; resolva o incidente antes de liberar.'
    elif has_renter_fault:
        release_block_code = 'renter_fault_blocks_release'
        release_block_reason = 'Incidente com responsabilidade impeditiva; não é possível liberar.'
    elif pending_cancel or pending_refund:
        release_block_code = 'pending_refund_or_cancel_blocks_release'
        release_block_reason = 'Há estorno ou cancelamento pendente; aguarde a conclusão antes de liberar.'
    elif has_chargeback:
        release_block_code = 'chargeback_blocks_release'
        release_block_reason = 'Há contestação (chargeback) no pagamento; não é possível liberar.'
    elif origin == 'test' and not test_release:
        release_block_code = 'origin_test_blocks_release'
        release_block_reason = 'Origem de teste ou simulação nunca pode ser liberada para pagamento real.'
    elif not test_release and origin != 'coupon' and (origin != 'real' or not is_real_payable or not approved_payment):
        release_block_code = 'origin_check_blocks_release'
        release_block_reason = 'Origem a conferir (sem pagamento real comprovado) não pode ser liberada para pagamento real.'

    # Elegibilidade para rejeição.
    reject_block_code: str | None = None
    reject_block_reason: str | None = None
    if st['status'] == 'rejected':
        reject_block_code = 'settlement_already_rejected'
        reject_block_reason = 'Esta apuração já foi rejeitada definitivamente e não pode ser reaberta.'
    elif st['status'] == 'paid' or has_processing_or_paid:
        reject_block_code = 'payout_in_progress_or_paid'
        reject_block_reason = 'Não é possível rejeitar: já existe repasse em processamento ou pago. Use o fluxo de reconciliação.'
    elif st['status'] == 'cancelled':
        reject_block_code = 'settlement_already_cancelled'
        reject_block_reason = 'Esta apuração já está cancelada.'
    elif st['status'] == 'eligible' and (origin == 'real' or coupon_funded):
        reject_block_code = 'settlement_not_in_review'
        reject_block_reason = 'Somente apurações retidas ou em revisão podem ser rejeitadas.'

    return {
        'cause': cause,
        'hold_reason': fallback_reason if cause == 'failed_refund' else st.get('hold_reason') or fallback_reason,
        'failed_refunds': failed_refunds,
        'origin': origin,
        'is_real_payable': is_real_payable,
        'approved_payment': approved_payment,
        'incidents': incidents,
        'has_open_incident': has_open_incident,
        'has_renter_fault': has_renter_fault,
        'pending_cancel': pending_cancel,
        'pending_refund': pending_refund,
        'has_chargeback': has_chargeback,
        'refunded': refunded,
        'has_processing_or_paid': has_processing_or_paid,
        'payout_status': latest_payout_status,
        'can_release': release_block_code is None,
        'release_block_code': release_block_code,
        'release_block_reason': release_block_reason,
        'can_reject': reject_block_code is None,
        'reject_block_code': reject_block_code,
        'reject_block_reason': reject_block_reason,
    }


def list_review_queue(conn) -> list[dict]:
    """Apurações retidas ou com origem a conferir sem repasse ativo."""
    rows = all_(conn, f'''
        select st.*, r.code reservation_code, r.price_cents, r.total_cents, r.coupon_id,
               r.owner_share_bps reservation_owner_share_bps,
               u.username owner_username, g.title game,
               s.ended_at session_ended_at, s.end_reason session_end_reason,
               exists (select 1 from session_events e where e.session_id=s.id and e.event_type='absence_policy_657') absence_policy_657
        from owner_settlements st
        join reservations r on r.id=st.reservation_id
        join users u on u.id=st.owner_user_id
        join games g on g.id=r.game_id
        left join game_sessions s on s.id=st.session_id
        where st.status='held'
           or (st.status='eligible'
               and not {owner_payouts.FUNDED_SETTLEMENT}
               and not {owner_payouts.TEST_ONLY_SETTLEMENT}
               and not exists (select 1 from owner_payouts po where po.settlement_id=st.id and po.status<>'cancelled'))
        order by st.updated_at desc, st.id limit 300
    ''')
    ids = [row['id'] for row in rows]
    facts = _review_facts(conn, ids)
    payouts_by_settlement: dict = {sid: [] for sid in ids}
    if ids:
        for po in all_(conn, '''
            select settlement_id, id, status, amount_cents from owner_payouts
            where settlement_id = any(%s) order by updated_at desc, created_at desc
        ''', (ids,)):
            payouts_by_settlement[po.pop('settlement_id')].append(po)
    out = []
    for row in rows:
        reservation = {
            'price_cents': row['price_cents'],
            'total_cents': row['total_cents'],
            'coupon_id': row['coupon_id'],
            'owner_share_bps': row['owner_share_bps'],
        }
        session = {'ended_at': row['session_ended_at'], 'end_reason': row['session_end_reason'], 'absence_policy_657': row['absence_policy_657']} if row['session_id'] else None
        state = _evaluate_review_state(row, reservation, session, payouts_by_settlement[row['id']], facts[row['id']])
        out.append({
            'id': row['id'],
            'reservation_id': row['reservation_id'],
            'reservation_code': row['reservation_code'],
            'owner_username': row['owner_username'],
            'game': row['game'],
            'owner_cents': row['owner_cents'],
            'base_cents': row['base_cents'],
            'status': row['status'],
            'version': row['version'],
            'cause': state['cause'],
            'hold_reason': state['hold_reason'],
            'origin': state['origin'],
            'payout_status': state['payout_status'],
            'can_release': state['can_release'],
            'release_block_reason': state['release_block_reason'],
            'can_reject': state['can_reject'],
            'reject_block_reason': state['reject_block_reason'],
            'session_ended_at': row['session_ended_at'],
            'updated_at': row['updated_at'],
        })
    return out


def list_review_decisions(conn, limit: int = 50) -> list[dict]:
    """Histórico imutável recente de decisões de revisão para auditoria no painel admin."""
    capped = max(1, min(limit, 200))
    return all_(conn, '''
        select d.id, d.settlement_id, d.reservation_id, d.action, d.reason,
               d.decided_cause, d.origin_classification, d.amount_cents,
               d.status_before, d.status_after, d.expected_version, d.resulting_version,
               d.created_at, r.code reservation_code,
               ou.username owner_username, au.username actor_username
        from owner_settlement_decisions d
        join reservations r on r.id=d.reservation_id
        join users ou on ou.id=d.owner_user_id
        join users au on au.id=d.actor_user_id
        order by d.created_at desc, d.id desc
        limit %s
    ''', (capped,))


def _settlement_summary(st: dict) -> dict:
    return {
        'id': st['id'],
        'reservation_id': st['reservation_id'],
        'status': st['status'],
        'version': st['version'],
        'owner_cents': st['owner_cents'],
        'base_cents': st['base_cents'],
        'hold_reason': st.get('hold_reason'),
        'updated_at': st['updated_at'],
    }


def decide_settlement(
    conn,
    settlement_id,
    *,
    action: str,
    actor_user_id: str,
    reason: str,
    expected_version: int,
    idempotency_key: str,
    expected_owner_cents: int | None = None,
    expected_cause: str | None = None,
    confirm_definitive: bool = False,
) -> dict:
    """Libera ou rejeita definitivamente uma apuração em revisão sob transação, locks e idempotência."""
    if action not in ('release', 'reject'):
        raise unprocessable('invalid_action', 'Ação de revisão inválida.')
    clean_reason = (reason or '').strip()
    if not clean_reason or len(clean_reason) > 500:
        raise unprocessable('reason_required', 'Informe o motivo da decisão (até 500 caracteres).')
    clean_key = (idempotency_key or '').strip()
    if len(clean_key) < 8 or len(clean_key) > 128:
        raise unprocessable('idempotency_key_required', 'Informe uma chave de idempotência válida.')
    if action == 'reject' and not confirm_definitive:
        raise unprocessable(
            'confirmation_required',
            'Confirme expressamente que a rejeição é definitiva e não poderá ser reaberta.',
        )

    lookup = one(conn, 'select reservation_id from owner_settlements where id=%s', (settlement_id,))
    if not lookup:
        raise not_found('Apuração não encontrada.')

    # Ordem de locks idêntica à de refresh/mark_paid/dispatch:
    # reservations -> owner_payouts -> owner_settlements.
    reservation = one(conn, 'select * from reservations where id=%s for update', (lookup['reservation_id'],))
    if not reservation:
        raise not_found('Reserva da apuração não encontrada.')
    payouts = all_(conn, '''
        select * from owner_payouts
        where settlement_id=%s
        order by updated_at desc, created_at desc
        for update
    ''', (settlement_id,))
    st = one(conn, 'select * from owner_settlements where id=%s for update', (settlement_id,))
    if not st:
        raise not_found('Apuração não encontrada.')

    # Idempotência antes da checagem de versão: reenvio idêntico devolve o mesmo resultado sem duplicar.
    existing = one(conn, '''
        select * from owner_settlement_decisions
        where settlement_id=%s and idempotency_key=%s
    ''', (settlement_id, clean_key))
    if existing:
        if (existing['action'] != action
                or str(existing['actor_user_id']) != str(actor_user_id)
                or existing['reason'] != clean_reason
                or existing['expected_version'] != expected_version):
            raise conflict(
                'idempotency_conflict',
                'Esta chave de idempotência já foi utilizada com outros parâmetros.',
            )
        return {
            'ok': True,
            'idempotent': True,
            'decision': existing,
            'settlement': _settlement_summary(st),
            'cancelled_payout_ids': (existing.get('snapshot') or {}).get('cancelled_payout_ids', []),
        }

    session = one(conn, "select s.id, s.ended_at, s.end_reason, exists (select 1 from session_events e where e.session_id=s.id and e.event_type='absence_policy_657') absence_policy_657 from game_sessions s where s.id=%s", (st['session_id'],))
    state = _evaluate_review_state(st, reservation, session, payouts, _review_facts(conn, [st['id']])[st['id']])

    # Validação de versão, valor e causa: protege contra decisões concorrentes ou dados desatualizados.
    if st['version'] != expected_version:
        raise conflict(
            'settlement_version_conflict',
            'A apuração foi alterada por outra ação. Atualize a lista e confira os dados antes de decidir.',
            current_version=st['version'],
            current_status=st['status'],
            current_owner_cents=st['owner_cents'],
            current_cause=state['cause'],
        )
    if expected_owner_cents is not None and st['owner_cents'] != expected_owner_cents:
        raise conflict(
            'settlement_value_changed',
            'O valor da apuração mudou desde o último carregamento. Atualize a lista antes de decidir.',
            current_version=st['version'],
            current_status=st['status'],
            current_owner_cents=st['owner_cents'],
            current_cause=state['cause'],
        )
    if expected_cause is not None and state['cause'] != expected_cause:
        raise conflict(
            'settlement_cause_changed',
            'O motivo de retenção da apuração mudou. Atualize a lista antes de decidir.',
            current_version=st['version'],
            current_status=st['status'],
            current_owner_cents=st['owner_cents'],
            current_cause=state['cause'],
        )

    now = timeutil.now()
    cancelled_payout_ids: list[str] = []

    if action == 'release':
        if not state['can_release']:
            raise conflict(
                state['release_block_code'] or 'release_blocked',
                state['release_block_reason'] or 'Não é possível liberar esta apuração.',
                current_version=st['version'],
                current_status=st['status'],
                current_owner_cents=st['owner_cents'],
                current_cause=state['cause'],
            )
        decided = ([f'failed_refund:{rid}' for rid in state['failed_refunds']]
                   if state['cause'] == 'failed_refund' else [state['cause']])
        new_released = sorted({*(st.get('released_causes') or ()), *decided})
        base, amount, new_status, new_hold_reason = _compute_outcome(
            reservation,
            session or {'ended_at': None, 'end_reason': None},
            state['incidents'],
            state['pending_cancel'],
            state['approved_payment'],
            state['refunded'],
            set(new_released),
            bool(_uncovered_failed_refunds(conn, st['reservation_id'], new_released)),
        )
        updated = one(conn, '''
            update owner_settlements
               set base_cents=%s, owner_cents=%s, status=%s, hold_reason=%s,
                   released_causes=%s, version=version+1, updated_at=%s
             where id=%s
             returning *
        ''', (base, amount, new_status, new_hold_reason, new_released, now, st['id']))
        snapshot = {
            'origin': state['origin'],
            'cause': state['cause'],
            'before': {
                'status': st['status'],
                'owner_cents': st['owner_cents'],
                'base_cents': st['base_cents'],
                'version': st['version'],
                'hold_reason': st.get('hold_reason'),
            },
            'after': {
                'status': updated['status'],
                'owner_cents': updated['owner_cents'],
                'base_cents': updated['base_cents'],
                'version': updated['version'],
                'hold_reason': updated.get('hold_reason'),
                'released_causes': new_released,
            },
            'payout_sent': False,
        }
        decision = one(conn, '''
            insert into owner_settlement_decisions(
                settlement_id, reservation_id, owner_user_id, action, reason,
                actor_user_id, idempotency_key, expected_version, resulting_version,
                decided_cause, origin_classification, amount_cents,
                status_before, status_after, hold_reason_before, hold_reason_after,
                snapshot, created_at
            ) values (%s,%s,%s,'release',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            returning *
        ''', (
            st['id'], st['reservation_id'], st['owner_user_id'], clean_reason,
            actor_user_id, clean_key, st['version'], updated['version'],
            state['cause'], state['origin'], updated['owner_cents'],
            st['status'], updated['status'], st.get('hold_reason'), updated.get('hold_reason'),
            Jsonb(snapshot), now,
        ))
        audit_event(conn, 'owner.settlement_released', 'owner_settlements', st['id'],
                    reason=clean_reason,
                    details={
                        'decision_id': str(decision['id']),
                        'reservation_id': str(st['reservation_id']),
                        'owner_user_id': str(st['owner_user_id']),
                        'cause': state['cause'],
                        'origin': state['origin'],
                        'amount_cents': updated['owner_cents'],
                        'from': st['status'],
                        'to': updated['status'],
                        'version_from': st['version'],
                        'version_to': updated['version'],
                    })
        # Apenas reconcilia repasses pendentes; nunca marca pago nem envia dinheiro.
        owner_payouts.cancel_stale(conn, n=now, settlement_id=st['id'])
        return {
            'ok': True,
            'idempotent': False,
            'decision': decision,
            'settlement': _settlement_summary(updated),
            'cancelled_payout_ids': [],
        }

    # action == 'reject'
    if not state['can_reject']:
        raise conflict(
            state['reject_block_code'] or 'reject_blocked',
            state['reject_block_reason'] or 'Não é possível rejeitar esta apuração.',
            current_version=st['version'],
            current_status=st['status'],
            current_owner_cents=st['owner_cents'],
            current_cause=state['cause'],
        )
    cancelled = all_(conn, '''
        update owner_payouts
           set status='cancelled', updated_at=%s,
               last_error='Apuração rejeitada definitivamente pela equipe.'
         where settlement_id=%s
           and status in ('scheduled', 'waiting_destination', 'awaiting_manual', 'failed')
         returning id, amount_cents, status
    ''', (now, st['id']))
    for p in cancelled:
        cancelled_payout_ids.append(str(p['id']))
        audit_event(conn, 'owner.payout_cancelled', 'owner_payouts', p['id'],
                    reason=clean_reason,
                    details={
                        'amount_cents': p['amount_cents'],
                        'settlement_id': str(st['id']),
                        'cause': 'settlement_rejected',
                    })
    updated = one(conn, '''
        update owner_settlements
           set status='rejected', version=version+1, updated_at=%s
         where id=%s
         returning *
    ''', (now, st['id']))
    snapshot = {
        'origin': state['origin'],
        'cause': state['cause'],
        'confirm_definitive': True,
        'cancelled_payout_ids': cancelled_payout_ids,
        'before': {
            'status': st['status'],
            'owner_cents': st['owner_cents'],
            'base_cents': st['base_cents'],
            'version': st['version'],
            'hold_reason': st.get('hold_reason'),
        },
        'after': {
            'status': updated['status'],
            'owner_cents': updated['owner_cents'],
            'base_cents': updated['base_cents'],
            'version': updated['version'],
            'hold_reason': updated.get('hold_reason'),
        },
    }
    decision = one(conn, '''
        insert into owner_settlement_decisions(
            settlement_id, reservation_id, owner_user_id, action, reason,
            actor_user_id, idempotency_key, expected_version, resulting_version,
            decided_cause, origin_classification, amount_cents,
            status_before, status_after, hold_reason_before, hold_reason_after,
            snapshot, created_at
        ) values (%s,%s,%s,'reject',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        returning *
    ''', (
        st['id'], st['reservation_id'], st['owner_user_id'], clean_reason,
        actor_user_id, clean_key, st['version'], updated['version'],
        state['cause'], state['origin'], updated['owner_cents'],
        st['status'], updated['status'], st.get('hold_reason'), updated.get('hold_reason'),
        Jsonb(snapshot), now,
    ))
    audit_event(conn, 'owner.settlement_rejected', 'owner_settlements', st['id'],
                reason=clean_reason,
                details={
                    'decision_id': str(decision['id']),
                    'reservation_id': str(st['reservation_id']),
                    'owner_user_id': str(st['owner_user_id']),
                    'cause': state['cause'],
                    'origin': state['origin'],
                    'amount_cents': updated['owner_cents'],
                    'from': st['status'],
                    'to': updated['status'],
                    'version_from': st['version'],
                    'version_to': updated['version'],
                    'cancelled_payout_ids': cancelled_payout_ids,
                })
    # Mensagem neutra ao proprietário: nunca inclui o motivo interno nem o hold_reason.
    notifications.notify(
        conn,
        str(st['owner_user_id']),
        'owner_settlement_rejected',
        {'codigo': reservation['code']},
        dedupe=f"owner_settlement_rejected:{st['id']}",
        link='/proprietario#recebimento',
        in_app=True,
        email=False,
    )
    return {
        'ok': True,
        'idempotent': False,
        'decision': decision,
        'settlement': _settlement_summary(updated),
        'cancelled_payout_ids': cancelled_payout_ids,
    }
