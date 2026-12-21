from contextlib import nullcontext
from types import SimpleNamespace

from app.routers import admin
from app.services.payment_config import EffectivePaymentConfig


def test_payment_account_masks_and_never_returns_secrets(monkeypatch):
    monkeypatch.setattr(admin.settings, 'mp_access_token', 'secret-token')
    monkeypatch.setattr(admin.settings, 'mp_webhook_secret', 'secret-signature')
    monkeypatch.setattr(admin.settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(admin.settings, 'mp_env', 'test')
    monkeypatch.setattr(admin, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(admin.payment_config, 'get_effective_mp_config',
                        lambda conn: EffectivePaymentConfig('test', 'secret-token', 'secret-signature', 'env', 'env'))
    monkeypatch.setattr(admin, 'get_settings', lambda conn: {'payments_live': False})
    monkeypatch.setattr(admin, 'one', lambda *args: {'received_at': None, 'updated_at': None})
    monkeypatch.setattr(admin.httpx, 'get', lambda *args, **kwargs: SimpleNamespace(status_code=200, json=lambda: {'nickname': 'Loja', 'email': 'pessoa@exemplo.com', 'access_token': 'secret-token'}))
    result = admin.payment_account(None)
    assert result['account'] == {'nickname': 'Loja', 'email_masked': 'p•••@•••'}
    assert result['token_configured'] and result['webhook_secret_configured']
    assert 'secret-token' not in str(result) and 'secret-signature' not in str(result)
    assert 'pessoa@exemplo.com' not in str(result)
    assert result['payments_live'] is False


def test_payment_account_unavailable_on_provider_error(monkeypatch):
    monkeypatch.setattr(admin.settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(admin.settings, 'mp_access_token', 'fake')
    monkeypatch.setattr(admin, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(admin.payment_config, 'get_effective_mp_config',
                        lambda conn: EffectivePaymentConfig('test', 'fake', '', 'env', 'nenhuma'))
    monkeypatch.setattr(admin, 'get_settings', lambda conn: {})
    monkeypatch.setattr(admin, 'one', lambda *args: {'received_at': None, 'updated_at': None})
    def fail(*args, **kwargs):
        raise admin.httpx.ConnectError('unavailable')
    monkeypatch.setattr(admin.httpx, 'get', fail)
    assert admin.payment_account(None)['account'] is None


def test_payment_account_endpoint_requires_admin():
    routes = [route for route in admin.router.routes if route.path == '/admin/settings/payment-account']
    assert len(routes) == 2
    assert all(route.dependant.dependencies[0].call is admin.ADMIN for route in routes)
