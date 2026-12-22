"""Card 188: o interruptor "Pagamentos reais" decide sozinho entre simulado e Mercado Pago."""
import pytest
from psycopg.types.json import Jsonb

from app.config import settings
from app.core.db import one, tx
from app.services import payments
from app.services.payment_providers import MercadoPagoProvider
from conftest import admin_api, at, login, make_user, reserve


def _switch(on):
    with tx() as conn:
        conn.execute('''insert into global_settings(key, value) values ('payments_live', %s)
                        on conflict (key) do update set value=excluded.value''', (Jsonb(on),))


def _live_credentials(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(settings, 'mp_access_token', 'APP_USR-mock')
    monkeypatch.setattr(settings, 'mp_webhook_secret', 'mock')
    monkeypatch.setattr(MercadoPagoProvider, 'create_checkout',
                        lambda self, p, r, title, method: {'preference_id': 'pref', 'checkout_url': 'https://mp.example/c'})


def _reservation(world, freeze, api):
    freeze(at(2, 8))
    return reserve(api, world, 10, 'scheduled', at(2, 9)).json()['id']


def _checkout(api, rid):
    return api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})


@pytest.mark.parametrize('env_provider', ['simulated', 'mercadopago'])
def test_switch_alone_chooses_the_provider(world, freeze, monkeypatch, env_provider):
    monkeypatch.setattr(settings, 'payment_provider', env_provider)
    _live_credentials(monkeypatch)
    player = login(make_user('c188_choose'))
    rid = _reservation(world, freeze, player)
    off = _checkout(player, rid).json()
    assert off['provider'] == 'simulated'
    _switch(True)
    on = _checkout(player, rid).json()
    assert on['provider'] == 'mercadopago' and on['payment_id'] != off['payment_id']
    assert player.post(f"/payments/simulated/{off['payment_id']}/notify", json={'outcome': 'approved'}).status_code == 403


def test_off_on_server_allows_simulated_only_to_administration(world, freeze, monkeypatch):
    player = login(make_user('c188_public'))
    rid = _reservation(world, freeze, player)
    # Cobrança simulada criada em ambiente local não pode ser aprovada pelo público no servidor.
    pid = _checkout(player, rid).json()['payment_id']
    monkeypatch.setattr(settings, 'env', 'staging')
    response = _checkout(player, rid)
    assert response.status_code == 503 and response.json()['code'] == 'payments_unavailable', response.text
    response = player.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'})
    assert response.status_code == 503, response.text

    admin, _ = admin_api('c188_admin')
    admin_rid = reserve(admin, world, 10, 'scheduled', at(2, 9, 30)).json()['id']
    response = _checkout(admin, admin_rid)
    assert response.status_code == 200 and response.json()['simulated'] is True, response.text
    response = admin.post(f"/payments/simulated/{response.json()['payment_id']}/notify", json={'outcome': 'approved'})
    assert response.status_code == 200, response.text


def test_production_never_simulates(world, freeze, monkeypatch):
    admin, _ = admin_api('c188_prod_admin')
    rid = _reservation(world, freeze, admin)
    monkeypatch.setattr(settings, 'env', 'production')
    response = _checkout(admin, rid)
    assert response.status_code == 503 and response.json()['code'] == 'payments_unavailable', response.text


def test_switching_off_keeps_open_real_charge(world, freeze, monkeypatch):
    _live_credentials(monkeypatch)
    _switch(True)
    player = login(make_user('c188_open_real'))
    rid = _reservation(world, freeze, player)
    pid = _checkout(player, rid).json()['payment_id']
    _switch(False)
    response = _checkout(player, rid)
    assert response.status_code == 409 and response.json()['code'] == 'real_checkout_open', response.text
    # A confirmação do Mercado Pago real continua valendo com o interruptor desligado.
    with tx() as conn:
        assert payments.apply_status(conn, pid, 'approved', 'webhook') == 'approved'
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'confirmed'


def test_health_follows_the_switch(world, monkeypatch):
    player = login(make_user('c188_health'))
    monkeypatch.setattr(settings, 'payment_provider', 'simulated')
    assert player.get('/health').json()['payments_simulated'] is True
    _switch(True)
    assert player.get('/health').json()['payments_simulated'] is False


@pytest.mark.parametrize('attr,label', [('mp_access_token', 'Access Token'), ('mp_webhook_secret', 'webhook')])
def test_activation_says_what_is_missing_without_env_provider(world, freeze, monkeypatch, attr, label):
    freeze(at(2, 8))
    admin, _ = admin_api('c188_activation')
    _live_credentials(monkeypatch)
    monkeypatch.setattr(settings, 'payment_provider', 'simulated')
    body = {'value': True, 'reason': 'ativação autorizada'}
    monkeypatch.setattr(settings, attr, '')
    response = admin.put('/admin/settings/payments_live', json=body)
    assert response.status_code == 409 and label in response.json()['detail'], response.text
    _live_credentials(monkeypatch)
    response = admin.put('/admin/settings/payments_live', json=body)
    assert response.status_code == 200, response.text
