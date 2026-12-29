"""Card 597 (pacote 5): reversão do excesso, dívida e compensação (Stripe de teste)."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import worker
from app.config import settings
from app.core.db import all_, one, tx
from app.core.errors import AppError
from app.services import stripe_provider, stripe_recovery, stripe_splits
from conftest import admin_api, at
from test_card597_split import LATER, WHSEC, FakeConnect, _account, _audit, _refund, _sale, _split, _sql, _transfer
from test_card597_stripe import booking, checkout, event, paid, pay_row, signed, use_stripe


class FakeReversals(FakeConnect):
    """Acrescenta leitura de transferência e reversões."""

    def __init__(self):
        super().__init__()
        self.reversals, self.reverse_fail = {}, None

    def __call__(self, method, url, *, headers, data=None, params=None, timeout=None, json=None):
        path = url.removeprefix('https://api.stripe.com/v1')
        parts = path.strip('/').split('/')
        if len(parts) >= 2 and parts[0] == 'transfers':
            transfer = next(t for t in self.transfers if t['id'] == parts[1])
            done = self.reversals.setdefault(parts[1], [])
            if len(parts) == 2:
                return self._ok({**transfer, 'amount_reversed': sum(r['amount'] for r in done)})
            if method == 'GET':
                return self._ok({'data': list(done)})
            self.calls.append(SimpleNamespace(method=method, path=path, data=data, params={}, headers=headers))
            if self.reverse_fail in ('refused', 'forbidden'):
                status = 400 if self.reverse_fail == 'refused' else 403
                return SimpleNamespace(status_code=status, json=lambda: {})
            if self.reverse_fail == 'down':
                return SimpleNamespace(status_code=500, json=lambda: {})
            done.append({'id': f'trr_{len(done) + 1}', 'amount': data['amount'],
                         'metadata': {'recovery_id': data['metadata[recovery_id]']}})
            if self.reverse_fail == 'lost':
                return SimpleNamespace(status_code=500, json=lambda: {})
            return self._ok(done[-1])
        return super().__call__(method, url, headers=headers, data=data, params=params, timeout=timeout)

    def reversed_posts(self):
        return [c.data['amount'] for c in self.calls if c.method == 'POST' and c.path.endswith('/reversals')]


@pytest.fixture
def connect(monkeypatch):
    fake = FakeReversals()
    monkeypatch.setattr(stripe_provider.httpx, 'request', fake)
    monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_test_card597')
    monkeypatch.setattr(settings, 'stripe_webhook_secret', WHSEC)
    return fake


def _paid(world, freeze, connect, monkeypatch):
    """Venda transferida: proprietário 300, streamer 100 (paga 900)."""
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    admin_api('chefe_reversao')
    assert _transfer(sale).status_code == 200
    return sale


def _recoveries():
    with tx() as conn:
        return all_(conn, 'select owner_cents, streamer_cents, status from stripe_recoveries order by owner_cents desc')


def test_estorno_total_reverte_uma_vez(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    stripe_splits.record_due()
    assert stripe_recovery.run_due() == 1 and stripe_recovery.run_due() == 0
    assert sorted(connect.reversed_posts()) == [100, 300]
    assert {r['status'] for r in _recoveries()} == {'reversed'} and _split(sale)['excess_cents'] == 0
    assert len(_audit('payment.stripe_reversal_created')) == 2


def test_resposta_perdida_nao_reverte_duas_vezes(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'lost'
    stripe_recovery.recover(sale.pid)
    assert {r['status'] for r in _recoveries()} == {'sending'}
    connect.reverse_fail = None
    stripe_recovery.recover(sale.pid)                     # cedo demais: espera
    freeze(LATER + timedelta(minutes=6))
    stripe_recovery.recover(sale.pid)
    assert len(connect.reversed_posts()) == 2 and {r['status'] for r in _recoveries()} == {'reversed'}


def test_revertido_por_fora_nao_e_pedido_de_novo(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    for t in connect.transfers:
        connect.reversals[t['id']] = [{'id': 'trr_fora', 'amount': t['amount'], 'metadata': {}}]
    _refund(sale, connect, 900)
    stripe_recovery.recover(sale.pid)
    assert connect.reversed_posts() == [] and {r['status'] for r in _recoveries()} == {'reversed'}


def test_recusa_vira_divida_e_abate_na_proxima(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'refused'
    stripe_recovery.recover(sale.pid)
    stripe_recovery.recover(sale.pid)
    assert {r['status'] for r in _recoveries()} == {'debt'} and len(connect.reversed_posts()) == 2
    assert _split(sale)['excess_cents'] == 0 and len(_audit('payment.stripe_debt_created')) == 2
    with tx() as conn:
        row = next(r for r in stripe_splits.admin_listing(conn) if r['payment_id'] == sale.pid)
    assert sorted(r['open_cents'] for r in row['recoveries']) == [100, 300]


def _second_sale(world, freeze, connect, monkeypatch, sale):
    """Outra venda de R$ 10 no console do mesmo proprietário (parte dele: 300), já jogada e com mais de 7 dias."""
    buyer, player, rid = booking(world, freeze, 'cliente_dois')
    use_stripe(buyer, sale.owner, sale.person, monkeypatch=monkeypatch)
    assert checkout(player, rid).status_code == 200
    row = pay_row(rid)
    session = paid(connect, row, pi='pi_2')
    assert signed(player, event('checkout.session.completed', session, eid='evt_2')).status_code == 200
    freeze(at(2, 9))
    worker.tick()
    joined = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    assert 'session_id' in joined, joined
    freeze(at(2, 9, 5))
    assert player.post(f"/sessions/{joined['session_id']}/end").status_code == 200
    connect.intents[pay_row(rid)['provider_payment_id']]['latest_charge'] = {
        'id': 'py_2', 'paid': True, 'disputed': False, 'currency': 'brl', 'amount': row['amount_cents'],
        'amount_refunded': 0}
    _sql('update payments set approved_at=%s, created_at=%s where id=%s', at(2, 9), at(2, 9), row['id'])
    freeze(LATER + timedelta(hours=2))
    boss, _ = admin_api('chefe_segunda')
    return SimpleNamespace(pid=row['id'], rid=rid, boss=boss)


@pytest.mark.parametrize('divida, enviado, estado', [(300, [], 'offset'), (100, [200], 'created')])
def test_divida_abate_a_proxima_transferencia(world, freeze, connect, monkeypatch, divida, enviado, estado):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'refused'
    stripe_recovery.recover(sale.pid)
    second = _second_sale(world, freeze, connect, monkeypatch, sale)
    _sql('update stripe_recoveries set owner_cents=%s where owner_cents>0', divida)   # depois do worker da 2ª venda
    before = len(connect.posts())
    r = _transfer(second)
    assert r.status_code == 200, r.text
    assert [c.data['amount'] for c in connect.posts()[before:]] == enviado
    with tx() as conn:
        row = one(conn, 'select status, owner_cents, offset_cents from stripe_transfers where payment_id=%s', (second.pid,))
        listed = next(x for x in stripe_splits.admin_listing(conn) if x['payment_id'] == sale.pid)
    assert (row['status'], row['owner_cents'], row['offset_cents']) == (estado, 300, divida)
    assert sorted(x['open_cents'] for x in listed['recoveries']) == [0, 100]   # só resta a dívida do streamer
    assert _transfer(second).status_code == 200 and len(connect.posts()) == before + len(enviado)   # não abate de novo
    _refund_second(second, connect)
    stripe_recovery.recover(second.pid)                   # estornada depois: o que abateu volta a ser dívida
    with tx() as conn:
        assert one(conn, """select coalesce(sum(owner_cents),0)::int c from stripe_recoveries
                             where payment_id=%s""", (second.pid,))['c'] == 300


def _refund_second(second, connect):
    from app.services import owner_settlements
    _sql("""insert into refunds(payment_id, reservation_id, amount_cents, status, reason)
            values (%s,%s,1000,'completed','teste')""", second.pid, second.rid)
    with tx() as conn:
        owner_settlements.refresh(conn, second.rid)
        intent = one(conn, 'select provider_payment_id p from payments where id=%s', (second.pid,))['p']
    connect.intents[intent]['latest_charge']['amount_refunded'] = 1000


@pytest.mark.parametrize('caso', ['apuracao_retida', 'divergencia', 'sem_excesso'])
def test_nao_reverte_sozinho(world, freeze, connect, monkeypatch, caso):
    sale = _paid(world, freeze, connect, monkeypatch)
    if caso != 'sem_excesso':
        _refund(sale, connect, 900)
    if caso == 'apuracao_retida':
        _sql("update owner_settlements set status='held' where reservation_id=%s", sale.rid)
    if caso == 'divergencia':
        _sql("""insert into stripe_divergences(transfer_id, payment_id, roles, amount_cents)
                values ('tr_x', %s, 'owner', 1)""", sale.pid)
    stripe_recovery.recover(sale.pid)
    assert connect.reversed_posts() == [] and _recoveries() == []


def _panel(connect, transfer_id, amount):
    connect.reversals.setdefault(transfer_id, []).append({'id': f'trr_painel_{amount}', 'amount': amount,
                                                          'metadata': {}})


def _owner_transfer(connect):
    return next(t for t in connect.transfers if t['amount'] == 300)['id']


def _sum(status):
    return sum(r['owner_cents'] + r['streamer_cents'] for r in _recoveries() if r['status'] == status)


def test_recusa_apos_reversao_parcial_no_painel_so_deve_o_que_falta(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    _panel(connect, _owner_transfer(connect), 200)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'refused'
    stripe_recovery.recover(sale.pid)
    assert sorted(connect.reversed_posts()) == [100, 100]        # só o que faltava do proprietário, e o streamer
    assert _sum('reversed') == 200 and _sum('debt') == 200       # 100 do proprietário + 100 do streamer


def test_divida_revertida_depois_no_painel_e_baixada(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'refused'
    stripe_recovery.recover(sale.pid)
    assert _sum('debt') == 400
    _panel(connect, _owner_transfer(connect), 300)
    stripe_recovery.run_due()
    assert _sum('debt') == 100 and _sum('reversed') == 300 and _split(sale)['excess_cents'] == 0
    assert len(_audit('payment.stripe_debt_returned')) == 1
    stripe_recovery.run_due()
    assert _sum('debt') == 100                                   # não baixa duas vezes


@pytest.mark.parametrize('falha', ['down', 'forbidden'])
def test_falha_que_nao_e_saldo_nao_vira_divida(world, freeze, connect, monkeypatch, falha):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = falha
    stripe_recovery.recover(sale.pid)
    assert {r['status'] for r in _recoveries()} == {'sending'}
    assert len(_audit('payment.stripe_reversal_unknown')) == 2
    first = [c.headers['Idempotency-Key'] for c in connect.calls if c.path.endswith('/reversals')]
    connect.reverse_fail = None
    freeze(LATER + timedelta(minutes=70))
    stripe_recovery.recover(sale.pid)
    keys = [c.headers['Idempotency-Key'] for c in connect.calls if c.path.endswith('/reversals')]
    assert {r['status'] for r in _recoveries()} == {'reversed'} and not set(keys[2:]) & set(first)


def _hold(caso, sale):
    if caso == 'estorno_pendente':
        _sql("""insert into refunds(payment_id, reservation_id, amount_cents, status, reason)
                values (%s,%s,1,'processing','teste')""", sale.pid, sale.rid)
    if caso == 'ja_pago_com_estorno_pendente':
        _sql("update owner_settlements set status='paid' where reservation_id=%s", sale.rid)
        _hold('estorno_pendente', sale)
    if caso == 'apuracao_retida':
        _sql("update owner_settlements set status='held' where reservation_id=%s", sale.rid)
    if caso == 'sem_apuracao':
        _sql('delete from streamer_commissions where reservation_id=%s', sale.rid)
    if caso == 'divergencia':
        _sql("""insert into stripe_divergences(transfer_id, payment_id, roles, amount_cents)
                values ('tr_x', %s, 'owner', 1)""", sale.pid)


CASOS = ['estorno_pendente', 'ja_pago_com_estorno_pendente', 'sem_apuracao']


@pytest.mark.parametrize('caso', CASOS)
def test_estados_em_duvida_nao_revertem(world, freeze, connect, monkeypatch, caso):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    _hold(caso, sale)
    stripe_recovery.recover(sale.pid)
    assert connect.reversed_posts() == [] and _recoveries() == []


@pytest.mark.parametrize('caso', ['apuracao_retida', 'estorno_pendente', 'divergencia'])
def test_reversao_pendente_nao_e_reenviada_se_a_venda_entrou_em_duvida(world, freeze, connect, monkeypatch, caso):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'down'
    stripe_recovery.recover(sale.pid)
    _hold(caso, sale)
    connect.reverse_fail = None
    before = len(connect.reversed_posts())
    freeze(LATER + timedelta(minutes=6))
    stripe_recovery.recover(sale.pid)
    assert len(connect.reversed_posts()) == before and _recoveries() == []
    assert len(_audit('payment.stripe_reversal_cancelled')) == 2
    with tx() as conn:
        assert one(conn, """select count(*) n from notification_deliveries where event_code='stripe_money_alert'
                             and channel='email' and payload->>'aviso' like %s""", ('%bloqueada%',))['n'] >= 1
    assert _split(sale)['excess_cents'] > 0                      # volta a aparecer para revisão


def test_aviso_diz_quando_a_reversao_esta_bloqueada(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    _hold('divergencia', sale)
    stripe_splits.record_due()
    with tx() as conn:
        body = one(conn, """select payload->>'aviso' a from notification_deliveries
                             where event_code='stripe_money_alert' and channel='email' """)['a']
    assert 'bloqueada' in body and 'divergente' in body and 'automática.' not in body.split('bloqueada')[1]


def test_reversao_nossa_sem_resposta_nao_baixa_a_divida(world, freeze, connect, monkeypatch):
    """N1: parte da transferência tinha abatido dívida; o resto é revertido e a resposta se perde."""
    sale = _paid(world, freeze, connect, monkeypatch)
    _sql('update stripe_transfers set offset_cents=100 where owner_cents>0')
    _refund(sale, connect, 900)
    connect.reverse_fail = 'lost'
    stripe_recovery.recover(sale.pid)
    assert _sum('debt') == 100 and _sum('sending') == 300
    connect.reverse_fail = None
    freeze(LATER + timedelta(minutes=6))
    stripe_recovery.run_due()
    assert _sum('debt') == 100 and _sum('reversed') == 300
    assert _audit('payment.stripe_debt_returned') == []
    stripe_recovery.run_due()                                    # já respondida: continua sem baixar
    assert _sum('debt') == 100


def test_conferencia_de_uma_divida_com_erro_nao_trava_as_outras(world, freeze, connect, monkeypatch):
    sale = _paid(world, freeze, connect, monkeypatch)
    _refund(sale, connect, 900)
    connect.reverse_fail = 'refused'
    stripe_recovery.recover(sale.pid)
    broken = _owner_transfer(connect)
    other = next(t for t in connect.transfers if t['id'] != broken)['id']
    _panel(connect, other, 100)
    real = stripe_recovery._outside_total

    def fail(client, item):
        if item['stripe_transfer_id'] == broken:
            raise AppError(502, 'stripe_error', 'não existe')
        return real(client, item)

    monkeypatch.setattr(stripe_recovery, '_outside_total', fail)
    stripe_recovery.run_due()
    assert _sum('debt') == 300 and _sum('reversed') == 100
