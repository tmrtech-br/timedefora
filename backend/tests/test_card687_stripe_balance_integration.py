"""Card 687: integração HTTP de /admin/stripe-balance (somente superadmin, cache 60s, sem Stripe real)."""
from types import SimpleNamespace

from app.services import stripe_balance, stripe_provider
from conftest import admin_api, client, login, make_user


def test_stripe_balance_restrito_a_superadmin_e_com_cache(world, monkeypatch):
    stripe_balance.clear_cache()
    monkeypatch.setattr(stripe_provider.settings, 'stripe_secret_key', 'sk_test_integracao_687')
    calls = [0]

    def fake_request(method, url, **kwargs):
        calls[0] += 1
        assert method == 'GET' and url == 'https://api.stripe.com/v1/balance'
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                'object': 'balance',
                'livemode': False,
                'available': [{'amount': 42000, 'currency': 'brl'}],
                'pending': [{'amount': 8500, 'currency': 'brl'}],
                'connect_reserved': [{'amount': 3000, 'currency': 'brl'}],
            },
        )

    monkeypatch.setattr(stripe_provider.httpx, 'request', fake_request)

    assert client().get('/admin/stripe-balance').status_code == 401
    player = login(make_user('jogador_687'))
    assert player.get('/admin/stripe-balance').status_code == 403
    operator, _ = admin_api(username='operador_687', role='operator')
    assert operator.get('/admin/stripe-balance').status_code == 403
    regular_admin, _ = admin_api(username='admin_687', role='admin')
    assert regular_admin.get('/admin/stripe-balance').status_code == 403
    assert calls[0] == 0

    super_admin, _ = admin_api(username='super_687', role='superadmin')
    r1 = super_admin.get('/admin/stripe-balance')
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1['status'] == 'ok'
    assert body1['mode'] == 'test'
    assert body1['payments_live'] is False
    assert body1['currency'] == 'BRL'
    assert body1['available_cents'] == 42000
    assert body1['pending_cents'] == 8500
    assert body1['connect_reserved_cents'] == 3000
    assert body1['cached'] is False
    assert 'sk_test_integracao_687' not in r1.text

    r2 = super_admin.get('/admin/stripe-balance')
    assert r2.status_code == 200
    assert r2.json()['cached'] is True
    assert calls[0] == 1

    # Visão geral não mistura saldo Stripe de teste com receita real.
    ov = super_admin.get('/admin/overview?view=real').json()
    assert 'stripe_balance' not in ov
    assert ov['kpis']['revenue_month'] == 0
    assert ov['kpis']['revenue_today'] == 0
    stripe_balance.clear_cache()
