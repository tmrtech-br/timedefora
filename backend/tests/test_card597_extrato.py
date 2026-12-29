"""Extrato e dados do cadastro: isolamento, fotografia, cálculo e controles do Stripe de teste."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from app.config import settings
from app.core.db import insert, one, tx
from app.services import stripe_accounts, stripe_payouts, stripe_provider
from conftest import admin_api, login, make_user
from test_card597_lote import _schedule
from test_card597_split import LATER, _account, _sale, _sql, connect  # noqa: F401
from test_card597_stripe import WHSEC, use_stripe
from test_repasses import _console_do_dono


@pytest.fixture(autouse=True)
def sem_lotes_antigos(world):
    _sql('delete from stripe_batches')


def test_dois_proprietarios_nao_recebem_dados_um_do_outro(world, connect, monkeypatch):
    first = make_user('extrato_dono_um', roles=('client', 'owner'))
    second = make_user('extrato_dono_dois', roles=('client', 'owner'))
    _console_do_dono(world, first)
    with tx() as conn:
        insert(conn, 'consoles', {'code': 'EXTRATO-02', 'name': 'Console de teste',
                                  'platform_id': world['platform']['id'], 'owner_user_id': second['id']})
    use_stripe(first, second, monkeypatch=monkeypatch)
    report = {'people': [
        {'user_id': str(first['id']), 'sent_cents': 123, 'offset_cents': 0, 'held_cents': 0, 'sales': 1, 'reasons': []},
        {'user_id': str(second['id']), 'sent_cents': 456, 'offset_cents': 0, 'held_cents': 78, 'sales': 1, 'reasons': ['motivo exclusivo']},
    ], 'sales': [{'reservation_code': 'VENDA-PRIVADA'}]}
    _sql('insert into stripe_batches(slot, finished_at, report) values (%s,%s,%s)', LATER, LATER, Jsonb(report))
    a = login(first).get('/me/stripe-statement').json()
    b = login(second).get('/me/stripe-statement').json()
    assert [x['sent_cents'] for x in a['batches']] == [123]
    assert [x['sent_cents'] for x in b['batches']] == [456]
    assert 'motivo exclusivo' not in json.dumps(a) and 'VENDA-PRIVADA' not in json.dumps(b)


def test_extrato_isola_pessoas_e_preserva_fotografia(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect, 'restricted')
    _schedule(LATER)
    assert stripe_payouts.run_due() == 1
    owner = login(sale.owner).get('/me/stripe-statement')
    person = login(sale.person).get('/me/stripe-statement')
    assert owner.status_code == person.status_code == 200
    a, b = owner.json(), person.json()
    assert a['batches'][0]['sent_cents'] == 300
    assert a['batches'][0]['held_cents'] == 0
    assert b['batches'][0]['held_cents'] == 100
    assert b['batches'][0]['sent_cents'] == 0
    assert len(a['transfers']) == 1 and b['transfers'] == []
    assert b['batches'][0]['reasons']
    for data in (a, b):
        encoded = json.dumps(data)
        assert str(sale.owner['id']) not in encoded and str(sale.person['id']) not in encoded
        assert 'reservation_code' not in encoded and 'account_id' not in encoded
    # Um estado posterior não modifica a fotografia.
    _sql("update stripe_splits set hold_reason=null where payment_id=%s", sale.pid)
    assert login(sale.person).get('/me/stripe-statement').json()['batches'] == b['batches']
    with tx() as conn:
        transfer = one(conn, "select id from stripe_transfers where payment_id=%s and recipient_user_id=%s and status='created'", (sale.pid, sale.owner['id']))
        conn.execute("""insert into stripe_recoveries(payment_id, transfer_id, recipient_user_id, owner_cents, streamer_cents, status)
                        values (%s,%s,%s,50,0,'debt')""", (sale.pid, transfer['id'], sale.owner['id']))
    assert login(sale.owner).get('/me/stripe-statement').json()['recoveries'][0]['open_cents'] == 50
    assert login(sale.person).get('/me/stripe-statement').json()['recoveries'] == []


@pytest.mark.parametrize('mode', ['fora_lista', 'provedor', 'chave_real', 'sem_webhook'])
def test_extrato_indisponivel_fora_do_ambiente_de_teste(world, freeze, connect, monkeypatch, mode):
    sale = _sale(world, freeze, monkeypatch, connect)
    if mode == 'fora_lista':
        monkeypatch.setattr(settings, 'stripe_test_user_ids', ())
    elif mode == 'provedor':
        _sql("update global_settings set value=%s where key='payment_gateway'", Jsonb('mercadopago'))
    elif mode == 'chave_real':
        monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_live_invalida')
    else:
        monkeypatch.setattr(settings, 'stripe_webhook_secret', '')
    assert login(sale.owner).get('/me/stripe-statement').status_code == 404


def test_financeiro_e_vazio(world, monkeypatch):
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, user_id: True)
    operator, _ = admin_api('operador_extrato', role='operator')
    assert operator.get('/me/stripe-statement').status_code == 403
    admin, user = admin_api('financeiro_extrato', role='admin')
    assert admin.get('/me/stripe-statement').json() == {
        'batches': [], 'last_batch_slot': None, 'transfers': [], 'recoveries': []}
    _sql('insert into user_permissions(user_id, overrides) values (%s,%s)', user['id'], Jsonb({'menu:financeiro': False}))
    assert admin.get('/me/stripe-statement').status_code == 403


def test_lote_sem_fotografia_e_calculado_e_lote_vazio_e_avisado(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    _account(sale.person, connect, 'restricted')
    _schedule(LATER)
    assert stripe_payouts.run_due() == 1
    recorded = login(sale.person).get('/me/stripe-statement').json()['batches'][0]
    assert recorded['calculated'] is False
    _sql('update stripe_batches set report=null')   # lote anterior à migração 141
    old = login(sale.person).get('/me/stripe-statement').json()
    assert old['batches'] == [{**recorded, 'calculated': True}]
    mine = login(sale.owner).get('/me/stripe-statement').json()
    assert mine['batches'][0]['sent_cents'] == 300 and mine['batches'][0]['held_cents'] == 0
    # Um lote posterior sem nada desta pessoa não vira linha, mas é informado como o último.
    later = LATER + timedelta(days=7)
    _sql('insert into stripe_batches(slot, finished_at, report) values (%s,%s,%s)', later, later, Jsonb({'people': []}))
    data = login(sale.person).get('/me/stripe-statement').json()
    assert len(data['batches']) == 1 and data['last_batch_slot'] != data['batches'][0]['slot']


class FakeDetails:
    """Stripe falso dos dados do cadastro: devolve também o que nunca pode chegar à tela."""

    def __init__(self):
        self.paths, self.down, self.bank = [], set(), True

    def __call__(self, method, url, *, headers, params=None, **_):
        assert method == 'GET'
        kind = 'banco' if url.endswith('/external_accounts') else 'conta'
        self.paths.append(url)
        if kind in self.down:
            return SimpleNamespace(status_code=500, json=lambda: {})
        account = url.split('/accounts/')[1].split('/')[0]
        if kind == 'conta':
            body = {'id': account, 'display_name': 'Apelido', 'contact_email': f'titular-{account}@exemplo.com',
                    'created': '2026-12-20T12:00:00.000Z',
                    'identity': {'individual': {'given_name': 'Pessoa', 'surname': account[-8:],
                                                'id_numbers': [{'type': 'br_cpf', 'value': '12345678909'}]}}}
        else:
            body = {'data': [{'id': 'ba_secreto', 'object': 'bank_account', 'bank_name': 'Banco de Teste',
                              'last4': '6789', 'routing_number': '1100000', 'account': account}] if self.bank else []}
        return SimpleNamespace(status_code=200, json=lambda: body)


def test_dados_do_cadastro_mascarados_isolados_e_com_falha_do_stripe(world, monkeypatch):
    first = make_user('dados_um', roles=('client', 'owner'))
    second = make_user('dados_dois', roles=('client', 'owner'))
    _console_do_dono(world, first)
    with tx() as conn:
        insert(conn, 'consoles', {'code': 'DADOS-02', 'name': 'Console de teste',
                                  'platform_id': world['platform']['id'], 'owner_user_id': second['id']})
    use_stripe(first, second, monkeypatch=monkeypatch)
    fake = FakeDetails()
    monkeypatch.setattr(stripe_provider.httpx, 'request', fake)
    monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_test_card597')
    monkeypatch.setattr(settings, 'stripe_webhook_secret', WHSEC)
    client = login(first)
    assert client.get('/me/stripe-account/details').json() == {'has_account': False}
    for user, account in ((first, 'acct_primeiro'), (second, 'acct_segundo0')):
        _sql("insert into stripe_accounts(user_id, account_id, status) values (%s,%s,'active')", user['id'], account)

    mine = client.get('/me/stripe-account/details').json()
    assert mine['name'] == 'Pessoa primeiro' and mine['email'] == 'ti***@exemplo.com'
    assert mine['bank'] == {'name': 'Banco de Teste', 'last4': '6789'} and mine['stripe_failed'] is False
    assert mine['status'] == 'active' and mine['created_at'] and mine['next_payout_at']
    assert all('acct_primeiro' in path for path in fake.paths)
    encoded = json.dumps(mine)
    for secret in ('12345678909', 'acct_', 'ba_', '1100000', 'titular-', 'segundo0', str(second['id'])):
        assert secret not in encoded
    other = login(second).get('/me/stripe-account/details').json()
    assert other['name'] == 'Pessoa segundo0' and 'primeiro' not in json.dumps(other)

    fake.bank = False
    partial = client.get('/me/stripe-account/details').json()
    assert partial['bank'] is None and partial['stripe_failed'] is False
    fake.down = {'conta', 'banco'}
    down = client.get('/me/stripe-account/details')
    assert down.status_code == 200
    body = down.json()
    assert body['stripe_failed'] is True and body['name'] is None and body['bank'] is None
    assert body['status'] == 'active' and body['next_payout_at']


def test_dados_do_cadastro_exigem_financeiro_para_equipe(world, monkeypatch):
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, user_id: True)
    operator, _ = admin_api('operador_dados', role='operator')
    assert operator.get('/me/stripe-account/details').status_code == 403
    admin, user = admin_api('financeiro_dados', role='admin')
    assert admin.get('/me/stripe-account/details').json() == {'has_account': False}
    _sql('insert into user_permissions(user_id, overrides) values (%s,%s)', user['id'], Jsonb({'menu:financeiro': False}))
    assert admin.get('/me/stripe-account/details').status_code == 403
