"""Card 597, pacote 3: divisão por venda e transferência no Stripe de teste. Nenhuma chamada sai para o Stripe."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import worker
from app.config import settings
from app.core import timeutil
from app.core.db import all_, one, tx
from app.services import stripe_provider, stripe_splits
from conftest import admin_api, at, login, make_user, reserve, link_streamers
from test_card597_stripe import FakeStripe, checkout, event, paid, pay_row, signed, use_stripe, WHSEC
from test_card499_streamers import _coupon, _streamer
from test_repasses import _console_do_dono

NOW = timeutil.now
LATER = at(2, 8) + timedelta(days=8)


class FakeConnect(FakeStripe):
    """Acrescenta contas v2, cobrança expandida e transferências ao Stripe falso do pacote 1."""

    def __init__(self):
        super().__init__()
        self.capability, self.transfers, self.fail, self.keys = {}, [], None, {}

    def __call__(self, method, url, *, headers, data=None, params=None, timeout=None, json=None):
        path = url.removeprefix('https://api.stripe.com/v1')
        if url.startswith('https://api.stripe.com/v2/core/accounts/'):
            account = url.rsplit('/', 1)[1]
            return self._ok({'id': account, 'configuration': {'recipient': {'capabilities': {
                'stripe_balance': {'stripe_transfers': {'status': self.capability.get(account, 'restricted')}}}}}})
        if path == '/transfers' and method == 'GET':
            self.calls.append(SimpleNamespace(method=method, path=path, data={}, params=params, headers=headers))
            return self._ok({'data': [t for t in self.transfers if t['transfer_group'] == params['transfer_group']]})
        if path == '/transfers' and method == 'POST':
            self.calls.append(SimpleNamespace(method=method, path=path, data=data, params={}, headers=headers))
            if self.fail == 'down':   # não chegou a criar
                return SimpleNamespace(status_code=500, json=lambda: {})
            if self.fail == 'refused':
                return SimpleNamespace(status_code=400, json=lambda: {})
            key = headers['Idempotency-Key']
            if key not in self.keys:
                meta = {k[9:-1]: v for k, v in data.items() if k.startswith('metadata[')}
                self.keys[key] = {'id': f'tr_{len(self.transfers) + 1}', 'amount': data['amount'], 'metadata': meta,
                                  'currency': data['currency'], 'source_transaction': data['source_transaction'],
                                  'destination': data['destination'], 'transfer_group': data['transfer_group']}
                self.transfers.append(self.keys[key])
            if self.fail == 'lost':   # o Stripe criou, a resposta se perdeu
                return SimpleNamespace(status_code=500, json=lambda: {})
            return self._ok(self.keys[key])
        return super().__call__(method, url, headers=headers, data=data, params=params, timeout=timeout)

    def posts(self):
        return [c for c in self.calls if c.method == 'POST' and c.path == '/transfers']


@pytest.fixture
def connect(monkeypatch):
    fake = FakeConnect()
    monkeypatch.setattr(stripe_provider.httpx, 'request', fake)
    monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_test_card597')
    monkeypatch.setattr(settings, 'stripe_webhook_secret', WHSEC)
    return fake


def _sql(query, *args):
    with tx() as conn:
        conn.execute(query, args)


def _account(user, fake, capability='active'):
    account = f"acct_{str(user['id'])[:8]}"
    fake.capability[account] = capability
    _sql("""insert into stripe_accounts(user_id, account_id) values (%s,%s)
            on conflict (user_id) do update set account_id=excluded.account_id""", user["id"], account)
    return account


def _sale(world, freeze, monkeypatch, fake, *, streamer_has_account=True):
    """Venda de R$ 10 com cupom de 10% (paga R$ 9), console de proprietário (30%) e streamer (10%), já jogada."""
    owner = make_user('dono_split', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    person = make_user('streamer_split')
    freeze(at(2, 7))
    admin, _ = admin_api('chefe_split')
    streamer = _streamer(admin, bps=1000, email=person['email']) if streamer_has_account else _streamer(admin, bps=1000)
    link_streamers()   # o recebedor é o vínculo (aqui, a conta do e-mail), já com os termos aceitos
    assert _coupon(admin, streamer).status_code == 201
    buyer = make_user('cliente_split')
    use_stripe(buyer, owner, person, monkeypatch=monkeypatch)
    player = login(buyer)
    r = reserve(player, world, 10, 'scheduled', at(2, 8), coupon_code='FULANA10')
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert checkout(player, rid).status_code == 200
    row = pay_row(rid)
    session = paid(fake, row)
    assert signed(player, event('checkout.session.completed', session)).status_code == 200
    freeze(at(2, 8))
    worker.tick()
    joined = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{joined['session_id']}/end").status_code == 200
    fake.intents['pi_1']['latest_charge'] = {'id': 'py_1', 'paid': True, 'disputed': False, 'currency': 'brl',
                                              'amount': row['amount_cents'], 'amount_refunded': 0}
    _sql('update payments set approved_at=%s, created_at=%s where id=%s', at(2, 8), at(2, 8), row['id'])
    freeze(LATER)
    boss, _ = admin_api('chefe_split2')
    return SimpleNamespace(owner=owner, person=person, buyer=buyer, pid=row['id'], rid=rid, boss=boss)


def _transfer(sale, boss=None, reason='Repasse conferido pelo dono'):
    return (boss or sale.boss).post(f'/admin/stripe-splits/{sale.pid}/transfer', json={'reason': reason})


def _audit(action):
    with tx() as conn:
        return all_(conn, 'select reason, details from audit_logs where action=%s order by id', (action,))


def _split(sale):
    with tx() as conn:
        return one(conn, 'select * from stripe_splits where payment_id=%s', (sale.pid,))


def _refund(sale, fake, cents):
    """Estorno concluído: registro, apurações recalculadas e a cobrança no Stripe falso."""
    from app.services import owner_settlements
    _sql('''insert into refunds(payment_id, reservation_id, amount_cents, status, reason)
            values (%s,%s,%s,'completed','teste')''', sale.pid, sale.rid, cents)
    with tx() as conn:
        owner_settlements.refresh(conn, sale.rid)
    fake.intents['pi_1']['latest_charge']['amount_refunded'] = cents


def _rows(sale):
    with tx() as conn:
        return all_(conn, '''select recipient_user_id, owner_cents, streamer_cents, status, hold_reason
                             from stripe_transfers where payment_id=%s order by owner_cents desc''', (sale.pid,))


def test_divide_e_transfere_uma_vez_por_pessoa_ligado_a_cobranca(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    r = _transfer(sale)
    assert r.status_code == 200, r.text
    assert [x['status'] for x in r.json()['results']] == ['created', 'created']
    posts = connect.posts()
    assert sorted(c.data['amount'] for c in posts) == [100, 300]
    assert all(c.data['source_transaction'] == 'py_1' and c.data['transfer_group'] == f'payment:{sale.pid}' for c in posts)
    assert not any('application_fee' in k for c in posts for k in c.data)
    with tx() as conn:
        split = one(conn, 'select * from stripe_splits where payment_id=%s', (sale.pid,))
    assert (split['total_cents'], split['owner_cents'], split['streamer_cents'], split['platform_cents']) == (900, 300, 100, 500)
    again = _transfer(sale)
    assert [x['status'] for x in again.json()['results']] == ['already_sent', 'already_sent']
    assert len(connect.posts()) == 2
    listed = sale.boss.get('/admin/stripe-splits').json()
    assert listed[0]['platform_cents'] == 500 and {t['status'] for t in listed[0]['transfers']} == {'created'}
    from app.services import owner_payouts
    with tx() as conn:   # venda do Stripe nunca vira repasse por Pix
        owner_payouts.schedule_due(conn)
        assert not one(conn, '''select 1 from owner_payouts p join owner_settlements st on st.id=p.settlement_id''')


def test_proprietario_e_streamer_na_mesma_pessoa_recebe_junto():
    # Na compra o cupom do próprio dono é recusado; o caso só existe se o vínculo do streamer mudar depois.
    shares = stripe_splits._shares({'owner_user_id': 'p', 'streamer_user_id': 'p', 'owner_cents': 300, 'streamer_cents': 100})
    assert shares == {'p': {'owner_cents': 300, 'streamer_cents': 100}}


@pytest.mark.parametrize('caso', ['restrita', 'sem_conta', 'fora_da_lista'])
def test_retida_sem_conta_ativa_e_liberada_depois(world, freeze, connect, monkeypatch, caso):
    sale = _sale(world, freeze, monkeypatch, connect, streamer_has_account=caso != 'sem_conta')
    _account(sale.owner, connect)
    account = _account(sale.person, connect, 'restricted' if caso == 'restrita' else 'active')
    if caso == 'fora_da_lista':
        use_stripe(sale.buyer, sale.owner, monkeypatch=monkeypatch)
    r = _transfer(sale)
    assert sorted(x['status'] for x in r.json()['results']) == ['created', 'held'], r.text
    assert [c.data['amount'] for c in connect.posts()] == [300]
    if caso == 'sem_conta':
        return
    connect.capability[account] = 'active'
    use_stripe(sale.buyer, sale.owner, sale.person, monkeypatch=monkeypatch)
    assert sorted(x['status'] for x in _transfer(sale).json()['results']) == ['already_sent', 'created']
    assert [c.data['amount'] for c in connect.posts()] == [300, 100]
    assert [x['status'] for x in _rows(sale)] == ['created', 'created']


def test_resposta_perdida_nao_paga_duas_vezes(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    connect.fail = 'lost'
    assert {x['status'] for x in _transfer(sale).json()['results']} == {'unknown'}
    connect.fail = None
    freeze(LATER + timedelta(minutes=6))
    connect.keys.clear()                                             # idempotência do Stripe já vencida
    assert {x['status'] for x in _transfer(sale).json()['results']} == {'already_sent'}
    assert len(connect.transfers) == 2 and len(connect.posts()) == 2
    assert [x['status'] for x in _rows(sale)] == ['created', 'created']


def test_sem_resposta_espera_antes_de_tentar_com_a_mesma_chave(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    connect.fail = 'down'
    assert {x['status'] for x in _transfer(sale).json()['results']} == {'unknown'}
    connect.fail = None
    assert {x['status'] for x in _transfer(sale).json()['results']} == {'in_progress'}
    assert connect.transfers == []
    freeze(LATER + timedelta(minutes=6))
    assert {x['status'] for x in _transfer(sale).json()['results']} == {'created'}
    keys = [c.headers['Idempotency-Key'] for c in connect.posts()]
    assert len(keys) == 4 and len(set(keys)) == 2 and len(connect.transfers) == 2


def test_recusa_definitiva_tenta_de_novo_com_outra_chave(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    connect.fail = 'refused'
    assert {x['status'] for x in _transfer(sale).json()['results']} == {'failed'}
    connect.fail = None
    assert {x['status'] for x in _transfer(sale).json()['results']} == {'created'}
    keys = [c.headers['Idempotency-Key'] for c in connect.posts()]
    assert len(set(keys)) == 4 and len(connect.transfers) == 2


@pytest.mark.parametrize('caso', ['recente', 'estorno_no_stripe', 'contestada', 'retida', 'mercado_pago', 'sem_chave', 'admin_comum'])
def test_nao_transfere(world, freeze, connect, monkeypatch, caso):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    boss = None
    if caso == 'recente':
        freeze(at(2, 8) + timedelta(days=6))
        boss, _ = admin_api('chefe_split3')
    if caso == 'estorno_no_stripe':
        connect.intents['pi_1']['latest_charge']['amount_refunded'] = 100
    if caso == 'contestada':
        connect.intents['pi_1']['latest_charge']['disputed'] = True
    if caso == 'retida':
        _sql("update owner_settlements set status='held' where reservation_id=%s", sale.rid)
    if caso == 'mercado_pago':
        _sql("delete from global_settings where key='payment_gateway'")
    if caso == 'sem_chave':
        monkeypatch.setattr(settings, 'stripe_secret_key', '')
    if caso == 'admin_comum':
        boss, _ = admin_api('admin_split', role='admin')
    r = _transfer(sale, boss)
    assert connect.posts() == [], r.text
    if caso == 'mercado_pago':
        assert {x['status'] for x in r.json()['results']} == {'held'}
    else:
        assert r.status_code in (403, 409, 503), r.text


def test_worker_registra_a_divisao_antes_dos_7_dias(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    freeze(at(2, 9))
    assert stripe_splits.record_due() == 1
    with tx() as conn:
        listed = stripe_splits.admin_listing(conn)
    assert listed[0]['owner_cents'] == 300 and listed[0]['eligible'] is False and listed[0]['transfers'] == []
    assert connect.posts() == []


def test_espera_24_horas_depois_do_fim_da_sessao(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    ended = LATER - timedelta(hours=1)          # venda com mais de 7 dias, sessão encerrada há pouco
    _sql('update game_sessions set ended_at=%s where reservation_id=%s', ended, sale.rid)
    freeze(ended + timedelta(hours=23, minutes=59))
    r = _transfer(sale, admin_api('chefe_24a')[0])
    assert r.status_code == 409 and '24 horas' in r.text and connect.posts() == []
    freeze(ended + timedelta(hours=24))
    assert _transfer(sale, admin_api('chefe_24b')[0]).status_code == 200 and len(connect.posts()) == 2


def test_motivo_obrigatorio_e_auditado(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    assert _transfer(sale, reason='     ').status_code == 422 and connect.posts() == []
    assert _transfer(sale, reason='Semana 1').status_code == 200
    assert [a['reason'] for a in _audit('payment.stripe_transfer_created')] == ['Semana 1', 'Semana 1']


def test_estorno_depois_de_transferir_marca_avisa_e_audita(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    _transfer(sale)
    assert _split(sale)['excess_cents'] == 0
    _refund(sale, connect, 900)
    assert stripe_splits.record_due() == 1 and stripe_splits.record_due() == 1
    assert _split(sale)['excess_cents'] == 400
    assert [a['details']['excess_cents'] for a in _audit('payment.stripe_refund_after_transfer')] == [400]
    with tx() as conn:
        assert one(conn, "select 1 from notification_deliveries where event_code='stripe_money_alert'")


def test_estorno_parcial_nunca_envia_mais_que_o_retido(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    streamer = _account(sale.person, connect, 'restricted')
    _transfer(sale)                                     # dono recebe 300; streamer retido
    _refund(sale, connect, 700)                         # a venda retém 200
    connect.capability[streamer] = 'active'
    r = _transfer(sale)
    assert [c.data['amount'] for c in connect.posts()] == [300], r.text
    assert _split(sale)['excess_cents'] >= 100


def test_adocao_grava_o_valor_real_e_divergencia_nao_e_adotada(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect)
    connect.fail = 'lost'
    _transfer(sale)
    assert len(_audit('payment.stripe_transfer_unknown')) == 2
    connect.fail = None
    next(t for t in connect.transfers if t['amount'] == 100)['amount'] = 90      # diferente do que mandamos
    _refund(sale, connect, 450)
    freeze(LATER + timedelta(minutes=6))
    assert stripe_splits.reconcile_sending() == 1        # sem ninguém tocar no botão
    assert stripe_splits.reconcile_sending() == 1
    rows = {(r['owner_cents'], r['streamer_cents'], r['status']) for r in _rows(sale)}
    assert rows == {(300, 0, 'created'), (0, 100, 'sending')}       # valor real, não o recalculado
    assert len(_audit('payment.stripe_transfer_mismatch')) == 1 and len(_audit('payment.stripe_transfer_adopted')) == 1
    assert _split(sale)['excess_cents'] > 0
    r = _transfer(sale)
    assert len(connect.posts()) == 2, r.text             # divergente nunca é reenviado
