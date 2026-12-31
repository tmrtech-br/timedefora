"""Card 656: valor parado por falta de dados de recebimento (streamer e proprietário).

Nada expira e nenhum dinheiro se move aqui. A mesma consulta serve a tela "Valor retido" e os avisos de 30, 180 e
335 dias. O início do prazo de cada valor é gravado na primeira vez em que ele é encontrado parado.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ..core import security, timeutil
from ..core.db import all_, one, tx
from . import notifications, owner_payouts, stripe_accounts, stripe_payouts, stripe_splits, streamers
from .owner_payouts import PAYABLE_SETTLEMENT
from .settings_store import get_settings

EVENT = 'retained_value'
GUARANTEE_DAYS = 365
MARKS = (30, 180, 335)
_BUNDLE_DAYS = 30          # um aviso já cobre os valores que chegariam ao mesmo marco nos 30 dias seguintes
_LINKS = {'streamer': '/streamer#retido', 'owner': '/proprietario#retido'}

# Retenções da venda que o cadastro da pessoa não resolve: a plataforma precisa agir.
_PLATFORM_HOLDS = {'sem_apuracao', 'apuracao_retida', 'donos_diferentes', 'estorno_pendente',
                   'venda_nao_cobre', 'transferencia_divergente'}

_SENT = '''exists (select 1 from stripe_transfers t join payments tp on tp.id=t.payment_id
    where tp.reservation_id=st.reservation_id and t.{column}>0 and t.status in ('sending','created','offset'))'''
_DIVERGENT = '''exists (select 1 from stripe_divergences d join payments dp on dp.id=d.payment_id
    where dp.reservation_id=st.reservation_id and d.resolved_at is null)'''


def _unreadable(token) -> bool:
    """Chave gravada que não decifra é problema nosso, não falta de dado da pessoa."""
    if not token:
        return False
    try:
        security.decrypt(token)
        return False
    except Exception:
        return True


def _streamer_items(conn, user_id=None) -> list[dict]:
    """Comissões já pagáveis e ainda não enviadas. `missing`: falta dado do streamer."""
    rows = all_(conn, f'''
        select st.id item_id, sm.user_id, st.amount_cents cents, st.reservation_id, sm.destination_enc
        from streamer_commissions st
        join streamers sm on sm.id=st.streamer_id
        join game_sessions s on s.id=st.session_id
        where st.status='eligible' and st.amount_cents>0 and sm.user_id is not null
          and (%(user)s::uuid is null or sm.user_id=%(user)s)
          and {streamers._MATURE} and {streamers._payable()} and not {streamers._REFUND_IN_FLIGHT}
          and not {_SENT.format(column='streamer_cents')} and not {_DIVERGENT}''',
        {**streamers._deadlines(conn), 'user': user_id})
    items = []
    for row in rows:
        token = row.pop('destination_enc')
        if _unreadable(token):
            continue
        payment = one(conn, '''select * from payments where reservation_id=%s and provider='stripe'
            and not is_duplicate and status='approved' ''', (row['reservation_id'],))
        if payment and _PLATFORM_HOLDS & set(stripe_splits._compute(conn, payment)['holds']):
            continue
        missing = not streamers._pix_of_valid(token)
        if not missing and payment and stripe_accounts.enabled_for(conn, row['user_id']):
            missing = not stripe_accounts.account_ready(conn, row['user_id'])
        items.append({**row, 'missing': missing})
    return items


def _owner_items(conn, user_id=None) -> list[dict]:
    """Apurações já pagáveis e ainda não pagas. `missing`: falta a chave Pix (ou a conta Stripe, no teste)."""
    now = timeutil.now()
    rows = all_(conn, f'''
        select st.id item_id, st.owner_user_id user_id, st.owner_cents cents, st.reservation_id,
               (select d.destination_enc from owner_payout_destinations d
                 where d.user_id=st.owner_user_id and d.kind='pix') destination_enc,
               exists (select 1 from payments p where p.reservation_id=st.reservation_id and p.provider='stripe'
                       and not p.is_duplicate and p.status='approved') stripe
        from owner_settlements st join game_sessions s on s.id=st.session_id
        where st.status='eligible' and st.owner_cents>0 and (%s::uuid is null or st.owner_user_id=%s)
          and s.ended_at <= %s and {owner_payouts.with_test_payable(PAYABLE_SETTLEMENT)}
          and {owner_payouts.MATURE_PAYMENT}
          and not exists (select 1 from owner_payouts p where p.settlement_id=st.id
                          and p.status in ('processing','paid'))
          and not {_SENT.format(column='owner_cents')} and not {_DIVERGENT}''',
        (user_id, user_id, now - owner_payouts.PAYOUT_DELAY, now))
    items = []
    for row in rows:
        token, stripe = row.pop('destination_enc'), row.pop('stripe')
        if _unreadable(token):
            continue
        missing = not token
        if not missing and stripe and stripe_accounts.enabled_for(conn, row['user_id']):
            missing = not stripe_accounts.account_ready(conn, row['user_id'])
        items.append({**row, 'missing': missing})
    return items


_ITEMS = {'streamer': _streamer_items, 'owner': _owner_items}


# ------------------------------------------------------------------ avisos
def _track(conn, role: str, items: list[dict], now: datetime) -> None:
    for item in items:
        if item['missing']:
            conn.execute('''insert into retained_values(role, item_id, user_id, since) values (%s,%s,%s,%s)
                on conflict (role, item_id) do update set user_id=excluded.user_id, since=excluded.since,
                    cleared_at=null, notice_30_at=null, notice_180_at=null, notice_335_at=null
                where retained_values.cleared_at is not null''', (role, item['item_id'], item['user_id'], now))
        else:
            conn.execute('''update retained_values set cleared_at=%s
                where role=%s and item_id=%s and cleared_at is null''', (now, role, item['item_id']))


def _date(value: datetime) -> str:
    return value.astimezone(timeutil.TZ).strftime('%d/%m/%Y')


def _message(role: str, mark: int, total: int, count: int, oldest: dict, now: datetime) -> dict:
    money = timeutil.money(total)
    until = oldest['since'] + timedelta(days=GUARANTEE_DAYS)
    seu = 'sua comissão está guardada' if role == 'streamer' else 'seu repasse está guardado'
    if mark == 30:
        subject = f'Há {money} esperando por você no Time de Fora'
        lead = f'Faz 30 dias que {seu} porque falta completar seu cadastro de recebimento.'
        term = f'Garantimos o prazo até pelo menos {_date(until)}.'
    elif mark == 180:
        subject = f'Lembrete: {money} ainda esperam por você'
        lead = f'Faz 6 meses que {seu} porque falta completar seu cadastro de recebimento.'
        term = f'Restam cerca de 6 meses do prazo garantido (até pelo menos {_date(until)}).'
    else:
        days = max((until - now).days, 0)
        subject = (f'Faltam {days} dias: receba seus {money}' if days else f'Receba seus {money}')
        lead = (f'O prazo garantido do valor mais antigo ({timeutil.money(oldest["cents"])}) '
                f'vai até {_date(until)}.')
        term = 'Depois disso valem os prazos da lei. Complete o cadastro agora para não precisar se preocupar.'
    return {'assunto': subject, 'frase': lead, 'valor': money, 'prazo': term,
            'quantidade': f'{count} {"sessão" if count == 1 else "sessões"}'}


def _warn(conn, role: str, items: list[dict], now: datetime) -> int:
    """Um aviso por pessoa; cada valor é coberto pelos três marcos, sem repetição."""
    by_user: dict = {}
    for item in items:
        if item['missing']:
            by_user.setdefault(item['user_id'], []).append(item)
    sent = 0
    for user_id, mine in by_user.items():
        ids = [i['item_id'] for i in mine]
        cents = {i['item_id']: i['cents'] for i in mine}
        rows = all_(conn, '''select * from retained_values where role=%s and item_id = any(%s)
            order by since, item_id for update''', (role, ids))
        due = next((m for m in reversed(MARKS)
                    if any(not r[f'notice_{m}_at'] and now - r['since'] >= timedelta(days=m) for r in rows)), None)
        if not due:
            continue
        for mark in (m for m in MARKS if m <= due):
            conn.execute(f'''update retained_values set notice_{mark}_at=%s
                where role=%s and item_id = any(%s) and notice_{mark}_at is null and since <= %s''',
                (now, role, ids, now - timedelta(days=max(mark - _BUNDLE_DAYS, 0))))
        oldest = {'since': rows[0]['since'], 'cents': cents[rows[0]['item_id']]}
        trigger = next(r for r in rows if not r[f'notice_{due}_at'] and now - r['since'] >= timedelta(days=due))
        if due == 335:            # o prazo citado é o do valor que motivou o aviso
            oldest = {'since': trigger['since'], 'cents': cents[trigger['item_id']]}
        notifications.notify(conn, str(user_id), EVENT,
                             _message(role, due, sum(cents.values()), len(mine), oldest, now),
                             dedupe=f"{EVENT}:{role}:{user_id}:{due}:{trigger['item_id']}:{trigger['since'].isoformat()}",
                             link=_LINKS[role])
        sent += 1
    return sent


def run() -> int:
    """Registra o início do prazo e envia os avisos devidos. Repetir não duplica."""
    sent = 0
    for role, load in _ITEMS.items():
        with tx() as conn:
            now = timeutil.now()
            items = load(conn)
            _track(conn, role, items, now)
            sent += _warn(conn, role, items, now)
    return sent


_checked_at: datetime | None = None


def run_due() -> int:
    """Worker: no máximo uma vez por hora."""
    global _checked_at
    now = timeutil.now()
    if _checked_at and timedelta(0) <= now - _checked_at < timedelta(hours=1):
        return 0
    result = run()
    _checked_at = now
    return result


# ------------------------------------------------------------------ tela "Valor retido"
_DETAILS = '''select st.id item_id, r.code codigo, r.starts_at sessao, g.title jogo, {reference} referencia
    from {table} st join reservations r on r.id=st.reservation_id join games g on g.id=r.game_id {join}
    where st.id = any(%s)'''
_DETAIL_SQL = {
    'streamer': _DETAILS.format(table='streamer_commissions', reference='c.code',
                                join='''left join coupon_redemptions cr on cr.reservation_id=r.id
                                        left join coupons c on c.id=cr.coupon_id'''),
    'owner': _DETAILS.format(table='owner_settlements', reference='c.name',
                             join='left join consoles c on c.id=r.console_id'),
}


def _held(conn, role: str, user_id) -> list[dict]:
    """Valores em análise pela equipe. Teste de quem não está liberado fica fora."""
    if role == 'owner':
        return all_(conn, f'''select st.id item_id, st.owner_cents cents from owner_settlements st
            where st.owner_user_id=%s and st.status='held' and st.owner_cents>0
              and not {owner_payouts.hidden_test('st.owner_user_id')}''', (user_id,))
    return all_(conn, f'''select st.id item_id, st.amount_cents cents from streamer_commissions st
        join streamers sm on sm.id=st.streamer_id
        where sm.user_id=%s and st.status='held' and st.amount_cents>0
          and not {owner_payouts.hidden_test('st.streamer_id')}''', (user_id,))


def view(conn, role: str, user_id) -> dict:
    now = timeutil.now()
    items = _ITEMS[role](conn, user_id)
    tracked = {r['item_id']: r for r in all_(conn, 'select * from retained_values where role=%s and user_id=%s',
                                             (role, user_id))}
    rows = []
    for item in items:
        record = tracked.get(item['item_id'])
        if item['missing']:
            # O job roda de hora em hora: valor ainda sem registro (ou de ciclo encerrado) conta de agora.
            since = record['since'] if record and not record['cleared_at'] else now
            rows.append({**item, 'situacao': 'credito', 'desde': since,
                         'garantido_ate': since + timedelta(days=GUARANTEE_DAYS)})
        elif record:              # esteve parado, o cadastro foi completado e ainda não foi enviado
            rows.append({**item, 'situacao': 'liberado'})
    rows += [{**item, 'situacao': 'analise'} for item in _held(conn, role, user_id)]
    details = {}
    if rows:
        details = {d.pop('item_id'): d for d in all_(conn, _DETAIL_SQL[role], ([r['item_id'] for r in rows],))}
    totals = {key: sum(r['cents'] for r in rows if r['situacao'] == key) for key in ('credito', 'analise', 'liberado')}
    result = [{**details.get(r['item_id'], {}), 'valor_centavos': r['cents'], 'situacao': r['situacao'],
               'garantido_ate': r.get('garantido_ate'), 'desde': r.get('desde')} for r in rows]
    result.sort(key=lambda r: (r['desde'] is None, r['desde'] or r.get('sessao') or now))
    oldest, state = None, 'vazio'
    if totals['credito']:
        first = result[0]
        days = (now - first['desde']).days
        state = next((name for limit, name in ((365, 'apos'), (335, 'd335'), (180, 'd180'), (30, 'd30'))
                      if days >= limit), 'valor')
        oldest = {'dias': days, 'garantido_ate': first['garantido_ate'], 'valor_centavos': first['valor_centavos']}
    elif totals['liberado']:
        state = 'reclamado'
    elif totals['analise']:
        state = 'analise'
    current = get_settings(conn)
    next_payout = stripe_payouts.slot(now, int(current['stripe_payout_weekday']),
                                      int(current['stripe_payout_hour'])) + timedelta(days=7)
    return {'situacao': state, 'hoje': now, 'totais': totals, 'mais_antigo': oldest,
            'proximo_repasse': next_payout, 'itens': result[:200]}
