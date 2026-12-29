"""Card 597, pacote 2: cadastro de quem recebe no Stripe (somente teste). Nenhuma chamada sai para o Stripe."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.config import settings
from app.core import timeutil
from app.core.db import all_, one, tx
from app.services import stripe_accounts, stripe_provider
from conftest import admin_api, login, make_user
from test_card597_stripe import WHSEC, use_stripe
from test_repasses import _console_do_dono

CONNECT_SECRET = 'whsec_connect_card597'
NOW = timeutil.now


class FakeConnect:
    def __init__(self):
        self.calls, self.accounts = [], {}

    def __call__(self, method, url, *, headers, params=None, timeout=None, data=None, json=None):
        path = url.removeprefix('https://api.stripe.com/v2')
        self.calls.append(SimpleNamespace(method=method, path=path, body=json, params=params, headers=headers))
        if method == 'POST' and path == '/core/accounts':
            key = headers['Idempotency-Key']
            account = self.accounts.setdefault(key, {'id': f'acct_{len(self.accounts) + 1}', 'capability': 'restricted'})
            return self._ok({'id': account['id']})
        if method == 'POST' and path == '/core/account_links':
            return self._ok({'url': f"https://connect.stripe.com/setup/{json['account']}"})
        if method == 'GET' and path.startswith('/core/accounts/'):
            found = next(a for a in self.accounts.values() if a['id'] == path.rsplit('/', 1)[1])
            return self._ok({'id': found['id'], 'configuration': {'recipient': {'capabilities': {
                'stripe_balance': {'stripe_transfers': {'status': found['capability']}}}}}})
        raise AssertionError(f'chamada inesperada {method} {path}')

    def set_capability(self, value):
        for account in self.accounts.values():
            account['capability'] = value

    @staticmethod
    def _ok(body):
        return SimpleNamespace(status_code=200, json=lambda: body)


@pytest.fixture
def connect(monkeypatch):
    fake = FakeConnect()
    monkeypatch.setattr(stripe_provider.httpx, 'request', fake)
    monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_test_card597')
    monkeypatch.setattr(settings, 'stripe_webhook_secret', WHSEC)
    monkeypatch.setattr(settings, 'stripe_connect_webhook_secret', CONNECT_SECRET)
    return fake


def _owner(world, monkeypatch, listed=True, username='dono_597'):
    owner = make_user(username, roles=('client', 'owner'))
    api = _console_do_dono(world, owner)
    use_stripe(*([owner] if listed else []), monkeypatch=monkeypatch)
    return owner, api


def _row(user):
    with tx() as conn:
        return one(conn, 'select * from stripe_accounts where user_id=%s', (user['id'],))


def _sql(query, *args):
    with tx() as conn:
        conn.execute(query, args)


def _reminders(user):
    with tx() as conn:
        return all_(conn, """select dedupe_key, payload from notification_deliveries
                             where user_id=%s and event_code='stripe_onboarding_reminder'""", (user['id'],))


def test_dono_da_lista_cria_uma_conta_so_e_recebe_o_link(world, connect, monkeypatch):
    owner, api = _owner(world, monkeypatch)
    assert api.get('/me/stripe-account').json() == {'enabled': True, 'status': 'pending'}
    first = api.post('/me/stripe-account/link')
    second = api.post('/me/stripe-account/link')
    assert first.status_code == second.status_code == 200, first.text
    assert first.json()['url'] == 'https://connect.stripe.com/setup/acct_1'
    created = [c for c in connect.calls if c.path == '/core/accounts']
    assert len(created) == 1 and created[0].headers['Idempotency-Key'] == f"tdf-account:{owner['id']}"
    body = created[0].body
    assert body['defaults']['responsibilities'] == {'fees_collector': 'stripe', 'losses_collector': 'stripe'}
    assert body['identity']['country'] == 'br' and body['identity']['individual']['email'] == owner['email']
    assert 'attestations' not in body['identity'] and 'id_numbers' not in json.dumps(body)
    link = [c for c in connect.calls if c.path == '/core/account_links'][-1].body
    assert link['use_case']['account_onboarding']['return_url'].endswith('/recebimentos?retorno=1')
    assert _row(owner)['account_id'] == 'acct_1'


def test_status_pendente_restrito_e_ativo(world, connect, monkeypatch):
    owner, api = _owner(world, monkeypatch)
    api.post('/me/stripe-account/link')
    assert api.post('/me/stripe-account/sync').json()['status'] == 'pending'       # ainda não voltou do Stripe
    assert api.post('/me/stripe-account/sync?returned=true').json()['status'] == 'restricted'
    with tx() as conn:
        assert not stripe_accounts.account_ready(conn, owner['id'])
    connect.set_capability('active')
    assert api.post('/me/stripe-account/sync').json()['status'] == 'active'
    with tx() as conn:
        assert stripe_accounts.account_ready(conn, owner['id'])
    assert api.post('/me/stripe-account/link').status_code == 409                 # pronta não reabre o cadastro
    connect.set_capability('restricted')                                          # deixou de ser ativa
    assert api.post('/me/stripe-account/sync').json()['status'] == 'restricted'


@pytest.mark.parametrize('blocked', ['fora_da_lista', 'mercado_pago', 'sem_chave_de_teste', 'chave_live'])
def test_desligado_nao_chama_o_stripe(world, connect, monkeypatch, blocked):
    owner, api = _owner(world, monkeypatch, listed=blocked != 'fora_da_lista')
    if blocked == 'mercado_pago':
        _sql("delete from global_settings where key='payment_gateway'")
    if blocked == 'sem_chave_de_teste':
        monkeypatch.setattr(settings, 'stripe_secret_key', '')
    if blocked == 'chave_live':
        monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_live_nunca')
    assert api.get('/me/stripe-account').json() == {'enabled': False, 'status': None}
    assert api.post('/me/stripe-account/link').status_code == 404
    assert api.post('/me/stripe-account/sync').json()['enabled'] is False
    assert stripe_accounts.send_reminders() == 0
    assert connect.calls == [] and _row(owner) is None


def test_quem_nao_recebe_repasse_nao_tem_cadastro(world, connect, monkeypatch):
    user = make_user('cliente_597')
    use_stripe(user, monkeypatch=monkeypatch)
    api = login(user)
    assert api.get('/me/stripe-account').json()['enabled'] is False
    assert api.post('/me/stripe-account/link').status_code == 404 and connect.calls == []


def test_streamer_recebe_pela_conta_do_proprio_email_confirmado(world, connect, monkeypatch):
    person = make_user('streamer_597')
    admin, _ = admin_api('chefe_597s')
    _sql("""insert into streamers(name, platforms, commission_bps, email) values ('Fulana', '{twitch}', 1000, %s),
            ('Sem Conta', '{kick}', 1000, 'ninguem@teste.com')""", person['email'].upper())
    use_stripe(person, monkeypatch=monkeypatch)
    api = login(person)
    assert api.get('/me/stripe-account').json()['enabled'] is True
    assert api.post('/me/stripe-account/link').status_code == 200
    items = admin.get('/admin/stripe-accounts').json()['items']
    assert [(i['username'], i['status']) for i in items] == [('streamer_597', 'pending'), ('Sem Conta', 'no_site_account')]
    assert not any('@' in str(i) for i in items)
    _sql('update users set email_verified_at=null where id=%s', person['id'])
    with tx() as conn:
        assert not stripe_accounts.is_payee(conn, person['id'])


def test_lista_da_equipe_exige_financeiro(world, connect, monkeypatch):
    _owner(world, monkeypatch)
    operator, _ = admin_api('operador_597', role='operator')
    assert operator.get('/admin/stripe-accounts').status_code == 403
    limited, user = admin_api('sem_fin_597', role='admin')
    _sql('insert into user_permissions(user_id, overrides) values (%s, %s::jsonb)', user['id'],
         json.dumps({'menu:financeiro': False}))
    assert limited.get('/admin/stripe-accounts').status_code == 403


def test_lembrete_a_cada_tres_dias_ate_cinco_e_para_quando_ativo(world, connect, monkeypatch):
    owner, api = _owner(world, monkeypatch)
    start = NOW()
    for step in range(7):
        monkeypatch.setattr(timeutil, 'now', lambda step=step: start + timedelta(days=3 * step, minutes=step))
        stripe_accounts.send_reminders()
        assert stripe_accounts.send_reminders() == 0      # no mesmo ciclo não repete
    rows = _reminders(owner)
    assert len(rows) == 5 and rows[0]['payload']['link'].endswith('/recebimentos')
    assert connect.calls == []                            # lembrete não cria conta no Stripe

    _sql("update stripe_accounts set reminder_count=0, last_reminder_at=null, status='active' where user_id=%s", owner['id'])
    assert stripe_accounts.send_reminders() == 0


def test_consulta_periodica_e_aviso_do_stripe_atualizam_o_status(world, connect, monkeypatch):
    owner, api = _owner(world, monkeypatch)
    api.post('/me/stripe-account/link')
    connect.set_capability('active')
    assert stripe_accounts.sync_due() == 1 and _row(owner)['status'] == 'active'
    assert stripe_accounts.sync_due() == 0                # ativa só volta a ser lida no dia seguinte

    connect.set_capability('restricted')
    event = {'id': 'evt_acc_1', 'type': 'account.updated', 'livemode': False, 'data': {'object': {'id': 'acct_1'}}}
    assert _send(api, event, CONNECT_SECRET).json() == {'status': 'processed'}
    assert _row(owner)['status'] == 'restricted'
    assert _send(api, event, CONNECT_SECRET).json() == {'status': 'duplicate'}
    assert _send(api, {**event, 'id': 'evt_acc_2', 'data': {'object': {'id': 'acct_999'}}},
                 CONNECT_SECRET).json() == {'status': 'ignored'}
    assert _send(api, {**event, 'id': 'evt_acc_3'}, 'whsec_errado').status_code == 401


def _send(api, event, secret):
    import hashlib
    import hmac
    import time
    body, ts = json.dumps(event).encode(), int(time.time())
    sig = hmac.new(secret.encode(), f'{ts}.'.encode() + body, hashlib.sha256).hexdigest()
    return api.c.post('/webhooks/stripe', content=body, headers={'Stripe-Signature': f't={ts},v1={sig}'})
