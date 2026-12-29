"""Conciliação do Stripe de teste, só leitura. Card 597, pacote 6 (superadmin).

`pending` usa só o banco; `check` consulta o Stripe quando alguém pede. Nada aqui move dinheiro nem corrige registro."""
import threading
from datetime import timedelta

from ..core import timeutil
from ..core.db import all_, one, tx
from ..core.errors import AppError
from . import stripe_splits
from .stripe_provider import StripeProvider

DAYS = 30            # janela da comparação
PAGES = 10           # de 100 transferências cada
CONFIRMS = 20        # registradas que não vieram na lista e são conferidas uma a uma
ACCOUNTS = 25        # contas conectadas olhadas por conferência
CACHE = timedelta(seconds=60)   # cliques repetidos e abas paralelas reaproveitam a última conferência
_lock = threading.Lock()
_last: dict = {}


def pending(conn) -> dict:
    """O que o sistema ainda deve resolver."""
    held = all_(conn, '''with owed as (   -- o que ainda falta sair de cada venda aprovada
            select s.payment_id, s.hold_reason, greatest(0, least(s.owner_cents + s.streamer_cents,
                    s.total_cents - s.refunded_cents) - coalesce((select sum(t.owner_cents + t.streamer_cents)
                        from stripe_transfers t where t.payment_id=s.payment_id and t.status in ('created', 'offset')), 0)) cents
              from stripe_splits s join payments p on p.id=s.payment_id and p.status='approved')
        select reason, count(*)::int sales, coalesce(sum(cents), 0)::bigint cents from (
            select hold_reason reason, cents from owed where hold_reason is not null and hold_reason <> 'ja_pago'
            union all
            select t.hold_reason, least(sum(t.owner_cents + t.streamer_cents), o.cents) from stripe_transfers t
              join owed o on o.payment_id=t.payment_id
             where t.status='held' and o.hold_reason is null group by t.payment_id, t.hold_reason, o.cents) h
         where cents > 0 group by reason order by cents desc''')
    return {
        'held': [{'reason': stripe_splits.HOLDS.get(r['reason'], 'Aguardando liberação.'), 'sales': r['sales'],
                  'cents': int(r['cents'])} for r in held],
        'stuck': all_(conn, '''select r.code reservation_code, u.username, t.status,
                (t.owner_cents + t.streamer_cents - t.offset_cents) cents, t.updated_at
              from stripe_transfers t join payments p on p.id=t.payment_id join reservations r on r.id=p.reservation_id
              left join users u on u.id=t.recipient_user_id
             where t.status in ('failed', 'sending') order by t.updated_at limit 100'''),
        'batch_failures': all_(conn, '''select r.code reservation_code, b.slot, i.reason from stripe_batch_items i
              join stripe_batches b on b.id=i.batch_id join payments p on p.id=i.payment_id
              join reservations r on r.id=p.reservation_id
             where i.status='failed' and not exists (select 1 from stripe_transfers t
                    where t.payment_id=i.payment_id and t.status in ('created', 'offset'))
             order by b.slot desc limit 100'''),
        'debts': all_(conn, '''select u.username, sum(d.open)::bigint cents from (
                select v.recipient_user_id, v.owner_cents + v.streamer_cents - coalesce((select sum(o.cents)
                        from stripe_debt_offsets o join stripe_transfers t on t.id=o.transfer_id
                       where o.recovery_id=v.id and t.status in ('sending', 'created', 'offset')), 0) open
                  from stripe_recoveries v where v.status='debt') d
              left join users u on u.id=d.recipient_user_id
             where d.open > 0 group by u.username order by u.username'''),
        'reversals': all_(conn, '''select r.code reservation_code, v.owner_cents + v.streamer_cents cents, v.created_at
              from stripe_recoveries v join payments p on p.id=v.payment_id join reservations r on r.id=p.reservation_id
             where v.status='sending' order by v.created_at limit 100'''),
        'divergences': all_(conn, '''select r.code reservation_code, d.transfer_id, d.amount_cents cents
              from stripe_divergences d join payments p on p.id=d.payment_id join reservations r on r.id=p.reservation_id
             where d.resolved_at is null order by d.created_at limit 100'''),
        'excess': all_(conn, '''select r.code reservation_code, s.excess_cents cents from stripe_splits s
              join payments p on p.id=s.payment_id join reservations r on r.id=p.reservation_id
             where s.excess_cents > 0 order by s.excess_cents desc limit 100'''),
        'accounts': all_(conn, '''select u.username, a.status from stripe_accounts a join users u on u.id=a.user_id
             where a.status <> 'active' order by u.username limit 100'''),
    }


def _brl(entries) -> int:
    return sum(int(e.get('amount') or 0) for e in entries or [] if e.get('currency') == 'brl')


def _payout(item: dict) -> dict:
    return {'amount_cents': int(item.get('amount') or 0), 'status': item.get('status'),
            'arrival_date': item.get('arrival_date'), 'failure': item.get('failure_code')}


def _listed_transfers(client) -> tuple[dict, bool]:
    since = int((timeutil.now() - timedelta(days=DAYS)).timestamp())
    found, after = {}, None
    for _ in range(PAGES):
        params = {'limit': 100, 'created[gte]': since}
        if after:
            params['starting_after'] = after
        page = client.request('GET', '/transfers', params=params)
        data = page.get('data') or []
        found.update({t['id']: t for t in data})
        if not page.get('has_more') or not data:
            return found, False
        after = data[-1]['id']
    return found, True


def _compare(client) -> tuple[list, bool, int]:
    """Diferenças entre as transferências do Stripe e as registradas. Devolve (diferenças, parcial, aguardando)."""
    listed, partial = _listed_transfers(client)
    select = '''select t.stripe_transfer_id id, t.owner_cents + t.streamer_cents - t.offset_cents cents, r.code,
            t.account_id, exists (select 1 from stripe_recoveries v where v.transfer_id=t.id and v.status='sending') reversing,
            coalesce((select sum(v.owner_cents + v.streamer_cents) from stripe_recoveries v
                       where v.transfer_id=t.id and v.status='reversed'), 0)::int reversed_cents
          from stripe_transfers t join payments p on p.id=t.payment_id join reservations r on r.id=p.reservation_id
         where t.status='created' '''
    with tx() as conn:
        rows = {r['id']: r for r in all_(conn, select + ' and t.stripe_transfer_id = any(%s)', (list(listed),))}
        missing = all_(conn, select + ' and t.updated_at >= %s and not (t.stripe_transfer_id = any(%s))'
                       ' order by t.updated_at desc limit %s',
                       (timeutil.now() - timedelta(days=DAYS - 1), list(listed), CONFIRMS + 1))
        divergent = {r['transfer_id'] for r in all_(conn, 'select transfer_id from stripe_divergences')}
        sending = {f"payment:{r['payment_id']}" for r in all_(conn,
                   "select distinct payment_id from stripe_transfers where status='sending'")}
        # A conta de teste é usada por outros ambientes: transferência de venda que não existe aqui não é nossa.
        named = [(t.get('metadata') or {}).get('payment_id') for t in listed.values()]
        ours = {str(r['id']) for r in all_(conn, 'select id from payments where id::text = any(%s)',
                                           ([n for n in named if n],))}
    differences, waiting, foreign = [], 0, 0

    def differ(kind, transfer_id, code, system, stripe):
        differences.append({'kind': kind, 'transfer_id': transfer_id, 'reservation_code': code,
                            'system_cents': system, 'stripe_cents': stripe})

    partial = partial or len(missing) > CONFIRMS
    for row in missing[:CONFIRMS]:   # criada antes da janela ou lista cortada: confere direto
        found = client.request('GET', f"/transfers/{row['id']}", missing_ok=True)
        if found:
            listed[row['id']], rows[row['id']] = found, row
        else:
            differ('nao_encontrada', row['id'], row['code'], row['cents'], None)
    for transfer_id, found in listed.items():
        amount, reversed_cents = int(found.get('amount') or 0), int(found.get('amount_reversed') or 0)
        row = rows.get(transfer_id)
        if not row:
            if transfer_id in divergent:
                continue   # já aparece nas pendências
            payment_id = (found.get('metadata') or {}).get('payment_id')
            if payment_id and payment_id not in ours:
                foreign += 1
            elif found.get('transfer_group') in sending:
                waiting += 1
            elif amount > reversed_cents:
                differ('sem_registro', transfer_id, None, None, amount - reversed_cents)
            continue
        if amount != row['cents']:
            differ('valor', transfer_id, row['code'], row['cents'], amount)
        if found.get('destination') and row['account_id'] and found['destination'] != row['account_id']:
            differ('destino', transfer_id, row['code'], row['cents'], amount)
        if reversed_cents != row['reversed_cents'] and row['reversing']:
            waiting += 1   # reversão pedida e ainda sem resposta: já aparece nas pendências
        elif reversed_cents != row['reversed_cents']:
            differ('revertido', transfer_id, row['code'], row['reversed_cents'], reversed_cents)
    return differences, partial, waiting, foreign


def check() -> dict:
    """Uma conferência por vez; a última vale por um minuto."""
    with _lock:
        if not _last or timeutil.now() - _last['checked_at'] >= CACHE:
            result = _check()
            _last.clear()
            _last.update(result)
        return dict(_last)


def _check() -> dict:
    """Consulta o Stripe agora. Qualquer falha sobe como erro: nunca vira zero nem "tudo certo"."""
    client = StripeProvider()
    balance = client.request('GET', '/balance')
    platform = client.request('GET', '/payouts', params={'limit': 20})
    payouts = platform.get('data') or []
    with tx() as conn:
        accounts = all_(conn, '''select a.account_id, u.username from stripe_accounts a join users u on u.id=a.user_id
                where a.account_id is not null order by a.last_synced_at nulls first, u.username limit %s''',
                        (ACCOUNTS + 1,))
    failed, unread, partial = [], [], len(accounts) > ACCOUNTS or bool(platform.get('has_more'))
    for account in accounts[:ACCOUNTS]:
        try:
            page = client.request('GET', '/payouts', params={'limit': 20, 'status': 'failed'},
                                  account=account['account_id'])
        except AppError:   # uma conta recusada não derruba o resto: aparece como não conferida
            unread.append(account['username'])
            partial = True
            continue
        partial = partial or bool(page.get('has_more'))
        failed += [{'username': account['username'], **_payout(p)} for p in page.get('data') or []]
    differences, cut, waiting, foreign = _compare(client)
    return {'checked_at': timeutil.now(), 'days': DAYS, 'available_cents': _brl(balance.get('available')),
            'pending_cents': _brl(balance.get('pending')), 'payouts': [_payout(p) for p in payouts],
            'account_failures': failed, 'unread_accounts': unread, 'differences': differences, 'waiting': waiting,
            'foreign': foreign, 'partial': partial or cut}


def batch_report(conn, batch_id) -> dict | None:
    row = one(conn, 'select report from stripe_batches where id=%s', (batch_id,))
    report = row['report'] if row else None
    if not report:
        return None
    ids = [person['user_id'] for person in report['people']]
    names = {str(u['id']): u['username'] for u in all_(conn, 'select id, username from users where id = any(%s::uuid[])', (ids,))}
    report['people'] = sorted(({**{k: v for k, v in person.items() if k != 'user_id'},
                                'username': names.get(person['user_id'], '—')} for person in report['people']),
                              key=lambda person: person['username'])
    return report
