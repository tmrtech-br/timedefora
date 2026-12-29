"""Divisão por venda paga no Stripe (SOMENTE modo teste) e transferência a quem recebe. Card 597, pacote 3.

Os valores de proprietário e streamer são os das apurações que já existem; aqui nada é recalculado. Venda paga no
Stripe é origem de teste e nunca entra no repasse por Pix, então não há pagamento em dobro entre os dois caminhos.

Uma transferência por venda e pessoa (quem é proprietário e streamer recebe as duas partes juntas), ligada à
cobrança de origem (`source_transaction`, obrigatório no Brasil). Sem `application_fee`."""
import logging
from datetime import timedelta

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from ..core.errors import AppError, conflict, not_found
from . import stripe_accounts, stripe_provider, streamer_commissions
from .stripe_provider import StripeProvider

log = logging.getLogger(__name__)
MIN_AGE = timedelta(days=7)        # decisão do dono: estorno dentro do prazo não precisa de reversão
CLAIM_TTL = timedelta(minutes=5)   # envio sem resposta: depois disso, confere no Stripe e tenta de novo

HOLDS = {
    'sem_apuracao': 'Sessão ainda não apurada.',
    'apuracao_retida': 'Apuração retida para revisão.',
    'ja_pago': 'Apuração já marcada como paga.',
    'estorno_pendente': 'Há estorno em andamento.',
    'venda_nao_cobre': 'A venda não cobre as partes.',
    'donos_diferentes': 'A venda envolve consoles de donos diferentes; revise à mão.',
    'sem_conta_no_site': 'Streamer sem conta no site.',
    'fora_do_teste': 'Pessoa fora da lista de teste.',
    'conta_nao_ativa': 'Conta no Stripe ainda não está ativa.',
}


def _compute(conn, payment: dict) -> dict:
    root = payment['reservation_id']
    chain = streamer_commissions._chain(conn, root)
    holds = []
    owner_rows = all_(conn, '''select owner_user_id, owner_cents, status from owner_settlements
                                where reservation_id = any(%s) and status not in ('cancelled', 'rejected')''', (chain,))
    any_owner = one(conn, '''select 1 from reservations where id = any(%s) and owner_user_id is not null limit 1''', (chain,))
    if any_owner and not one(conn, 'select 1 from owner_settlements where reservation_id = any(%s) limit 1', (chain,)):
        holds.append('sem_apuracao')
    streamer = one(conn, f'''select {stripe_accounts._STREAMER_USER} user_id from coupon_redemptions cr
                              join streamers s on s.id=cr.streamer_id where cr.reservation_id=%s''', (root,))
    commission = one(conn, 'select amount_cents, status from streamer_commissions where reservation_id=%s', (root,))
    if streamer and not commission:
        holds.append('sem_apuracao')
    if len({str(r['owner_user_id']) for r in owner_rows}) > 1:   # remarcação em console de outro dono
        holds.append('donos_diferentes')
    live = list(owner_rows)
    if commission and commission['status'] not in ('cancelled', 'rejected'):
        live.append(commission)
    if any(r['status'] == 'held' for r in live):
        holds.append('apuracao_retida')
    if any(r['status'] == 'paid' for r in live):
        holds.append('ja_pago')
    refunds = one(conn, '''select coalesce(sum(amount_cents) filter (where status='completed'), 0) done,
                                  count(*) filter (where status in ('requested', 'processing')) open
                             from refunds where payment_id=%s''', (payment['id'],))
    if refunds['open']:
        holds.append('estorno_pendente')
    owner_cents = sum(r['owner_cents'] for r in owner_rows)
    streamer_cents = commission['amount_cents'] if commission and commission['status'] not in ('cancelled', 'rejected') else 0
    platform = payment['amount_cents'] - refunds['done'] - owner_cents - streamer_cents
    if platform < 0:
        holds.append('venda_nao_cobre')
    return {'total_cents': payment['amount_cents'], 'refunded_cents': refunds['done'], 'owner_cents': owner_cents,
            'streamer_cents': streamer_cents, 'platform_cents': platform,
            'owner_user_id': owner_rows[0]['owner_user_id'] if owner_rows else None,
            'streamer_user_id': streamer['user_id'] if streamer else None,
            'hold_reason': holds[0] if holds else None}


def _record(conn, payment: dict) -> dict:
    split = _compute(conn, payment)
    columns = list(split)
    conn.execute(f'''insert into stripe_splits(payment_id, {', '.join(columns)}, updated_at)
        values (%s, {', '.join(['%s'] * len(columns))}, %s)
        on conflict (payment_id) do update set {', '.join(f'{c}=excluded.{c}' for c in columns)},
            updated_at=excluded.updated_at''', (payment['id'], *split.values(), timeutil.now()))
    return split


def _payment(conn, payment_id, lock: bool = False) -> dict:
    row = one(conn, f'''select id, reservation_id, status, provider, provider_payment_id, amount_cents, approved_at,
                               is_duplicate from payments where id=%s {'for update' if lock else ''}''', (payment_id,))
    if not row or row['provider'] != 'stripe' or row['is_duplicate']:
        raise not_found('Venda do Stripe não encontrada.')
    return row


def record_due(limit: int = 50) -> int:
    """Worker: registra (ou atualiza) a divisão das vendas do Stripe que já têm apuração."""
    if not stripe_provider.secret_key():
        return 0
    with tx() as conn:
        rows = all_(conn, '''select p.id from payments p left join stripe_splits s on s.payment_id=p.id
            where p.provider='stripe' and not p.is_duplicate and p.status in ('approved', 'refunded', 'charged_back')
              and p.created_at >= %s
              and (exists (select 1 from owner_settlements o where o.reservation_id=p.reservation_id)
                   or exists (select 1 from streamer_commissions c where c.reservation_id=p.reservation_id)
                   or s.payment_id is not null)
            order by s.updated_at nulls first limit %s''', (timeutil.now() - timedelta(days=90), limit))
    for row in rows:
        with tx() as conn:
            _record(conn, _payment(conn, row['id']))
    return len(rows)


def _shares(split: dict) -> dict:
    """{usuário: partes}. Streamer sem conta no site fica na chave None."""
    out: dict = {}
    for role, user in (('owner', split['owner_user_id']), ('streamer', split['streamer_user_id'])):
        if split[f'{role}_cents'] > 0:
            entry = out.setdefault(str(user) if user else None, {'owner_cents': 0, 'streamer_cents': 0})
            entry[f'{role}_cents'] += split[f'{role}_cents']
    return out


def _roles(row: dict) -> list[str]:
    return [role for role in ('owner', 'streamer') if row[f'{role}_cents'] > 0]


def _checked_charge(payment: dict, refunded: int) -> str:
    """A cobrança de origem, relida no Stripe: paga, do mesmo valor, sem contestação nem estorno que não conhecemos."""
    intent = StripeProvider().request('GET', f"/payment_intents/{payment['provider_payment_id']}",
                                      params={'expand[]': 'latest_charge'})
    charge = intent.get('latest_charge')
    if (not isinstance(charge, dict) or not charge.get('paid') or charge.get('disputed')
            or charge.get('currency') != 'brl' or charge.get('amount') != payment['amount_cents']
            or int(charge.get('amount_refunded') or 0) != refunded):
        raise conflict('stripe_charge_mismatch', 'A cobrança no Stripe não confere com a venda. Revise antes de transferir.')
    return charge['id']


def _sent(payment_id) -> list[dict]:
    """Transferências que o Stripe já tem para esta venda (cobre resposta perdida e idempotência vencida)."""
    listed = StripeProvider().request('GET', '/transfers', params={'transfer_group': f'payment:{payment_id}', 'limit': 100})
    return [t for t in listed.get('data') or [] if not t.get('reversed')
            or int(t.get('amount_reversed') or 0) < int(t.get('amount') or 0)]


def _adopt(conn, payment_id, split: dict, wanted: list[str], found: dict) -> None:
    """Transferência que existe no Stripe e não está como criada aqui: registra; nunca cria outra igual."""
    meta = found.get('metadata') or {}
    roles = str(meta.get('roles') or '').split('+')
    if not set(roles) & set(wanted) or one(conn, 'select 1 from stripe_transfers where stripe_transfer_id=%s',
                                           (found['id'],)):
        return
    conn.execute("""delete from stripe_transfers where payment_id=%s and status<>'created'
                    and ((owner_cents>0 and %s) or (streamer_cents>0 and %s))""",
                 (payment_id, 'owner' in roles, 'streamer' in roles))
    conn.execute("""insert into stripe_transfers(payment_id, recipient_user_id, owner_cents, streamer_cents, status,
            account_id, stripe_transfer_id) values (%s,%s,%s,%s,'created',%s,%s)""",
                 (payment_id, meta.get('user_id') or None, split['owner_cents'] if 'owner' in roles else 0,
                  split['streamer_cents'] if 'streamer' in roles else 0, found.get('destination'), found['id']))


def transfer(payment_id, actor_id: str) -> list[dict]:
    """Transfere as partes desta venda. Repetir nunca paga duas vezes."""
    if not stripe_provider.configured():
        raise AppError(503, 'stripe_unavailable', 'Stripe de teste não configurado.')
    with tx(actor_id) as conn:
        payment = _payment(conn, payment_id, lock=True)
        if payment['status'] != 'approved':
            raise conflict('payment_not_approved', 'Só venda aprovada pode ser transferida.')
        if not payment['approved_at'] or payment['approved_at'] > timeutil.now() - MIN_AGE:
            raise conflict('sale_too_recent', 'Só vendas com mais de 7 dias entram no repasse.')
        split = _record(conn, payment)
    if split['hold_reason']:
        raise conflict('split_held', HOLDS[split['hold_reason']])
    shares = _shares(split)
    if not shares:
        raise conflict('nothing_to_transfer', 'Nesta venda não há parte de proprietário nem de streamer.')

    blocked, accounts = {}, {}
    for user_id in shares:
        if user_id is None:
            blocked[user_id] = 'sem_conta_no_site'
            continue
        with tx() as conn:
            listed = stripe_accounts.enabled_for(conn, user_id)
        if not listed:
            blocked[user_id] = 'fora_do_teste'
        elif stripe_accounts.sync(user_id) != 'active':   # relê a conta no Stripe antes de mandar dinheiro
            blocked[user_id] = 'conta_nao_ativa'
        else:
            with tx() as conn:
                accounts[user_id] = one(conn, 'select account_id from stripe_accounts where user_id=%s',
                                        (user_id,))['account_id']
    charge = _checked_charge(payment, split['refunded_cents']) if accounts else None
    sent = _sent(payment['id']) if accounts else []

    results, claimed = [], []
    now = timeutil.now()
    with tx(actor_id) as conn:
        current = _payment(conn, payment_id, lock=True)   # serializa duas execuções da mesma venda
        if current['status'] != 'approved' or _record(conn, current) != split:
            raise conflict('split_changed', 'A venda mudou enquanto conferíamos. Tente de novo.')
        for user_id, part in shares.items():
            # Parte que o Stripe já tem (registrada aqui ou só lá) sai da conta; o resto segue.
            for found in sent:
                _adopt(conn, payment_id, split, _roles(part), found)
            done = {role for role in ('owner', 'streamer') if one(conn, f"""select 1 from stripe_transfers
                    where payment_id=%s and status='created' and {role}_cents>0""", (payment_id,))}
            part = {f'{role}_cents': 0 if role in done else part[f'{role}_cents'] for role in ('owner', 'streamer')}
            roles = _roles(part)
            if not roles:
                results.append({'roles': sorted(done), 'status': 'already_sent'})
                continue
            rows = all_(conn, """select * from stripe_transfers where payment_id=%s and status<>'created'
                                  and ((owner_cents>0 and %s) or (streamer_cents>0 and %s)) for update""",
                        (payment_id, 'owner' in roles, 'streamer' in roles))
            if any(r['status'] == 'sending' and r['claimed_at'] > now - CLAIM_TTL for r in rows):
                results.append({'roles': roles, 'status': 'in_progress'})
                continue
            attempts = max((r['attempts'] for r in rows), default=0)
            conn.execute('delete from stripe_transfers where id = any(%s)', ([r['id'] for r in rows],))
            status = 'held' if user_id in blocked else 'sending'
            row = one(conn, '''insert into stripe_transfers(payment_id, recipient_user_id, owner_cents, streamer_cents,
                    status, hold_reason, attempts, claimed_at, account_id) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    returning id''', (payment_id, user_id, part['owner_cents'], part['streamer_cents'], status,
                                      blocked.get(user_id), attempts, now, accounts.get(user_id)))
            if status == 'held':
                audit_event(conn, 'payment.stripe_transfer_held', 'stripe_transfers', row['id'],
                            details={'payment_id': str(payment_id), 'reason': blocked[user_id]})
                results.append({'roles': roles, 'status': 'held', 'reason': HOLDS[blocked[user_id]]})
            else:
                claimed.append({'id': row['id'], 'user_id': user_id, 'roles': roles, 'attempts': attempts,
                                'amount': part['owner_cents'] + part['streamer_cents']})

    for item in claimed:
        results.append(_send(payment_id, charge, accounts[item['user_id']], item, actor_id))
    return results


def _send(payment_id, charge: str, account_id: str, item: dict, actor_id: str) -> dict:
    roles = '+'.join(item['roles'])
    try:
        created = StripeProvider().request('POST', '/transfers', data={
            'amount': item['amount'], 'currency': 'brl', 'destination': account_id, 'source_transaction': charge,
            'transfer_group': f'payment:{payment_id}', 'metadata[payment_id]': str(payment_id),
            'metadata[roles]': roles, 'metadata[user_id]': item['user_id']},
            idempotency_key=f"tdf-transfer:{payment_id}:{roles}:{item['attempts']}")
    except AppError as exc:
        if exc.code != 'stripe_error':   # sem resposta: pode ter criado. Fica "enviando" e a próxima vez confere.
            return {'roles': item['roles'], 'status': 'unknown', 'reason': 'Sem resposta do Stripe; tente em 5 minutos.'}
        with tx(actor_id) as conn:   # recusa definitiva: a próxima tentativa usa outra chave
            conn.execute('''update stripe_transfers set status='failed', attempts=attempts+1, updated_at=%s
                             where id=%s''', (timeutil.now(), item['id']))
            audit_event(conn, 'payment.stripe_transfer_failed', 'stripe_transfers', item['id'],
                        details={'payment_id': str(payment_id)})
        return {'roles': item['roles'], 'status': 'failed', 'reason': 'O Stripe recusou a transferência.'}
    with tx(actor_id) as conn:
        conn.execute('''update stripe_transfers set status='created', stripe_transfer_id=%s, updated_at=%s
                         where id=%s''', (created['id'], timeutil.now(), item['id']))
        audit_event(conn, 'payment.stripe_transfer_created', 'stripe_transfers', item['id'],
                    details={'payment_id': str(payment_id), 'transfer_id': created['id'], 'amount_cents': item['amount']})
    return {'roles': item['roles'], 'status': 'created'}


def admin_listing(conn) -> list[dict]:
    rows = all_(conn, '''select s.payment_id, r.code reservation_code, p.approved_at, s.total_cents, s.refunded_cents,
            s.owner_cents, s.streamer_cents, s.platform_cents, s.hold_reason,
            o.username owner_username, m.username streamer_username,
            coalesce((select json_agg(json_build_object('status', t.status, 'amount_cents', t.owner_cents + t.streamer_cents,
                        'reason', t.hold_reason) order by t.created_at) from stripe_transfers t
                       where t.payment_id=s.payment_id), '[]'::json) transfers
        from stripe_splits s join payments p on p.id=s.payment_id join reservations r on r.id=p.reservation_id
        left join users o on o.id=s.owner_user_id left join users m on m.id=s.streamer_user_id
        order by p.approved_at desc nulls last limit 100''')
    now = timeutil.now()
    for row in rows:
        row['hold'] = HOLDS.get(row.pop('hold_reason'))
        row['eligible'] = bool(row['approved_at'] and row['approved_at'] <= now - MIN_AGE)
        for item in row['transfers']:
            item['reason'] = HOLDS.get(item['reason'])
    return rows
