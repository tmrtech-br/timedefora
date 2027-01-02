"""Card 666: retenção da comissão por fraude, venda a venda, decidida pelo superadministrador.

A retenção fica na venda (reserva do cupom), então vale também para comissão ainda não apurada. Ela se soma às
retenções existentes: ao ser liberada, a apuração volta a aplicar incidente, reembolso e contestação.
"""
from __future__ import annotations

from ..core import timeutil
from ..core.db import all_, audit_event, insert, one
from ..core.errors import conflict, not_found, unprocessable
from . import streamer_commissions, streamer_retention
from .streamer_partnership import business_deadline

DECISION_BUSINESS_DAYS = 10


def _text(value, code: str, message: str, low: int, high: int) -> str:
    value = (value or '').strip()
    if not low <= len(value) <= high:
        raise unprocessable(code, message)
    return value


def _inputs(reason, key) -> tuple[str, str]:
    return (_text(reason, 'reason_required', 'Informe o motivo com 5 a 500 caracteres.', 5, 500),
            _text(key, 'idempotency_key_required', 'Informe uma chave de idempotência válida.', 8, 128))


def open_hold(conn, streamer_id, reservation_id, *, actor, reason: str, key: str) -> dict:
    reason, key = _inputs(reason, key)
    if not one(conn, """select 1 from coupon_redemptions where reservation_id=%s and streamer_id=%s
            and status<>'released'""", (reservation_id, streamer_id)):
        raise not_found('Venda deste streamer não encontrada.')
    # A gravação pede a reserva (FK). Ordem do pagamento: pagamento, reserva e só então a trava da venda.
    conn.execute('select id from payments where reservation_id=%s order by id for update', (reservation_id,))
    conn.execute('select 1 from reservations where id=%s for key share', (reservation_id,))
    streamer_retention._lock_sales(conn, streamer_id, [reservation_id])
    previous = one(conn, 'select * from streamer_fraud_holds where streamer_id=%s and idempotency_key=%s',
                   (streamer_id, key))
    if previous:
        if (str(previous['reservation_id']), str(previous['opened_by']), previous['reason']) != (
                str(reservation_id), str(actor), reason):
            raise conflict('idempotency_conflict', 'Esta chave de idempotência já foi utilizada com outros parâmetros.')
        return previous
    if one(conn, """select 1 from streamer_fraud_holds where reservation_id=%s and status in ('open','confirmed')""",
           (reservation_id,)):
        raise conflict('fraud_hold_exists', 'Esta venda já está retida por fraude.')
    commission = one(conn, 'select status from streamer_commissions where reservation_id=%s for update',
                     (reservation_id,))
    if commission and commission['status'] not in ('eligible', 'held'):
        raise conflict('commission_not_retainable', 'A comissão desta venda já foi paga ou encerrada.')
    if one(conn, """select 1 from stripe_transfers t join payments p on p.id=t.payment_id
            where p.reservation_id=%s and t.streamer_cents>0 and t.status in ('sending','created','offset')""",
           (reservation_id,)):
        raise conflict('commission_already_sent', 'A comissão desta venda já foi enviada ou está em envio.')
    now = timeutil.now()
    hold = insert(conn, 'streamer_fraud_holds', {
        'streamer_id': streamer_id, 'reservation_id': reservation_id, 'reason': reason, 'opened_by': actor,
        'opened_at': now, 'decision_due': business_deadline(now, DECISION_BUSINESS_DAYS), 'idempotency_key': key})
    # Sem o motivo: ele é só do superadministrador, e a auditoria é lida também por admin.
    audit_event(conn, 'streamer.fraud_hold_opened', 'streamer_fraud_holds', hold['id'],
                details={'streamer_id': str(streamer_id), 'reservation_id': str(reservation_id)})
    streamer_commissions.refresh(conn, reservation_id)
    streamer_retention._resplit(conn, reservation_id)
    return hold


CONFIRMED_REASON = 'Fraude confirmada na análise da venda.'


def decide(conn, hold_id, *, actor, decision: str, reason: str, key: str) -> dict:
    """`release` devolve a venda à apuração normal; `confirm` rejeita a comissão de forma definitiva."""
    if decision not in ('release', 'confirm'):
        raise unprocessable('invalid_action', 'Decisão inválida.')
    reason, key = _inputs(reason, key)
    status = 'released' if decision == 'release' else 'confirmed'
    lookup = one(conn, 'select streamer_id, reservation_id from streamer_fraud_holds where id=%s', (hold_id,))
    if not lookup:
        raise not_found('Retenção não encontrada.')
    root = lookup['reservation_id']
    streamer_retention._lock_sales(conn, lookup['streamer_id'], [root])
    hold = one(conn, 'select * from streamer_fraud_holds where id=%s for update', (hold_id,))
    if hold['status'] != 'open':
        if (hold['decision_key'], hold['status'], str(hold['decided_by']), hold['decision_reason']) == (
                key, status, str(actor), reason):
            return hold
        raise conflict('fraud_hold_decided', 'Esta retenção já foi decidida.')
    hold = one(conn, '''update streamer_fraud_holds set status=%s, decided_by=%s, decided_at=%s,
        decision_reason=%s, decision_key=%s where id=%s returning *''',
        (status, actor, timeutil.now(), reason, key, hold_id))
    if decision == 'confirm':
        row = one(conn, 'select * from streamer_commissions where reservation_id=%s for update', (root,))
        if row and row['status'] == 'held':
            conn.execute("update streamer_commissions set status='rejected', version=version+1 where id=%s",
                         (row['id'],))
            insert(conn, 'streamer_commission_decisions', {
                # O motivo digitado fica só na retenção (superadmin); a decisão vai para a auditoria geral.
                'commission_id': row['id'], 'action': 'reject', 'reason': CONFIRMED_REASON, 'actor_user_id': actor,
                'idempotency_key': key, 'expected_version': row['version'], 'decided_cause': 'fraud_review',
                'amount_cents': row['amount_cents'], 'status_after': 'rejected', 'created_at': timeutil.now()})
    audit_event(conn, f'streamer.fraud_hold_{status}', 'streamer_fraud_holds', hold_id,
                details={'reservation_id': str(root)})
    streamer_commissions.refresh(conn, root)
    streamer_retention._resplit(conn, root)
    return hold


def listing(conn, streamer_id) -> list[dict]:
    """Somente equipe. `overdue` sinaliza decisão fora do prazo; nada é liberado sozinho."""
    today = timeutil.now().astimezone(timeutil.TZ).date()
    rows = all_(conn, '''select h.id, h.reservation_id, r.code reservation_code, h.reason, h.status, h.opened_at,
            h.decision_due, h.decided_at, h.decision_reason
        from streamer_fraud_holds h join reservations r on r.id=h.reservation_id
        where h.streamer_id=%s order by h.opened_at desc, h.id''', (streamer_id,))
    return [{**r, 'overdue': r['status'] == 'open' and today > r['decision_due']} for r in rows]
