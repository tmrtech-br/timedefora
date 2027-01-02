"""Card 656: valor parado por falta de dados de recebimento (streamer e proprietário).

Nada expira e nenhum dinheiro se move aqui. A mesma consulta serve a tela "Valor retido" e os avisos de 30, 180 e
335 dias. O início do prazo de cada valor é gravado na primeira vez em que ele é encontrado parado.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from ..core import security, timeutil
from ..core.db import all_, one, tx
from . import notifications, owner_payouts, stripe_accounts, stripe_payouts, stripe_splits, streamers
from .owner_payouts import PAYABLE_SETTLEMENT
from .settings_store import get_settings

log = logging.getLogger(__name__)
EVENT = 'retained_value'
GUARANTEE_DAYS = 365
MARKS = (30, 180, 335)
_BUNDLE_DAYS = 30          # um aviso já cobre os valores que chegariam ao mesmo marco nos 30 dias seguintes
_LINKS = {'streamer': '/streamer#retido', 'owner': '/proprietario#retido'}

# Retenções da venda que o cadastro da pessoa não resolve: a plataforma precisa agir.
_PLATFORM_HOLDS = {'parte_em_analise', 'sem_apuracao', 'apuracao_retida', 'donos_diferentes', 'estorno_pendente',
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


def _platform_hold(conn, reservation_id) -> bool:
    """A venda no Stripe está parada por algo que o cadastro da pessoa não resolve."""
    payment = one(conn, """select * from payments where reservation_id=%s and provider='stripe'
        and not is_duplicate and status='approved' """, (reservation_id,))
    return bool(payment) and bool(_PLATFORM_HOLDS & set(stripe_splits._compute(conn, payment)['holds']))


def _classify(conn, row: dict, token, stripe: bool, pix_ok) -> dict:
    """`platform`: a plataforma precisa agir (aparece em análise, sem aviso). `falta`: o dado que a pessoa deve."""
    platform = row.pop('blocked') or _unreadable(token) or (stripe and _platform_hold(conn, row['reservation_id']))
    lacking = None
    if not platform:
        if not pix_ok(token):
            lacking = 'pix'
        elif stripe and stripe_accounts.enabled_for(conn, row['user_id']) \
                and not stripe_accounts.account_ready(conn, row['user_id']):
            lacking = 'stripe'
    return {**row, 'platform': bool(platform), 'falta': lacking, 'missing': lacking is not None}


_STRIPE = """exists (select 1 from payments p where p.reservation_id=st.reservation_id and p.provider='stripe'
    and not p.is_duplicate and p.status='approved')"""


def _streamer_items(conn, user_id=None) -> list[dict]:
    """Comissões já pagáveis e ainda não enviadas."""
    rows = all_(conn, f'''
        select st.id item_id, sm.user_id, st.amount_cents cents, st.reservation_id, sm.destination_enc,
               ({streamers._REFUND_IN_FLIGHT} or {_DIVERGENT}) blocked, {_STRIPE} stripe
        from streamer_commissions st
        join streamers sm on sm.id=st.streamer_id
        left join game_sessions s on s.id=st.session_id
        where st.status='eligible' and st.amount_cents>0 and sm.user_id is not null
          and (%(user)s::uuid is null or sm.user_id=%(user)s)
          and {streamers._MATURE} and {streamers._payable()}
          and not {_SENT.format(column='streamer_cents')}''',
        {**streamers._deadlines(conn), 'user': user_id})
    return [_classify(conn, row, row.pop('destination_enc'), row.pop('stripe'), streamers._pix_of_valid)
            for row in rows]


def _owner_items(conn, user_id=None) -> list[dict]:
    """Apurações já pagáveis e ainda não pagas."""
    now = timeutil.now()
    rows = all_(conn, f'''
        select st.id item_id, st.owner_user_id user_id, st.owner_cents cents, st.reservation_id,
               (select d.destination_enc from owner_payout_destinations d
                 where d.user_id=st.owner_user_id and d.kind='pix') destination_enc,
               ({streamers._REFUND_IN_FLIGHT} or {_DIVERGENT}) blocked, {_STRIPE} stripe
        from owner_settlements st left join game_sessions s on s.id=st.session_id
        where st.status='eligible' and st.owner_cents>0 and (%s::uuid is null or st.owner_user_id=%s)
          and (case when st.origin='late_cancel' then st.reference_at else s.ended_at end) <= %s and {owner_payouts.with_test_payable(PAYABLE_SETTLEMENT)}
          and {owner_payouts.MATURE_PAYMENT}
          and not exists (select 1 from owner_payouts p where p.settlement_id=st.id
                          and p.status in ('processing','paid'))
          and not {_SENT.format(column='owner_cents')}''',
        (user_id, user_id, now - owner_payouts.PAYOUT_DELAY, now))
    return [_classify(conn, row, row.pop('destination_enc'), row.pop('stripe'), bool) for row in rows]


_ITEMS = {'streamer': _streamer_items, 'owner': _owner_items}


# ------------------------------------------------------------------ avisos
def _track(conn, role: str, items: list[dict], now: datetime) -> None:
    for item in items:
        if item['missing']:
            conn.execute('''insert into retained_values(role, item_id, user_id, since) values (%s,%s,%s,%s)
                on conflict (role, item_id) do update set user_id=excluded.user_id, since=excluded.since,
                    cleared_at=null, notice_30_at=null, notice_180_at=null, notice_335_at=null
                where retained_values.cleared_at is not null''', (role, item['item_id'], item['user_id'], now))
        elif not item.get('platform'):   # travado pela plataforma não encerra nem abre ciclo
            conn.execute('''update retained_values set cleared_at=%s
                where role=%s and item_id=%s and cleared_at is null''', (now, role, item['item_id']))


def _date(value: datetime) -> str:
    return value.astimezone(timeutil.TZ).strftime('%d/%m/%Y')


def _deadline(since: datetime) -> datetime:
    return since + timedelta(days=GUARANTEE_DAYS)


def _left(since: datetime, now: datetime) -> str:
    days = (_deadline(since) - now).days
    return 'falta menos de 1 dia' if days < 1 else 'falta 1 dia' if days == 1 else f'faltam {days} dias'


def _message(role: str, mark: int, values: list[tuple[datetime, int]], cited: datetime, lacking: set,
             now: datetime) -> dict:
    """`values`: (início, centavos) de cada valor parado; `cited`: início do que motivou o aviso. Cada prazo sai
    da data do próprio valor, e prazo vencido nunca é apresentado como futuro."""
    total = timeutil.money(sum(c for _, c in values))
    group = [(since, c) for since, c in values if _date(since) == _date(cited)]
    amount = timeutil.money(sum(c for _, c in group))
    until = _deadline(cited)
    expired = until <= now
    if expired:
        lead = (f'O prazo garantido de 12 meses de {amount} terminou em {_date(until)}. O valor continua '
                'registrado e valem os prazos da lei.')
    else:
        lead = (f'Há {(now - cited).days} dias {amount} está guardado porque falta completar seu cadastro de '
                f'recebimento. O prazo garantido desse valor vai até pelo menos {_date(until)} '
                f'({_left(cited, now)}).')
    others = [(since, c) for since, c in values if _date(since) != _date(cited)]
    late = sum(c for since, c in others if _deadline(since) <= now)
    open_ = [(since, c) for since, c in others if _deadline(since) > now]
    notes = []
    if late:
        notes.append(f'Outros {timeutil.money(late)} já passaram dos 12 meses garantidos: continuam registrados e '
                     'valem os prazos da lei.')
    if open_:
        first = min(since for since, _ in open_)
        notes.append(f'Outros {timeutil.money(sum(c for _, c in open_))} seguem no prazo garantido; o mais próximo '
                     f'vai até {_date(_deadline(first))} ({_left(first, now)}).')
    days = (until - now).days
    if mark == 335 and not expired and days >= 1:
        subject = f'{_left(cited, now).capitalize()} do prazo garantido para {amount}'
    elif mark == 30:
        subject = f'Há {total} esperando por você no Time de Fora'
    else:
        subject = f'Lembrete: {total} ainda esperam por você'
    steps = ([' cadastre sua chave Pix'] if 'pix' in lacking else []) + \
        ([' conclua o cadastro no Stripe'] if 'stripe' in lacking else [])
    count = len(values)
    return {'assunto': subject, 'frase': lead, 'valor': total, 'prazo': ' '.join(notes),
            'como': ' e'.join(steps).strip(),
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
        trigger = next(r for r in rows if not r[f'notice_{due}_at'] and now - r['since'] >= timedelta(days=due))
        for mark in (m for m in MARKS if m <= due):
            conn.execute(f'''update retained_values set notice_{mark}_at=%s
                where role=%s and item_id = any(%s) and notice_{mark}_at is null and since <= %s''',
                (now, role, ids, now - timedelta(days=max(mark - _BUNDLE_DAYS, 0))))
        lacking = {i.get('falta') or 'pix' for i in mine}
        notifications.notify(conn, str(user_id), EVENT,
                             _message(role, due, [(r['since'], cents[r['item_id']]) for r in rows],
                                      trigger['since'], lacking, now),
                             dedupe=f"{EVENT}:{role}:{user_id}:{due}:{trigger['item_id']}:{trigger['since'].isoformat()}",
                             link=_LINKS[role])
        sent += 1
    return sent


_CANDIDATES = {
    'streamer': '''select distinct sm.user_id from streamer_commissions st join streamers sm on sm.id=st.streamer_id
        where st.status='eligible' and st.amount_cents>0 and sm.user_id is not null''',
    'owner': '''select distinct owner_user_id user_id from owner_settlements
        where status='eligible' and owner_cents>0''',
}


def run() -> int:
    """Registra o início do prazo e envia os avisos devidos. Repetir não duplica.

    Uma transação por pessoa: o erro de um cadastro não derruba o aviso dos outros."""
    sent = 0
    for role, load in _ITEMS.items():
        with tx() as conn:
            users = [r['user_id'] for r in all_(conn, _CANDIDATES[role])]
        for user_id in users:
            try:
                with tx() as conn:
                    now = timeutil.now()
                    items = load(conn, user_id)
                    _track(conn, role, items, now)
                    sent += _warn(conn, role, items, now)
            except Exception:
                log.exception('Aviso de valor retido falhou (%s, usuário %s).', role, user_id)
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
        if item['platform']:
            rows.append({**item, 'situacao': 'analise'})
        elif item['missing']:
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
    credit = [r for r in result if r['situacao'] == 'credito']
    lapsed = sum(r['valor_centavos'] for r in credit if r['garantido_ate'] <= now)

    def summary(first: dict) -> dict:
        same = [r for r in credit if _date(r['desde']) == _date(first['desde'])]
        return {'dias': (now - first['desde']).days, 'garantido_ate': first['garantido_ate'],
                'valor_centavos': sum(r['valor_centavos'] for r in same)}

    # `credit` vem do mais antigo para o mais novo: o primeiro ainda no prazo é o que vence antes.
    nearest = next((summary(r) for r in credit if r['garantido_ate'] > now), None)
    oldest = summary(credit[0]) if credit else None
    if credit:
        days = nearest['dias'] if nearest else 0
        state = ('d335' if days >= 335 else 'apos' if lapsed else 'd180' if days >= 180
                 else 'd30' if days >= 30 else 'valor')
    else:
        state = 'reclamado' if totals['liberado'] else 'analise' if totals['analise'] else 'vazio'
    current = get_settings(conn)
    next_payout = stripe_payouts.slot(now, int(current['stripe_payout_weekday']),
                                      int(current['stripe_payout_hour'])) + timedelta(days=7)
    return {'situacao': state, 'hoje': now, 'totais': totals, 'mais_antigo': oldest,
            'vencendo': nearest, 'vencido_centavos': lapsed,
            'falta_pix': any(i['falta'] == 'pix' for i in items),
            'proximo_repasse': next_payout, 'itens': result[:200]}
