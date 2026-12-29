"""Card 597: estado do Stripe de teste na tela de Parâmetros, sem expor valores."""
import json

from app.config import settings
from conftest import admin_api, make_user
from test_card597_stripe import WHSEC, stripe  # noqa: F401 (fixture)


def test_mostra_so_sim_nao_nomes_e_id_mascarado(stripe, monkeypatch):  # noqa: F811
    listed = make_user('lista_597')
    monkeypatch.setattr(settings, 'stripe_test_user_ids', (str(listed['id']),))
    monkeypatch.setattr('app.services.stripe_provider.StripeProvider.request', lambda *a, **k: {'data': [
        {'id': 'we_velho', 'url': 'https://outro/aviso', 'status': 'enabled'},
        {'id': 'we_1234567890abcd', 'url': 'https://api/webhooks/stripe', 'status': 'enabled'}]})
    admin, _ = admin_api('chefe_597p')
    r = admin.get('/admin/settings/stripe-status')
    assert r.json() == {'secret_key': True, 'webhook_secret': True, 'test_users': ['lista_597'],
                        'webhook_lookup': 'found', 'webhook_id': 'we_…abcd'}
    dumped = json.dumps(r.json())
    assert 'sk_test' not in dumped and WHSEC not in dumped and 'we_1234567890' not in dumped


def test_sem_chave_nao_consulta_o_stripe(monkeypatch):
    monkeypatch.setattr(settings, 'stripe_secret_key', '')
    monkeypatch.setattr(settings, 'stripe_webhook_secret', '')
    monkeypatch.setattr(settings, 'stripe_test_user_ids', ())
    admin, _ = admin_api('chefe_597q')
    assert admin.get('/admin/settings/stripe-status').json() == {
        'secret_key': False, 'webhook_secret': False, 'test_users': [], 'webhook_lookup': 'unavailable', 'webhook_id': None}


def test_operador_nao_ve():
    operator, _ = admin_api('operador_597p', role='operator')
    assert operator.get('/admin/settings/stripe-status').status_code == 403
