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
from . import notifications, owner_payouts, payout_deadline, stripe_accounts, stripe_provider, streamer_commissions
from .stripe_provider import StripeProvider

log = logging.getLogger(__name__)
CLAIM_TTL = timedelta(minutes=5)   # envio sem resposta: depois disso, confere no Stripe e tenta de novo
# O Stripe guarda também o erro 500 sob a chave: depois deste prazo, sem nada no Stripe, a tentativa usa outra.
NEW_KEY_AFTER = timedelta(hours=1)

HOLDS = {
    'sem_apuracao': 'Sessão ainda não apurada.',
    'apuracao_retida': 'Apuração retida para revisão.',
    'ja_pago': 'Apuração já marcada como paga.',
    'estorno_pendente': 'Há estorno em andamento.',
    'venda_nao_cobre': 'A venda não cobre as partes.',
    'donos_diferentes': 'A venda envolve consoles de donos diferentes; revise à mão.',
    'sem_conta_no_site': 'Streamer sem conta no site.',
    'parte_em_analise': 'Parte do streamer retida para análise da venda.',
    'sem_pix': 'Cadastre sua chave Pix nas configurações de recebimento do portal.',
    'fora_do_teste': 'Pessoa fora da lista de teste.',
    'conta_nao_ativa': 'Conta no Stripe ainda não está ativa.',
    'aguarda_24h': 'Aguardando 24 horas depois do fim da sessão.',
    'transferencia_divergente': 'O Stripe tem uma transferência diferente da registrada; revise à mão.',
    'sem_saldo': 'O que sobrou da venda já foi transferido.',
}


def _payout_reference(session_dates: dict, cancel_date):
    """Uma sessão ativa bloqueia; cancelamento espera a última data de referência."""
    if session_dates['active']:
        return None
    return max((date for date in (session_dates['at'], cancel_date) if date is not None), default=None)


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
    # Card 666: retida só por fraude, a comissão não segura a parte do proprietário (a do streamer não sai).
    fraud_only = bool(commission and commission['status'] == 'held'
                      and streamer_commissions.held_only_by_fraud(conn, root))
    if commission and not fraud_only and commission['status'] not in ('cancelled', 'rejected', 'expired'):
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
    streamer_cents = commission['amount_cents'] if commission and commission['status'] not in ('cancelled', 'rejected', 'expired') else 0
    platform = payment['amount_cents'] - refunds['done'] - owner_cents - streamer_cents
    if platform < 0:
        holds.append('venda_nao_cobre')
    # Mesma espera do Pix: 24 h depois do fim da sessão, para dar tempo de abrir incidente.
    session_dates = one(conn, '''select bool_or(ended_at is null) active, max(ended_at) at
                                  from game_sessions where reservation_id = any(%s)''', (chain,))
    cancel_date = one(conn, '''select max(reference_at) at from (
        select reference_at from owner_settlements where reservation_id=any(%s) and origin='late_cancel'
        union all
        select reference_at from streamer_commissions where reservation_id=any(%s) and origin='late_cancel'
    ) dates''', (chain, chain))['at']
    ended = _payout_reference(session_dates, cancel_date)
    if not ended or ended > timeutil.now() - owner_payouts.PAYOUT_DELAY:
        holds.append('aguarda_24h')
    sent = _sent_cents(conn, payment['id'])
    kept = payment['amount_cents'] - refunds['done'] if payment['status'] == 'approved' else 0
    excess = max(0, sent['owner'] + sent['streamer'] + _divergent_cents(conn, payment['id']) - kept)
    over = sum(row['amount_cents'] for row in _divergences(conn, payment['id'])
               if _paid_roles(conn, payment['id']) & set(row['roles'].split('+')))
    if not {'apuracao_retida', 'sem_apuracao'} & set(holds):
        over += max(0, sent['owner'] - owner_cents) + max(0, sent['streamer'] - streamer_cents)
    excess = max(excess, over)
    return {'total_cents': payment['amount_cents'], 'refunded_cents': refunds['done'], 'owner_cents': owner_cents,
            'streamer_cents': streamer_cents, 'platform_cents': platform, 'excess_cents': excess,
            'owner_user_id': owner_rows[0]['owner_user_id'] if owner_rows else None,
            'streamer_user_id': streamer['user_id'] if streamer else None,
            'hold_reason': holds[0] if holds else None, 'holds': holds}


def owner_parts(conn, reservation_id, include_paid: bool = True) -> list[dict]:
    """Quanto cabe a CADA proprietário na venda (remarcação pode envolver donos diferentes)."""
    out = ('cancelled', 'rejected') if include_paid else ('cancelled', 'rejected', 'paid')
    return all_(conn, '''select o.owner_user_id user_id, u.username, sum(o.owner_cents)::bigint cents
                           from owner_settlements o join users u on u.id=o.owner_user_id
                          where o.reservation_id = any(%s) and o.status <> all(%s)
                          group by o.owner_user_id, u.username order by u.username''',
                (streamer_commissions._chain(conn, reservation_id), list(out)))


def _sent_cents(conn, payment_id) -> dict:
    """O que cada papel ficou de fato: enviado ou abatido de dívida, menos o revertido ou que virou dívida."""
    row = one(conn, '''select coalesce(sum(owner_cents), 0)::int owner, coalesce(sum(streamer_cents), 0)::int streamer
        from (select owner_cents, streamer_cents from stripe_transfers
               where payment_id=%s and status in ('created', 'offset')
              union all
              select -owner_cents, -streamer_cents from stripe_recoveries where payment_id=%s) moves''',
              (payment_id, payment_id))
    return {'owner': row['owner'], 'streamer': row['streamer']}


def _paid_roles(conn, payment_id) -> set[str]:
    """Papéis que já tiveram transferência nesta venda (cada um sai uma vez só, mesmo se depois revertido)."""
    row = one(conn, '''select coalesce(sum(owner_cents), 0) owner, coalesce(sum(streamer_cents), 0) streamer
                         from stripe_transfers where payment_id=%s and status in ('created', 'offset')''', (payment_id,))
    return {role for role in ('owner', 'streamer') if row[role]}


def _divergences(conn, payment_id) -> list[dict]:
    """Só as que ainda não receberam baixa."""
    return all_(conn, '''select transfer_id, roles, amount_cents from stripe_divergences
                         where payment_id=%s and resolved_at is null''', (payment_id,))


def _divergent_cents(conn, payment_id) -> int:
    return sum(row['amount_cents'] for row in _divergences(conn, payment_id))


def _divergent_roles(conn, payment_id) -> set[str]:
    return {role for row in _divergences(conn, payment_id) for role in row['roles'].split('+')}


def resolve_divergence(payment_id, transfer_id: str, actor_id: str, reason: str) -> None:
    """Baixa de uma divergência: só depois de revertida por inteiro no Stripe, conferido na hora."""
    if not stripe_provider.configured():
        raise AppError(503, 'stripe_unavailable', 'Stripe de teste não configurado.')
    with tx() as conn:
        row = one(conn, '''select roles, amount_cents from stripe_divergences
                           where payment_id=%s and transfer_id=%s and resolved_at is null''', (payment_id, transfer_id))
    if not row:
        raise not_found('Divergência não encontrada.')
    found = StripeProvider().request('GET', f'/transfers/{transfer_id}')
    left = 0 if found.get('reversed') else int(found.get('amount') or 0) - int(found.get('amount_reversed') or 0)
    if left > 0:
        if left != row['amount_cents']:
            with tx(actor_id) as conn:   # reversão parcial: passa a contar só o que continua lá
                _payment(conn, payment_id, lock=True)
                conn.execute('''update stripe_divergences set amount_cents=%s
                                 where transfer_id=%s and resolved_at is null''', (left, transfer_id))
                audit_event(conn, 'payment.stripe_divergence_reduced', 'stripe_transfers', payment_id, reason=reason,
                            details={'payment_id': str(payment_id), 'transfer_id': transfer_id,
                                     'before_cents': row['amount_cents'], 'amount_cents': left})
                _record(conn, _payment(conn, payment_id))
        raise conflict('not_reversed', 'Reverta a transferência inteira no Stripe antes de dar baixa.')
    with tx(actor_id) as conn:
        _payment(conn, payment_id, lock=True)
        if one(conn, '''select 1 from stripe_transfers where payment_id=%s and status='sending' and claimed_at > %s''',
               (payment_id, timeutil.now() - CLAIM_TTL)):
            raise conflict('in_progress', 'Há um envio em andamento nesta venda. Tente em 5 minutos.')
        if not one(conn, '''update stripe_divergences set resolved_at=%s, resolved_by=%s, resolve_reason=%s
                            where transfer_id=%s and resolved_at is null returning transfer_id''',
                   (timeutil.now(), actor_id, reason, transfer_id)):
            raise conflict('already_resolved', 'Esta divergência já recebeu baixa.')
        # O envio que ficou esperando usa outra chave: a antiga devolveria a transferência revertida.
        roles = row['roles'].split('+')
        conn.execute('''update stripe_transfers set status='failed', attempts=attempts+1, sent_since=null
                         where payment_id=%s and status='sending' and ((owner_cents>0 and %s) or (streamer_cents>0 and %s))''',
                     (payment_id, 'owner' in roles, 'streamer' in roles))
        audit_event(conn, 'payment.stripe_divergence_resolved', 'stripe_transfers', payment_id, reason=reason,
                    details={'payment_id': str(payment_id), 'transfer_id': transfer_id})
        _record(conn, _payment(conn, payment_id))


def _alert(conn, payment_id, message: str, dedupe: str) -> None:
    """Problema com dinheiro já enviado: os superadministradores são avisados."""
    code = one(conn, '''select r.code from payments p join reservations r on r.id=p.reservation_id
                         where p.id=%s''', (payment_id,))['code']
    alert_superadmins(conn, message, f'venda {code}', dedupe)


def settle_items(conn, payment_id=None, batch_id=None) -> None:
    """Item de lote dado como pendente ou falho cujo dinheiro já saiu (conferência ou botão) passa a enviado."""
    conn.execute("""update stripe_batch_items i set status='sent', reason=null
        from stripe_splits s where s.payment_id=i.payment_id
          -- retida só muda no lote ainda aberto (ou no que está fechando); lote antigo fica como foi
          and (i.status in ('retry', 'failed') or (i.status='held' and (i.batch_id=%s
               or exists (select 1 from stripe_batches b where b.id=i.batch_id and b.finished_at is null))))
          and (i.payment_id=%s or i.batch_id=%s)
          and exists (select 1 from stripe_transfers t where t.payment_id=i.payment_id and t.status in ('created', 'offset'))
          and least(s.owner_cents + s.streamer_cents, s.total_cents - s.refunded_cents) <=
              (select coalesce(sum(t.owner_cents + t.streamer_cents), 0) from stripe_transfers t
                where t.payment_id=i.payment_id and t.status in ('created', 'offset'))""", (batch_id, payment_id, batch_id))


def superadmins(conn) -> list:
    return all_(conn, '''select distinct u.id from users u
            join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
            join roles r on r.id=ra.role_id where r.code='superadmin' and u.status='active' ''')


def alert_superadmins(conn, message: str, code: str, dedupe: str) -> None:
    for user in superadmins(conn):
        notifications.notify(conn, str(user['id']), 'stripe_money_alert', {'aviso': message, 'codigo': code},
                             dedupe=f"stripe-alert:{dedupe}:{user['id']}", link='/admin/repasses')


# Com estas retenções o valor devido ainda não é certo: nada é revertido sozinho.
NO_REVERSAL = ('apuracao_retida', 'sem_apuracao', 'estorno_pendente', 'donos_diferentes')


def _record(conn, payment: dict) -> dict:
    split = _compute(conn, payment)
    holds = split.pop('holds')
    before = one(conn, 'select excess_cents from stripe_splits where payment_id=%s', (payment['id'],))
    if split['excess_cents'] > (before['excess_cents'] if before else 0):
        audit_event(conn, 'payment.stripe_refund_after_transfer', 'stripe_splits', payment['id'],
                    details={'excess_cents': split['excess_cents']})
        blocked = reversal_blocker(holds, _divergences(conn, payment['id']))
        _alert(conn, payment['id'], 'Há valor já transferido a mais, por estorno ou revisão. ' +
               (f'A reversão automática está bloqueada, confira em Repasses: {blocked}' if blocked
                else 'A reversão é automática.'),
               f"excess:{payment['id']}:{split['excess_cents']}:{'manual' if blocked else 'auto'}")
    elif split['excess_cents'] and (blocked := reversal_blocker(holds, _divergences(conn, payment['id']))):
        _alert(conn, payment['id'], 'Há valor transferido a mais e a reversão automática está bloqueada, '
               f'confira em Repasses: {blocked}', f"excess:{payment['id']}:{split['excess_cents']}:manual")
    columns = list(split)
    conn.execute(f'''insert into stripe_splits(payment_id, {', '.join(columns)}, updated_at)
        values (%s, {', '.join(['%s'] * len(columns))}, %s)
        on conflict (payment_id) do update set {', '.join(f'{c}=excluded.{c}' for c in columns)},
            updated_at=excluded.updated_at''', (payment['id'], *split.values(), timeutil.now()))
    return split


def reversal_blocker(holds: list, divergences: list) -> str | None:
    """Por que o excesso desta venda não é revertido sozinho (olha TODAS as retenções, não só a primeira)."""
    if divergences:
        return 'há transferência divergente no Stripe.'
    return next((HOLDS[h] for h in holds if h in NO_REVERSAL), None)


def _payment(conn, payment_id, lock: bool = False) -> dict:
    row = one(conn, f'''select p.id, p.reservation_id, p.status, p.provider, p.provider_payment_id, p.amount_cents,
                               p.approved_at, p.is_duplicate, r.owner_payout_days, r.streamer_payout_days,
                               (select max(op.created_at) from owner_payouts op join owner_settlements os on os.id=op.settlement_id
                                 where os.reservation_id=p.reservation_id and op.status not in ('paid','cancelled')) owner_payout_created_at
                        from payments p join reservations r on r.id=p.reservation_id
                        where p.id=%s {'for update of p' if lock else ''}''', (payment_id,))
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
              and (p.created_at >= %s
                   or exists (select 1 from stripe_transfers t where t.payment_id=p.id and t.status in ('created', 'offset')))
              and (exists (select 1 from owner_settlements o where o.reservation_id=p.reservation_id)
                   or exists (select 1 from streamer_commissions c where c.reservation_id=p.reservation_id)
                   or s.payment_id is not null)
            order by s.updated_at nulls first limit %s''', (timeutil.now() - timedelta(days=90), limit))
    done = 0
    for row in rows:
        try:
            with tx() as conn:
                _record(conn, _payment(conn, row['id']))
            done += 1
        except Exception as exc:   # uma venda com problema não trava as outras
            log.warning('Divisão Stripe falhou: %s', getattr(exc, 'code', type(exc).__name__))
    return done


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


def _reconcile(payment_id, actor_id, reason: str) -> set[str]:
    """Traz para o banco o que o Stripe já tem desta venda. Devolve os papéis bloqueados por divergência."""
    listed = _sent(payment_id)
    with tx() as conn:
        known = {r['stripe_transfer_id'] for r in all_(conn, '''select stripe_transfer_id from stripe_transfers
                    where payment_id=%s and status='created' ''', (payment_id,))}
        payment = _payment(conn, payment_id)
    with tx() as conn:
        divergent = _divergent_roles(conn, payment_id)
        known |= {r['transfer_id'] for r in all_(conn, 'select transfer_id from stripe_divergences where payment_id=%s',
                                                 (payment_id,))}
    unknown = [t for t in listed if t['id'] not in known]
    if not unknown:
        return divergent
    intent = StripeProvider().request('GET', f"/payment_intents/{payment['provider_payment_id']}")
    charge = intent.get('latest_charge')
    charge = charge.get('id') if isinstance(charge, dict) else charge
    blocked: set[str] = set(divergent)
    with tx(actor_id) as conn:
        _payment(conn, payment_id, lock=True)
        split = one(conn, 'select owner_cents, streamer_cents from stripe_splits where payment_id=%s', (payment_id,))
        for found in unknown:
            if one(conn, 'select 1 from stripe_transfers where stripe_transfer_id=%s', (found['id'],)):
                continue
            meta = found.get('metadata') or {}
            roles = [r for r in ('owner', 'streamer') if r in str(meta.get('roles') or '').split('+')]
            rows = all_(conn, '''select * from stripe_transfers where payment_id=%s and status not in ('created', 'offset')
                                  and ((owner_cents>0 and %s) or (streamer_cents>0 and %s)) for update''',
                        (payment_id, 'owner' in roles, 'streamer' in roles))
            if one(conn, 'select 1 from stripe_transfers where stripe_transfer_id=%s', (found['id'],)):
                continue   # o envio gravou enquanto esperávamos a linha
            source = rows or ([split] if split else [])
            expected = {role: sum(r[f'{role}_cents'] for r in source) if role in roles else 0
                        for role in ('owner', 'streamer')}
            amount = int(found.get('amount') or 0)
            offset = sum(r['offset_cents'] for r in rows)
            account = rows[0]['account_id'] if rows else None
            # Papel que já saiu e aparece de novo no Stripe é pagamento em dobro: avisa, não registra por cima.
            doubled = any(one(conn, f"""select 1 from stripe_transfers where payment_id=%s and status in ('created', 'offset')
                                        and {role}_cents>0 and stripe_transfer_id is distinct from %s""",
                             (payment_id, found['id']))
                          for role in roles)
            details = {'payment_id': str(payment_id), 'transfer_id': found['id'], 'amount_cents': amount}
            if (doubled or not roles or found.get('currency') != 'brl' or found.get('source_transaction') != charge
                    or amount != sum(expected.values()) - offset or (account and found.get('destination') != account)):
                marked = roles or ['owner', 'streamer']
                blocked |= set(marked)
                conn.execute('''insert into stripe_divergences(transfer_id, payment_id, roles, amount_cents)
                    values (%s,%s,%s,%s) on conflict (transfer_id) do nothing''',
                             (found['id'], payment_id, '+'.join(marked), amount))
                audit_event(conn, 'payment.stripe_transfer_mismatch', 'stripe_transfers', payment_id,
                            reason=reason, details=details)
                _alert(conn, payment_id, 'Há no Stripe uma transferência diferente da registrada.',
                       f"mismatch:{found['id']}")
                continue
            debts = all_(conn, 'select recovery_id, cents from stripe_debt_offsets where transfer_id = any(%s)',
                         ([r['id'] for r in rows],))
            conn.execute('delete from stripe_transfers where id = any(%s)', ([r['id'] for r in rows],))
            row = one(conn, '''insert into stripe_transfers(payment_id, recipient_user_id, owner_cents,
                    streamer_cents, status, account_id, stripe_transfer_id, batch_id, updated_at, offset_cents)
                    values (%s,%s,%s,%s,'created',%s,%s,%s,%s,%s) returning id''',
                      (payment_id, meta.get('user_id') or None, expected['owner'], expected['streamer'],
                       found.get('destination'), found['id'], next((r['batch_id'] for r in rows), None), timeutil.now(), offset))
            for debt in debts:   # o abatimento acompanha a linha adotada
                conn.execute('insert into stripe_debt_offsets(recovery_id, transfer_id, cents) values (%s,%s,%s)',
                             (debt['recovery_id'], row['id'], debt['cents']))
            audit_event(conn, 'payment.stripe_transfer_adopted', 'stripe_transfers', row['id'], reason=reason,
                        details=details)
            settle_items(conn, payment_id=payment_id)
    return blocked


def reconcile_sending(limit: int = 10) -> int:
    """Worker: envio que ficou sem resposta é conferido no Stripe, mesmo que ninguém toque no botão."""
    if not stripe_provider.secret_key():
        return 0
    with tx() as conn:   # quem foi conferido há mais tempo vai primeiro
        rows = all_(conn, '''select payment_id from stripe_transfers where status='sending' and claimed_at < %s
                              group by payment_id order by min(checked_at) nulls first limit %s''',
                    (timeutil.now() - CLAIM_TTL, limit))
    for row in rows:
        with tx() as conn:
            conn.execute("update stripe_transfers set checked_at=%s where payment_id=%s and status='sending'",
                         (timeutil.now(), row['payment_id']))
        try:
            _reconcile(row['payment_id'], None, 'reconciliação automática')
            with tx() as conn:   # regrava a divisão: estorno ocorrido no meio tempo aparece
                _record(conn, _payment(conn, row['payment_id']))
        except Exception as exc:
            log.warning('Reconciliação de transferência falhou: %s', getattr(exc, 'code', type(exc).__name__))
    return len(rows)


def _mature_roles(payment: dict, now, days: int = 7) -> set[str]:
    """Aplica o prazo vigente; data do repasse existente só supre a parcela correspondente."""
    return {role for role in ('owner', 'streamer')
            if (base := payment.get('approved_at') or payment.get(f'{role}_payout_created_at'))
            and base + timedelta(days=days) <= now}


def _partition_roles(part: dict, already_sent: set[str], mature_roles: set[str]) -> tuple[list[str], dict]:
    waiting = [role for role in ('owner', 'streamer')
               if part[f'{role}_cents'] and role not in already_sent and role not in mature_roles]
    ready = {f'{role}_cents': 0 if role in already_sent or role not in mature_roles else part[f'{role}_cents']
             for role in ('owner', 'streamer')}
    return waiting, ready


def transfer(payment_id, actor_id: str | None, reason: str, batch_id=None) -> list[dict]:
    """Transfere as partes desta venda. Repetir nunca paga duas vezes."""
    from . import stripe_recovery   # importado aqui: os dois módulos se usam
    if not stripe_provider.configured():
        raise AppError(503, 'stripe_unavailable', 'Stripe de teste não configurado.')
    with tx() as conn:
        _payment(conn, payment_id)
        days = payout_deadline.delay(conn).days
    divergent = _reconcile(payment_id, actor_id, reason)   # antes das retenções: o dinheiro pode já ter saído
    with tx(actor_id) as conn:
        payment = _payment(conn, payment_id, lock=True)
        split = _record(conn, payment)
    if payment['status'] != 'approved':
        raise conflict('payment_not_approved', 'Só venda aprovada pode ser transferida.')
    if not _mature_roles(payment, timeutil.now(), days):
        raise conflict('sale_too_recent', 'A venda ainda não cumpriu o prazo de repasse.')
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
            continue
        stripe_accounts.sync(user_id)   # relê a conta no Stripe antes de mandar dinheiro
        with tx() as conn:
            row = one(conn, "select account_id from stripe_accounts where user_id=%s and status='active'", (user_id,))
        if row:
            accounts[user_id] = row['account_id']
        else:
            blocked[user_id] = 'conta_nao_ativa'
    charge = _checked_charge(payment, split['refunded_cents']) if accounts else None

    stripe_recovery.settle_debts([u for u in accounts if u])   # dívida já revertida no painel não é cobrada
    results, claimed = [], []
    now = timeutil.now()
    with tx(actor_id) as conn:
        payout_deadline.lock(conn)
        days = payout_deadline.delay(conn).days
        current = _payment(conn, payment_id, lock=True)   # serializa duas execuções da mesma venda
        mature_roles = _mature_roles(current, timeutil.now(), days)
        if not mature_roles:
            raise conflict('sale_too_recent', 'A venda ainda não cumpriu o prazo de repasse.')
        no_pix = _streamer_without_pix(conn, current['reservation_id'])
        fraud_only = streamer_commissions.held_only_by_fraud(conn, current['reservation_id'])
        if current['status'] != 'approved' or _record(conn, current) != split:
            raise conflict('split_changed', 'A venda mudou enquanto conferíamos. Tente de novo.')
        sent = _sent_cents(conn, payment_id)
        # Nunca envia mais do que a venda ainda retém, somando o que já saiu, está saindo ou diverge.
        flying = one(conn, """select coalesce(sum(owner_cents + streamer_cents), 0) c from stripe_transfers
                               where payment_id=%s and status='sending' and claimed_at > %s""",
                     (payment_id, now - CLAIM_TTL))['c']
        room = (split['total_cents'] - split['refunded_cents'] - sent['owner'] - sent['streamer'] - flying
                - _divergent_cents(conn, payment_id))
        done_roles = _paid_roles(conn, payment_id)
        for user_id, part, block in _entries(shares, blocked, no_pix, fraud_only):
            done = done_roles
            waiting, part = _partition_roles(part, done, mature_roles)
            if waiting:
                results.append({'roles': waiting, 'status': 'held', 'reason': 'Aguardando prazo de repasse.'})
            roles = _roles(part)
            if not roles:
                if not waiting:
                    results.append({'roles': sorted(done), 'status': 'already_sent'})
                continue
            if divergent & set(roles):
                results.append({'roles': roles, 'status': 'held', 'reason': HOLDS['transferencia_divergente']})
                continue
            rows = all_(conn, '''select * from stripe_transfers where payment_id=%s and status not in ('created', 'offset')
                                  and ((owner_cents>0 and %s) or (streamer_cents>0 and %s)) for update''',
                        (payment_id, 'owner' in roles, 'streamer' in roles))
            if any(r['status'] == 'sending' and r['claimed_at'] > now - CLAIM_TTL for r in rows):
                results.append({'roles': roles, 'status': 'in_progress',
                                'reason': 'Envio em andamento; tente em 5 minutos.'})
                continue
            for role in ('owner', 'streamer'):
                part[f'{role}_cents'] = min(part[f'{role}_cents'], max(0, room))
                room -= part[f'{role}_cents']
            roles = _roles(part)
            if not roles:
                results.append({'roles': [], 'status': 'held', 'reason': HOLDS['sem_saldo']})
                continue
            attempts = max((r['attempts'] for r in rows), default=0)
            since = min((r['sent_since'] for r in rows if r['status'] == 'sending' and r['sent_since']), default=now)
            if since <= now - NEW_KEY_AFTER:
                attempts, since = attempts + 1, now
            conn.execute('delete from stripe_transfers where id = any(%s)', ([r['id'] for r in rows],))
            status = 'held' if block else 'sending'
            row = one(conn, '''insert into stripe_transfers(payment_id, recipient_user_id, owner_cents, streamer_cents,
                    status, hold_reason, attempts, claimed_at, account_id, batch_id, sent_since)
                    values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id''',
                      (payment_id, user_id, part['owner_cents'], part['streamer_cents'], status,
                       block, attempts, now, accounts.get(user_id), batch_id,
                       since if status == 'sending' else None))
            if status == 'held':
                room += part['owner_cents'] + part['streamer_cents']   # nada saiu
                audit_event(conn, 'payment.stripe_transfer_held', 'stripe_transfers', row['id'], reason=reason,
                            details={'payment_id': str(payment_id), 'reason': block})
                results.append({'roles': roles, 'status': 'held', 'reason': HOLDS[block]})
            else:
                total = part['owner_cents'] + part['streamer_cents']
                taken = stripe_recovery.offset_debt(conn, user_id, row['id'], total)
                if taken == total:   # tudo abateu dívida: nada a enviar
                    conn.execute("update stripe_transfers set status='offset', sent_since=null, updated_at=%s where id=%s",
                                 (timeutil.now(), row['id']))
                    results.append({'roles': roles, 'status': 'offset'})
                    continue
                claimed.append({'id': row['id'], 'user_id': user_id, 'roles': roles, 'attempts': attempts,
                                'amount': total - taken})

    for item in claimed:
        results.append(_send(payment_id, charge, accounts[item['user_id']], item, actor_id, reason))
    return results


def _streamer_without_pix(conn, reservation_id) -> bool:
    """Card 597 S1b: o repasse ao streamer exige a chave Pix no cadastro, mesmo pagando pelo Stripe."""
    from . import streamer_retention
    streamer = one(conn, '''select s.destination_enc from coupon_redemptions cr join streamers s on s.id=cr.streamer_id
                           where cr.reservation_id=%s''', (reservation_id,))
    return bool(streamer) and not streamer_retention.has_pix(streamer)


def _entries(shares: dict, blocked: dict, no_pix: bool, fraud_only: bool = False) -> list:
    """(pessoa, partes, motivo da retenção). Sem Pix, só a parte de streamer fica retida: a de proprietário sai."""
    out = []
    for user_id, part in shares.items():
        block = blocked.get(user_id)
        own = 'parte_em_analise' if fraud_only else 'sem_pix' if no_pix and not block else None
        if not own or not part['streamer_cents']:
            out.append((user_id, part, block))
            continue
        if part['owner_cents']:
            out.append((user_id, {'owner_cents': part['owner_cents'], 'streamer_cents': 0}, block))
        out.append((user_id, {'owner_cents': 0, 'streamer_cents': part['streamer_cents']}, own))
    return out


def _send(payment_id, charge: str, account_id: str, item: dict, actor_id: str, reason: str) -> dict:
    roles = '+'.join(item['roles'])
    try:
        created = StripeProvider().request('POST', '/transfers', data={
            'amount': item['amount'], 'currency': 'brl', 'destination': account_id, 'source_transaction': charge,
            'transfer_group': f'payment:{payment_id}', 'metadata[payment_id]': str(payment_id),
            'metadata[roles]': roles, 'metadata[user_id]': item['user_id']},
            idempotency_key=f"tdf-transfer:{payment_id}:{roles}:{item['attempts']}")
    except AppError as exc:
        if exc.code != 'stripe_error':   # sem resposta: pode ter criado. Fica "enviando" até a conferência.
            with tx(actor_id) as conn:
                audit_event(conn, 'payment.stripe_transfer_unknown', 'stripe_transfers', item['id'], reason=reason,
                            details={'payment_id': str(payment_id), 'amount_cents': item['amount']})
            return {'roles': item['roles'], 'status': 'unknown', 'reason': 'Sem resposta do Stripe; tente em 5 minutos.'}
        with tx(actor_id) as conn:   # recusa definitiva: a próxima tentativa usa outra chave
            conn.execute('''update stripe_transfers set status='failed', attempts=attempts+1, updated_at=%s
                             where id=%s''', (timeutil.now(), item['id']))
            audit_event(conn, 'payment.stripe_transfer_failed', 'stripe_transfers', item['id'], reason=reason,
                        details={'payment_id': str(payment_id)})
        return {'roles': item['roles'], 'status': 'failed', 'reason': 'O Stripe recusou a transferência.'}
    with tx(actor_id) as conn:
        _payment(conn, payment_id, lock=True)   # mesma trava da conferência: nunca se cruzam
        conn.execute('''update stripe_transfers set status='created', stripe_transfer_id=%s, updated_at=%s
                         where id=%s''', (created['id'], timeutil.now(), item['id']))
        audit_event(conn, 'payment.stripe_transfer_created', 'stripe_transfers', item['id'], reason=reason,
                    details={'payment_id': str(payment_id), 'transfer_id': created['id'], 'amount_cents': item['amount']})
        settle_items(conn, payment_id=payment_id)
    return {'roles': item['roles'], 'status': 'created'}


def admin_listing(conn) -> list[dict]:
    rows = all_(conn, '''select s.payment_id, p.reservation_id, r.code reservation_code, p.approved_at, (select max(op.created_at) from owner_payouts op join owner_settlements os on os.id=op.settlement_id where os.reservation_id=p.reservation_id and op.status not in ('paid','cancelled')) owner_payout_created_at, s.total_cents, s.refunded_cents,
            s.owner_cents, s.streamer_cents, s.platform_cents, s.excess_cents, s.hold_reason, r.owner_payout_days, r.streamer_payout_days,
            o.username owner_username, m.username streamer_username,
            coalesce((select json_agg(json_build_object('status', t.status,
                        'amount_cents', t.owner_cents + t.streamer_cents - t.offset_cents, 'offset_cents', t.offset_cents,
                        'reason', t.hold_reason) order by t.created_at) from stripe_transfers t
                       where t.payment_id=s.payment_id), '[]'::json) transfers,
            coalesce((select json_agg(json_build_object('transfer_id', d.transfer_id, 'amount_cents', d.amount_cents))
                        from stripe_divergences d where d.payment_id=s.payment_id and d.resolved_at is null),
                     '[]'::json) divergences,
            coalesce((select json_agg(json_build_object('status', v.status, 'amount_cents', v.owner_cents + v.streamer_cents,
                        'open_cents', case when v.status='debt' then v.owner_cents + v.streamer_cents - coalesce((
                            select sum(o.cents) from stripe_debt_offsets o join stripe_transfers t on t.id=o.transfer_id
                             where o.recovery_id=v.id and t.status in ('sending', 'created', 'offset')), 0) else 0 end)
                        order by v.created_at) from stripe_recoveries v where v.payment_id=s.payment_id),
                     '[]'::json) recoveries
        from stripe_splits s join payments p on p.id=s.payment_id join reservations r on r.id=p.reservation_id
        left join users o on o.id=s.owner_user_id left join users m on m.id=s.streamer_user_id
        order by (s.excess_cents>0) desc,
            exists (select 1 from stripe_transfers t where t.payment_id=s.payment_id and t.status in ('created', 'offset')),
            p.approved_at desc nulls last limit 100''')
    now = timeutil.now()
    days = payout_deadline.delay(conn).days
    for row in rows:
        reservation_id = row.pop('reservation_id')
        row['owners'] = [{'username': o['username'], 'cents': int(o['cents'])}
                         for o in owner_parts(conn, reservation_id)] if row['hold_reason'] else []
        row['hold'] = HOLDS.get(row.pop('hold_reason'))
        row['eligible'] = any(row[f'{role}_cents'] > 0 for role in _mature_roles(row, now, days))
        for item in row['transfers']:
            item['reason'] = HOLDS.get(item['reason'])
    return rows
