"""Valor transferido a mais no Stripe de teste volta à plataforma. Card 597, pacote 5.

Estorno ou revisão depois da transferência: o excesso é revertido no Stripe. Se o Stripe recusar (conta sem saldo),
vira dívida de quem recebeu, abatida das próximas transferências. A venda com apuração em dúvida, donos diferentes,
estorno em andamento ou divergência fica para revisão manual."""
import logging

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from ..core.errors import AppError
from . import stripe_provider, stripe_splits
from .stripe_provider import StripeProvider

log = logging.getLogger(__name__)
ROLES = ('owner', 'streamer')
# Com estas retenções o valor devido ainda não é certo: nada é revertido sozinho.
_UNSURE = {'apuracao_retida', 'sem_apuracao', 'estorno_pendente', 'donos_diferentes'}


def _over(conn, payment: dict, split: dict) -> dict:
    """Quanto cada papel tem a mais, já descontado o que foi revertido ou virou dívida."""
    sent = stripe_splits._sent_cents(conn, payment['id'])
    due = {role: split[f'{role}_cents'] for role in ROLES}
    kept = split['total_cents'] - split['refunded_cents'] if payment['status'] == 'approved' else 0
    total = due['owner'] + due['streamer']
    if total > kept:   # a venda não cobre as partes: cada uma encolhe na mesma proporção
        due = {role: due[role] * max(0, kept) // total for role in ROLES}
    return {role: max(0, sent[role] - due[role]) for role in ROLES}


def _plan(payment_id) -> list:
    """Sob a trava da venda, registra o que reverter (e o que já nasce dívida). Devolve as reversões a enviar."""
    with tx() as conn:
        payment = stripe_splits._payment(conn, payment_id, lock=True)
        split = stripe_splits._record(conn, payment)
        if split['hold_reason'] in _UNSURE or stripe_splits._divergences(conn, payment_id):
            return []
        if one(conn, "select 1 from stripe_recoveries where payment_id=%s and status='sending'", (payment_id,)):
            return []   # primeiro termina o que está em andamento
        over, planned = _over(conn, payment, split), []
        for row in all_(conn, '''select * from stripe_transfers where payment_id=%s and status in ('created', 'offset')
                                  order by created_at''', (payment_id,)):
            back = one(conn, '''select coalesce(sum(owner_cents), 0)::int owner,
                    coalesce(sum(streamer_cents), 0)::int streamer,
                    coalesce(sum(owner_cents + streamer_cents) filter (where status<>'debt'), 0)::int stripe
                    from stripe_recoveries where transfer_id=%s''', (row['id'],))
            want = {role: max(0, min(over[role], row[f'{role}_cents'] - back[role])) for role in ROLES}
            if not sum(want.values()):
                continue
            # Só o que saiu de fato pelo Stripe pode ser revertido; a parte que abateu dívida volta a ser dívida.
            room = 0 if row['status'] == 'offset' else row['owner_cents'] + row['streamer_cents'] - row['offset_cents'] - back['stripe']
            stripe_part = {}
            for role in ROLES:
                stripe_part[role] = max(0, min(want[role], room))
                room -= stripe_part[role]
                over[role] -= want[role]
            for status, part in (('sending', stripe_part), ('debt', {r: want[r] - stripe_part[r] for r in ROLES})):
                if not sum(part.values()):
                    continue
                item = one(conn, '''insert into stripe_recoveries(payment_id, transfer_id, recipient_user_id,
                        owner_cents, streamer_cents, status, claimed_at) values (%s,%s,%s,%s,%s,%s,%s) returning id''',
                           (payment_id, row['id'], row['recipient_user_id'], part['owner'], part['streamer'], status,
                            timeutil.now()))
                if status == 'sending':
                    planned.append(item['id'])
                else:
                    _debt_notice(conn, payment_id, item['id'], sum(part.values()))
        stripe_splits._record(conn, payment)
    return planned


def _debt_notice(conn, payment_id, recovery_id, cents: int) -> None:
    audit_event(conn, 'payment.stripe_debt_created', 'stripe_recoveries', recovery_id,
                details={'payment_id': str(payment_id), 'amount_cents': cents})
    stripe_splits._alert(conn, payment_id, 'Não foi possível reverter; o valor virou dívida de quem recebeu e será '
                                           'abatido das próximas transferências.', f'debt:{recovery_id}')


def _finish(recovery_id, payment_id, status: str, reversal_id: str | None, cents: int) -> None:
    with tx() as conn:
        payment = stripe_splits._payment(conn, payment_id, lock=True)
        if not one(conn, '''update stripe_recoveries set status=%s, updated_at=%s
                            where id=%s and status='sending' returning id''', (status, timeutil.now(), recovery_id)):
            return
        if status == 'debt':
            _debt_notice(conn, payment_id, recovery_id, cents)
        else:
            audit_event(conn, 'payment.stripe_reversal_created', 'stripe_recoveries', recovery_id,
                        details={'payment_id': str(payment_id), 'reversal_id': reversal_id, 'amount_cents': cents})
        stripe_splits._record(conn, payment)


def _reverse(recovery_id) -> None:
    """Uma reversão: confere no Stripe antes de pedir, para nunca reverter duas vezes."""
    with tx() as conn:
        item = one(conn, '''select r.*, t.stripe_transfer_id from stripe_recoveries r
                            join stripe_transfers t on t.id=r.transfer_id where r.id=%s and r.status='sending' ''',
                   (recovery_id,))
        if not item:
            return
        done = one(conn, '''select coalesce(sum(owner_cents + streamer_cents), 0)::int c from stripe_recoveries
                            where transfer_id=%s and status='reversed' ''', (item['transfer_id'],))['c']
        conn.execute('update stripe_recoveries set claimed_at=%s where id=%s', (timeutil.now(), recovery_id))
    client, path = StripeProvider(), f"/transfers/{item['stripe_transfer_id']}"
    cents = item['owner_cents'] + item['streamer_cents']
    listed = client.request('GET', f'{path}/reversals', params={'limit': 100}).get('data') or []
    mine = next((r for r in listed if (r.get('metadata') or {}).get('recovery_id') == str(recovery_id)), None)
    if mine:   # o pedido anterior chegou; a resposta é que se perdeu
        return _finish(recovery_id, item['payment_id'], 'reversed', mine['id'], cents)
    # Revertido por fora (painel do Stripe) conta: pede só o que falta.
    outside = max(0, int(client.request('GET', path).get('amount_reversed') or 0) - done)
    ask = cents - min(cents, outside)
    if not ask:
        return _finish(recovery_id, item['payment_id'], 'reversed', None, cents)
    try:
        created = client.request('POST', f'{path}/reversals', data={
            'amount': ask, 'metadata[recovery_id]': str(recovery_id), 'metadata[payment_id]': str(item['payment_id'])},
            idempotency_key=f"tdf-reversal:{recovery_id}:{item['attempts']}:{ask}")
    except AppError as exc:
        if exc.code != 'stripe_error':
            return None   # sem resposta: fica "revertendo" e é conferida depois
        return _finish(recovery_id, item['payment_id'], 'debt', None, cents)
    _finish(recovery_id, item['payment_id'], 'reversed', created['id'], cents)


def recover(payment_id) -> None:
    with tx() as conn:
        pending = [r['id'] for r in all_(conn, '''select id from stripe_recoveries where payment_id=%s
                and status='sending' and claimed_at <= %s''', (payment_id, timeutil.now() - stripe_splits.CLAIM_TTL))]
    for recovery_id in pending:
        _reverse(recovery_id)
    for recovery_id in _plan(payment_id):
        _reverse(recovery_id)


def run_due(limit: int = 20) -> int:
    """Worker: recupera o excesso das vendas marcadas e retoma reversões sem resposta."""
    if not stripe_provider.configured():
        return 0
    with tx() as conn:
        rows = all_(conn, '''select s.payment_id from stripe_splits s where s.excess_cents > 0
                or exists (select 1 from stripe_recoveries r where r.payment_id=s.payment_id and r.status='sending')
            order by random() limit %s''', (limit,))
    for row in rows:
        try:
            recover(row['payment_id'])
        except Exception as exc:
            log.warning('Recuperação Stripe falhou: %s', getattr(exc, 'code', type(exc).__name__))
    return len(rows)


def offset_debt(conn, user_id, transfer_id, cents: int) -> int:
    """Abate dívidas desta pessoa numa transferência que vai sair. Devolve quanto foi abatido."""
    ids = [r['id'] for r in all_(conn, '''select id from stripe_recoveries where recipient_user_id=%s
                                           and status='debt' order by created_at for update''', (user_id,))]
    taken = 0
    for recovery_id in ids:
        balance = one(conn, '''select (r.owner_cents + r.streamer_cents - coalesce((select sum(o.cents)
                from stripe_debt_offsets o join stripe_transfers t on t.id=o.transfer_id
                where o.recovery_id=r.id and t.status in ('sending', 'created', 'offset')), 0))::int c
            from stripe_recoveries r where r.id=%s''', (recovery_id,))['c']
        use = min(balance, cents - taken)
        if use <= 0:
            continue
        conn.execute('insert into stripe_debt_offsets(recovery_id, transfer_id, cents) values (%s,%s,%s)',
                     (recovery_id, transfer_id, use))
        taken += use
    if taken:
        conn.execute('update stripe_transfers set offset_cents=%s where id=%s', (taken, transfer_id))
        audit_event(conn, 'payment.stripe_debt_offset', 'stripe_transfers', transfer_id,
                    details={'amount_cents': taken})
    return taken
