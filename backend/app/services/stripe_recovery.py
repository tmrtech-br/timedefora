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


def _over(conn, payment: dict, split: dict) -> dict:
    """Quanto cada papel tem a mais, já descontado o que foi revertido ou virou dívida."""
    sent = stripe_splits._sent_cents(conn, payment['id'])
    due = {role: split[f'{role}_cents'] for role in ROLES}
    kept = split['total_cents'] - split['refunded_cents'] if payment['status'] == 'approved' else 0
    total = due['owner'] + due['streamer']
    if total > kept:   # a venda não cobre as partes: cada uma encolhe na mesma proporção
        due = {role: due[role] * max(0, kept) // total for role in ROLES}
    return {role: max(0, sent[role] - due[role]) for role in ROLES}


def _blocked(conn, payment: dict) -> bool:
    holds = stripe_splits._compute(conn, payment)['holds']
    return stripe_splits.reversal_blocker(holds, stripe_splits._divergences(conn, payment['id'])) is not None


def _returned(conn, item: dict, cents: int) -> None:
    """Marca `cents` desta recuperação como devolvidos à plataforma (o resto continua como está)."""
    if cents >= item['owner_cents'] + item['streamer_cents']:
        conn.execute("update stripe_recoveries set status='reversed', updated_at=%s where id=%s",
                     (timeutil.now(), item['id']))
        return
    owner = min(item['owner_cents'], cents)
    conn.execute('''update stripe_recoveries set owner_cents=owner_cents-%s, streamer_cents=streamer_cents-%s,
            updated_at=%s where id=%s''', (owner, cents - owner, timeutil.now(), item['id']))
    conn.execute('''insert into stripe_recoveries(payment_id, transfer_id, recipient_user_id, owner_cents,
            streamer_cents, status) values (%s,%s,%s,%s,%s,'reversed')''',
                 (item['payment_id'], item['transfer_id'], item['recipient_user_id'], owner, cents - owner))


def _outside_total(client, item: dict) -> int:
    """Total já revertido desta transferência, segundo o Stripe."""
    return int(client.request('GET', f"/transfers/{item['stripe_transfer_id']}").get('amount_reversed') or 0)


def _beyond_known(conn, transfer_id, total: int) -> int:
    """Do total do Stripe, o que não está registrado aqui: foi revertido no painel."""
    known = one(conn, '''select coalesce(sum(owner_cents + streamer_cents), 0)::int c from stripe_recoveries
                         where transfer_id=%s and status='reversed' ''', (transfer_id,))['c']
    return max(0, total - known)


def _outside(client, item: dict) -> int:
    total = _outside_total(client, item)
    with tx() as conn:
        return _beyond_known(conn, item['transfer_id'], total)


def settle_debts(user_ids: list, strict: bool = True) -> None:
    """Baixa a dívida (ainda não abatida) que foi revertida depois no painel do Stripe.

    `strict` (antes de transferir): confere todas e qualquer falha impede o envio. No worker, uma dívida com erro
    não trava as outras."""
    if not user_ids:
        return
    with tx() as conn:
        debts = all_(conn, f'''select r.id, r.payment_id, r.transfer_id, t.stripe_transfer_id from stripe_recoveries r
            join stripe_transfers t on t.id=r.transfer_id
            where r.status='debt' and r.recipient_user_id = any(%s::uuid[]) and t.stripe_transfer_id is not null
            order by r.updated_at {'' if strict else 'limit 20'}''', ([str(u) for u in user_ids],))
    for debt in debts:
        with tx() as conn:   # vai para o fim da fila mesmo que a consulta falhe
            conn.execute('update stripe_recoveries set updated_at=%s where id=%s', (timeutil.now(), debt['id']))
        try:
            _settle_debt(debt)
        except Exception as exc:
            if strict:
                raise
            log.warning('Conferência de dívida Stripe falhou: %s', getattr(exc, 'code', type(exc).__name__))


def _settle_debt(debt: dict) -> None:
    total = _outside_total(StripeProvider(), debt)
    with tx() as conn:
        stripe_splits._payment(conn, debt['payment_id'], lock=True)
        # Reversão nossa sem resposta já pode constar no Stripe: não dá para saber o que foi do painel.
        if one(conn, "select 1 from stripe_recoveries where transfer_id=%s and status='sending'", (debt['transfer_id'],)):
            return
        outside = _beyond_known(conn, debt['transfer_id'], total)
        item = one(conn, "select * from stripe_recoveries where id=%s and status='debt' for update", (debt['id'],))
        if not item or not outside:
            return
        taken = one(conn, '''select coalesce(sum(o.cents), 0)::int c from stripe_debt_offsets o
            join stripe_transfers t on t.id=o.transfer_id
            where o.recovery_id=%s and t.status in ('sending', 'created', 'offset')''', (item['id'],))['c']
        back = min(outside, item['owner_cents'] + item['streamer_cents'] - taken)
        if back > 0:
            _returned(conn, item, back)
            audit_event(conn, 'payment.stripe_debt_returned', 'stripe_recoveries', item['id'],
                        details={'payment_id': str(item['payment_id']), 'amount_cents': back})


def _plan(payment_id) -> list:
    """Sob a trava da venda, registra o que reverter (e o que já nasce dívida). Devolve as reversões a enviar."""
    with tx() as conn:
        payment = stripe_splits._payment(conn, payment_id, lock=True)
        split = stripe_splits._record(conn, payment)
        if _blocked(conn, payment):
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
                        owner_cents, streamer_cents, status, claimed_at, created_at)
                        values (%s,%s,%s,%s,%s,%s,%s,%s) returning id''',
                           (payment_id, row['id'], row['recipient_user_id'], part['owner'], part['streamer'], status,
                            timeutil.now(), timeutil.now()))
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


def _finish(recovery_id, payment_id, reversal_id: str | None, cents: int, returned: int) -> None:
    """Encerra um pedido: `returned` voltou à plataforma; o que faltar de `cents` vira dívida."""
    with tx() as conn:
        payment = stripe_splits._payment(conn, payment_id, lock=True)
        item = one(conn, "select * from stripe_recoveries where id=%s and status='sending' for update", (recovery_id,))
        if not item:
            return
        if returned > 0:
            _returned(conn, item, returned)
            audit_event(conn, 'payment.stripe_reversal_created', 'stripe_recoveries', recovery_id,
                        details={'payment_id': str(payment_id), 'reversal_id': reversal_id, 'amount_cents': returned})
        if returned < cents:
            conn.execute("update stripe_recoveries set status='debt', updated_at=%s where id=%s",
                         (timeutil.now(), recovery_id))
            _debt_notice(conn, payment_id, recovery_id, cents - returned)
        stripe_splits._record(conn, payment)


def _reverse(recovery_id) -> None:
    """Uma reversão: confere no Stripe antes de pedir, para nunca reverter duas vezes."""
    with tx() as conn:
        item = one(conn, '''select r.*, t.stripe_transfer_id from stripe_recoveries r
                            join stripe_transfers t on t.id=r.transfer_id where r.id=%s and r.status='sending' ''',
                   (recovery_id,))
        if not item:
            return
        conn.execute('update stripe_recoveries set claimed_at=%s where id=%s', (timeutil.now(), recovery_id))
    client, path = StripeProvider(), f"/transfers/{item['stripe_transfer_id']}"
    cents = item['owner_cents'] + item['streamer_cents']
    listed = client.request('GET', f'{path}/reversals', params={'limit': 100}).get('data') or []
    mine = next((r for r in listed if (r.get('metadata') or {}).get('recovery_id') == str(recovery_id)), None)
    if mine:   # o pedido anterior chegou; a resposta é que se perdeu
        return _finish(recovery_id, item['payment_id'], mine['id'], cents, cents)
    with tx() as conn:   # a situação da venda pode ter mudado desde o planejamento
        payment = stripe_splits._payment(conn, item['payment_id'], lock=True)
        if _blocked(conn, payment):   # nada chegou ao Stripe: o excesso volta a aparecer para revisão
            if one(conn, "delete from stripe_recoveries where id=%s and status='sending' returning id", (recovery_id,)):
                audit_event(conn, 'payment.stripe_reversal_cancelled', 'stripe_recoveries', recovery_id,
                            details={'payment_id': str(item['payment_id']), 'amount_cents': cents})
            stripe_splits._record(conn, payment)
            return
    # Revertido por fora (painel do Stripe) conta: pede só o que falta.
    before = min(cents, _outside(client, item))
    if before == cents:
        return _finish(recovery_id, item['payment_id'], None, cents, cents)
    # O Stripe guarda também o erro 500 sob a chave: depois de uma hora sem nada lá, usa outra.
    attempt = int((timeutil.now() - item['created_at']) / stripe_splits.NEW_KEY_AFTER)
    try:
        created = client.request('POST', f'{path}/reversals', data={
            'amount': cents - before, 'metadata[recovery_id]': str(recovery_id),
            'metadata[payment_id]': str(item['payment_id'])},
            idempotency_key=f"tdf-reversal:{recovery_id}:{max(0, attempt)}:{cents - before}")
    except AppError as exc:
        status = (exc.extra or {}).get('http')
        if exc.code == 'stripe_error' and status == 400:   # recusa do pedido (sem saldo): o que faltar é dívida
            return _finish(recovery_id, item['payment_id'], None, cents, min(cents, _outside(client, item)))
        with tx() as conn:   # sem resposta, ou chave/permissão: não vira dívida; é conferida depois
            audit_event(conn, 'payment.stripe_reversal_unknown', 'stripe_recoveries', recovery_id,
                        details={'payment_id': str(item['payment_id']), 'amount_cents': cents, 'http': status})
            if exc.code == 'stripe_error':
                stripe_splits._alert(conn, item['payment_id'], f'O Stripe recusou a reversão (HTTP {status}). '
                                     'Confira a chave e as permissões.', f'reversal:{recovery_id}')
        return None
    _finish(recovery_id, item['payment_id'], created['id'], cents, cents)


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
        debtors = [r['recipient_user_id'] for r in all_(conn, '''select distinct recipient_user_id
                from stripe_recoveries where status='debt' and recipient_user_id is not null''')]
    settle_debts(debtors, strict=False)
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
