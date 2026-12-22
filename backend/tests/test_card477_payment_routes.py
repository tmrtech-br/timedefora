import base64
import json
from datetime import timedelta
from types import SimpleNamespace

import pyotp
import pytest
from psycopg.types.json import Jsonb

from app.config import settings
from app.core import security, timeutil
from app.core.db import one, tx
from app.services import payment_config
from app.services.payment_providers import MercadoPagoProvider
from conftest import admin_api


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, 'payment_secrets_keys', json.dumps({'v1': base64.b64encode(b'x' * 32).decode()}))
    monkeypatch.setattr(settings, 'payment_secrets_key_version', 'v1')
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'env-fake')
    monkeypatch.setattr(settings, 'mp_webhook_secret', 'env-hook')


def next_code(user):
    with tx() as conn:
        row = one(conn, 'select totp_secret_enc from mfa_factors where user_id=%s and confirmed_at is not null', (user['id'],))
    timeutil.set_now(timeutil.now() + timedelta(seconds=31))
    return pyotp.TOTP(security.decrypt(row['totp_secret_enc'])).at(timeutil.now())


def test_route_totp_audit_and_live_lock(configured, monkeypatch):
    api, user = admin_api('card477_super')
    monkeypatch.setattr('app.routers.admin.httpx.get', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {'tags': ['test_user']}))
    body = {'environment': 'test', 'access_token': 'fake-test-token', 'webhook_secret': 'fake-webhook', 'totp_code': '000000', 'reason': 'Troca autorizada'}
    assert api.put('/admin/settings/payment-account', json=body).status_code == 400
    body['totp_code'] = next_code(user)
    response = api.put('/admin/settings/payment-account', json=body)
    assert response.status_code == 200, response.text
    assert 'fake-test-token' not in response.text and 'fake-webhook' not in response.text
    view = api.get('/admin/settings/payment-account')
    assert view.status_code == 200
    assert 'fake-test-token' not in view.text and 'fake-webhook' not in view.text
    with tx() as conn:
        cfg = payment_config.get_effective_mp_config(conn)
        assert cfg.access_token == 'fake-test-token' and cfg.webhook_secret == 'fake-webhook'
        audit = one(conn, "select reason, details from audit_logs where action='payment.credentials_updated' order by id desc limit 1")
        assert audit['reason'] == 'Troca autorizada'
        assert 'fake-test-token' not in str(audit) and 'fake-webhook' not in str(audit)
        assert one(conn, "select value from global_settings where key='payments_live'") is None
        conn.execute("insert into global_settings(key,value) values ('payments_live', %s)", (Jsonb(True),))
    body['totp_code'] = next_code(user)
    assert api.put('/admin/settings/payment-account', json=body).status_code == 409


def test_ordinary_admin_rejected(configured):
    api, user = admin_api('card477_admin', role='admin')
    result = api.put('/admin/settings/payment-account', json={'environment':'test', 'access_token':'fake', 'totp_code':next_code(user), 'reason':'Teste autorizado'})
    assert result.status_code == 403


def test_provider_snapshot_and_account_cache(configured, monkeypatch):
    calls = []
    def get(*args, **kwargs):
        calls.append(kwargs['headers']['Authorization'])
        return SimpleNamespace(status_code=200, json=lambda: {'tags': ['test_user'] if len(calls) == 1 else []})
    monkeypatch.setattr('app.services.payment_providers.httpx.get', get)
    a = payment_config.EffectivePaymentConfig('live', 'fake-a', '', 'tela', 'nenhuma')
    b = payment_config.EffectivePaymentConfig('live', 'fake-b', '', 'tela', 'nenhuma')
    assert MercadoPagoProvider(a)._is_test_account() is True
    assert MercadoPagoProvider(b)._is_test_account() is False
    assert calls == ['Bearer fake-a', 'Bearer fake-b']


def test_checkout_rejects_rotation_during_provider_call(world, freeze, configured, monkeypatch):
    from conftest import at, login, make_user, reserve
    from app.services import payment_providers
    freeze(at(2, 8))
    player = login(make_user('card477_player'))
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('payments_live', %s)", (Jsonb(True),))
        payment_config.store_credentials(conn, environment='live', access_token='fake-before', webhook_secret='fake-hook', updated_by=None)
    def rotate(self, *args):
        assert self.access_token == 'fake-before'
        with tx() as conn:
            from app.services import maintenance
            maintenance.lock(conn)
            payment_config.store_credentials(conn, environment='live', access_token='fake-after', webhook_secret=None, updated_by=None)
        return {'preference_id': 'fake-pref', 'checkout_url': 'https://example.test/checkout'}
    monkeypatch.setattr(payment_providers.MercadoPagoProvider, 'create_checkout', rotate)
    response = player.post(f'/reservations/{rid}/checkout', json={'method':'pix'})
    assert response.status_code == 409 and response.json()['code'] == 'checkout_changed'
    with tx() as conn:
        row = one(conn, 'select checkout_url from payments where reservation_id=%s', (rid,))
        assert row['checkout_url'] is None


def test_test_account_cannot_create_live_checkout(configured, monkeypatch):
    from app.core.errors import AppError
    cfg = payment_config.EffectivePaymentConfig('live', 'fake-test', '', 'tela', 'nenhuma')
    provider = MercadoPagoProvider(cfg)
    provider.live_authorized = True
    monkeypatch.setattr('app.services.payment_providers.httpx.get', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {'tags': ['test_user']}))
    with pytest.raises(AppError) as error:
        provider.create_checkout({}, {}, '', 'pix')
    assert error.value.code == 'mp_test_account'


def test_live_switch_rechecked_after_token_validation(configured, monkeypatch):
    api, user = admin_api('card477_live_race')
    def validate(*args, **kwargs):
        from app.services import maintenance
        with tx() as conn:
            maintenance.lock(conn)
            conn.execute("insert into global_settings(key,value) values ('payments_live', %s) on conflict (key) do update set value=excluded.value", (Jsonb(True),))
        return SimpleNamespace(status_code=200, json=lambda: {'tags': ['test_user']})
    monkeypatch.setattr('app.routers.admin.httpx.get', validate)
    body = {'environment':'test', 'access_token':'fake-test-race', 'totp_code':next_code(user), 'reason':'Troca autorizada'}
    response = api.put('/admin/settings/payment-account', json=body)
    assert response.status_code == 409
    with tx() as conn:
        row = one(conn, 'select mp_access_token_enc from payment_provider_config where id=1')
        assert row['mp_access_token_enc'] is None


def test_put_validations_and_live_activation_from_screen_credentials(configured, monkeypatch):
    api, user = admin_api('card477_val')
    monkeypatch.setattr('app.routers.admin.httpx.get', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {'tags': ['normal']}))
    # Motivo contendo segredo é recusado antes mesmo de gastar TOTP.
    secret_reason = {'environment': 'live', 'access_token': 'fake-live-tok', 'webhook_secret': 'fake-wh',
                     'totp_code': '123456', 'reason': 'Troca usando fake-live-tok'}
    assert api.put('/admin/settings/payment-account', json=secret_reason).status_code == 422
    # Ambiente divergente (conta real declarada como test).
    mismatch = {'environment': 'test', 'access_token': 'fake-live-tok', 'totp_code': next_code(user), 'reason': 'Troca autorizada'}
    res = api.put('/admin/settings/payment-account', json=mismatch)
    assert res.status_code == 422 and res.json()['code'] == 'mp_environment_mismatch'
    # Prefixo TEST- nunca é aceito em live mesmo sem tag test_user.
    test_prefix = {'environment': 'live', 'access_token': 'TEST-fake-prefix', 'totp_code': next_code(user), 'reason': 'Troca autorizada'}
    res = api.put('/admin/settings/payment-account', json=test_prefix)
    assert res.status_code == 422 and res.json()['code'] == 'mp_environment_mismatch'
    # Token inválido no Mercado Pago.
    monkeypatch.setattr('app.routers.admin.httpx.get', lambda *a, **kw: SimpleNamespace(status_code=401, json=lambda: {'message': 'unauthorized'}))
    bad_tok = {'environment': 'live', 'access_token': 'fake-bad', 'totp_code': next_code(user), 'reason': 'Troca autorizada'}
    res = api.put('/admin/settings/payment-account', json=bad_tok)
    assert res.status_code == 422 and res.json()['code'] == 'mp_token_invalid'
    # Grava credencial live pela tela enquanto .env continua em test; depois liga payments_live.
    monkeypatch.setattr('app.routers.admin.httpx.get', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {'tags': ['normal']}))
    good = {'environment': 'live', 'access_token': 'fake-live-tok', 'webhook_secret': 'fake-live-wh',
            'totp_code': next_code(user), 'reason': 'Ativar conta real pela tela'}
    assert api.put('/admin/settings/payment-account', json=good).status_code == 200
    assert api.put('/admin/settings/payments_live', json={'value': True, 'reason': 'Liberação real autorizada'}).status_code == 200
    # Sem chave mestra -> 503.
    monkeypatch.setattr(settings, 'payment_secrets_keys', '')
    missing_key = {'environment': 'live', 'access_token': 'fake-live-2', 'totp_code': '123456', 'reason': 'Troca sem chave mestra'}
    res = api.put('/admin/settings/payment-account', json=missing_key)
    assert res.status_code == 503 and res.json()['code'] == 'payment_master_key_missing'


def test_master_key_loss_fails_closed_on_get_and_recovers_on_full_put(configured, monkeypatch):
    api, user = admin_api('card477_recover')
    monkeypatch.setattr('app.routers.admin.httpx.get', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {'tags': ['test_user']}))
    first = {'environment': 'test', 'access_token': 'fake-v1-tok', 'webhook_secret': 'fake-v1-wh',
             'totp_code': next_code(user), 'reason': 'Cadastro inicial'}
    assert api.put('/admin/settings/payment-account', json=first).status_code == 200
    # Simula perda da chave v1 e instalação de v2 nova.
    monkeypatch.setattr(settings, 'payment_secrets_keys', json.dumps({'v2': base64.b64encode(b'y' * 32).decode()}))
    monkeypatch.setattr(settings, 'payment_secrets_key_version', 'v2')
    view = api.get('/admin/settings/payment-account')
    assert view.status_code == 503 and view.json()['code'] == 'payment_config_unavailable'
    # Recadastro informando novo token e novo segredo de webhook recupera sob v2.
    recover = {'environment': 'test', 'access_token': 'fake-v2-tok', 'webhook_secret': 'fake-v2-wh',
               'totp_code': next_code(user), 'reason': 'Recadastro após troca da chave mestra'}
    assert api.put('/admin/settings/payment-account', json=recover).status_code == 200
    view = api.get('/admin/settings/payment-account')
    assert view.status_code == 200 and view.json()['token_source'] == 'tela' and view.json()['webhook_source'] == 'tela'
    assert view.json()['updated_at'] is not None


def test_webhook_uses_resolver_snapshot_and_rejects_midflight_rotation(world, freeze, configured, monkeypatch):
    import hashlib
    import hmac
    import time as stdtime
    from conftest import Api, at, login, make_user, reserve
    from app.services import maintenance
    from app.services.payment_providers import ProviderPayment

    freeze(at(2, 8))
    player = login(make_user('card477_wh_player'))
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('payments_live', %s)", (Jsonb(True),))
        payment_config.store_credentials(conn, environment='live', access_token='fake-tok-1', webhook_secret='screen-wh-1', updated_by=None)
    monkeypatch.setattr(MercadoPagoProvider, 'create_checkout',
                        lambda self, *a: {'preference_id': 'pref-1', 'checkout_url': 'https://example.test/p1'})
    checkout = player.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert checkout.status_code == 200, checkout.text
    pid = checkout.json()['payment_id']
    with tx() as conn:
        amount = one(conn, 'select amount_cents from payments where id=%s', (pid,))['amount_cents']

    def sign(secret, data_id, req_id):
        ts = int(stdtime.time())
        manifest = f'id:{data_id};request-id:{req_id};ts:{ts};'
        sig = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        return f'ts={ts},v1={sig}'

    client = Api()
    # Assinatura com o segredo do .env é recusada quando há segredo salvo pela tela.
    res = client.post('/webhooks/mercadopago?data.id=mp1&type=payment',
                      json={'type': 'payment', 'data': {'id': 'mp1'}},
                      headers={'x-signature': sign('env-hook', 'mp1', 'req-1'), 'x-request-id': 'req-1'})
    assert res.status_code == 401

    # Rotação durante get_payment força 503 retry_later e não confirma o pagamento.
    def rotate_during_get(self, data_id):
        assert self.access_token == 'fake-tok-1'
        with tx() as conn:
            maintenance.lock(conn)
            payment_config.store_credentials(conn, environment='live', access_token='fake-tok-2', webhook_secret='screen-wh-2', updated_by=None)
        return ProviderPayment('mp1', 'approved', 'accredited', pid, amount, 'pix', at(2, 8))

    monkeypatch.setattr(MercadoPagoProvider, 'get_payment', rotate_during_get)
    res = client.post('/webhooks/mercadopago?data.id=mp1&type=payment',
                      json={'type': 'payment', 'data': {'id': 'mp1'}},
                      headers={'x-signature': sign('screen-wh-1', 'mp1', 'req-2'), 'x-request-id': 'req-2'})
    assert res.status_code == 503 and res.json()['code'] == 'retry_later'
    with tx() as conn:
        assert one(conn, 'select status from payments where id=%s', (pid,))['status'] == 'pending'

    # Reenvio assinado com o novo segredo conclui com o novo token.
    def ok_get(self, data_id):
        assert self.access_token == 'fake-tok-2'
        return ProviderPayment('mp1', 'approved', 'accredited', pid, amount, 'pix', at(2, 8))

    monkeypatch.setattr(MercadoPagoProvider, 'get_payment', ok_get)
    res = client.post('/webhooks/mercadopago?data.id=mp1&type=payment',
                      json={'type': 'payment', 'data': {'id': 'mp1'}},
                      headers={'x-signature': sign('screen-wh-2', 'mp1', 'req-2'), 'x-request-id': 'req-2'})
    assert res.status_code == 200 and res.json()['status'] == 'approved'


def test_refund_blocks_environment_mismatch_and_test_prefix_blocked_in_live(world, freeze, configured, monkeypatch):
    from app.core.db import insert
    from app.core.errors import AppError
    from app.services import payments
    from conftest import at, login, make_user, reserve

    # Prefixo TEST- é recusado em live antes de qualquer HTTP.
    cfg = payment_config.EffectivePaymentConfig('live', 'TEST-fake-token', '', 'tela', 'nenhuma')
    provider = MercadoPagoProvider(cfg)
    provider.live_authorized = True
    called = []
    monkeypatch.setattr('app.services.payment_providers.httpx.get', lambda *a, **kw: called.append('get'))
    monkeypatch.setattr('app.services.payment_providers.httpx.post', lambda *a, **kw: called.append('post'))
    with pytest.raises(AppError) as err:
        provider.create_checkout({}, {}, '', 'pix')
    assert err.value.code == 'mp_test_account' and called == []

    # Estorno de pagamento live não é enviado quando configuração ativa está em test.
    freeze(at(2, 8))
    player = login(make_user('card477_ref_player'))
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    with tx() as conn:
        uid = one(conn, 'select user_id from reservations where id=%s', (rid,))['user_id']
        pay_row = insert(conn, 'payments', {'reservation_id': rid, 'user_id': uid, 'provider': 'mercadopago',
                                            'provider_environment': 'live', 'method': 'pix', 'status': 'approved',
                                            'amount_cents': 1000, 'idempotency_key': f'ref-{rid}'})
        rf = insert(conn, 'refunds', {'payment_id': pay_row['id'], 'reservation_id': rid, 'amount_cents': 1000,
                                      'reason': 'Teste divergência', 'status': 'requested'})
        payment_config.store_credentials(conn, environment='test', access_token='fake-test-tok', webhook_secret=None, updated_by=None)
    refund_calls = []
    monkeypatch.setattr(MercadoPagoProvider, 'refund', lambda self, *a: refund_calls.append(a))
    assert payments._dispatch_refund(rf['id']) is False
    assert refund_calls == []
    with tx() as conn:
        row = one(conn, 'select status, error from refunds where id=%s', (rf['id'],))
        assert row['status'] == 'processing' and row['error']
