import pytest
from datetime import datetime, timezone

from app.config import settings
from app.core.errors import AppError
from app.services.payment_providers import MercadoPagoProvider
from app.services import payment_providers


@pytest.mark.parametrize('mode,value,valid', [
    ('test', False, True), ('live', True, True),
    ('test', True, False), ('live', False, False),
    ('test', None, False), ('invalid', False, False), ('test', 0, False),
])
def test_environment_requires_explicit_matching_boolean(monkeypatch, mode, value, valid):
    monkeypatch.setattr(settings, 'mp_env', mode)
    if valid:
        MercadoPagoProvider()._check_mode({'live_mode': value})
    else:
        with pytest.raises(AppError):
            MercadoPagoProvider()._check_mode({'live_mode': value})


def test_live_checkout_is_disabled_before_feature_gate(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'live')
    with pytest.raises(AppError) as error:
        MercadoPagoProvider().create_checkout({}, {}, '', 'pix')
    assert error.value.code == 'mp_live_disabled'


def test_search_requires_matching_reference_and_environment(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    class Response:
        status_code = 200
        def json(self):
            return {'results': [{'id': 1, 'external_reference': 'other', 'live_mode': False}], 'paging': {'total': 1}}
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *args, **kwargs: Response())
    with pytest.raises(AppError):
        MercadoPagoProvider().search_payment_ids('expected')


def test_search_reads_all_pages(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    class Response:
        status_code = 200
        def __init__(self, offset): self.offset = offset
        def json(self):
            return {'results': [{'id': self.offset + 1, 'external_reference': 'ref', 'live_mode': False}], 'paging': {'total': 2}}
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **kw: Response(kw['params']['offset']))
    assert MercadoPagoProvider().search_payment_ids('ref') == ['1', '2']


def test_preference_without_live_mode_uses_documented_init_point(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    class Response:
        status_code = 201
        def json(self): return {'id': 'pref', 'init_point': 'https://example.invalid/checkout'}
    class SearchResponse:
        status_code = 200
        def json(self): return {'elements': [{'id': 'pref', 'external_reference': 'p', 'live_mode': False}]}
    monkeypatch.setattr(payment_providers.httpx, 'post', lambda *a, **kw: Response())
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **kw: SearchResponse())
    result = MercadoPagoProvider().create_checkout(
        {'id': 'p', 'amount_cents': 100, 'expires_at': datetime.now(timezone.utc), 'idempotency_key': 'i'},
        {'id': 'r', 'minutes': 10}, 'Jogo', 'pix')
    assert result['checkout_url'] == 'https://example.invalid/checkout'


@pytest.mark.parametrize('elements', [[], [{'id': 'pref', 'external_reference': 'p', 'live_mode': True}],
                                      [{'id': 'pref', 'external_reference': 'p'}]])
def test_unverified_preference_environment_is_rejected(monkeypatch, elements):
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    class Response:
        status_code = 200
        def json(self): return {'elements': elements}
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **kw: Response())
    with pytest.raises(AppError):
        MercadoPagoProvider()._verify_preference_mode('pref', 'p')


def test_search_caps_number_of_attempts(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    class Response:
        status_code = 200
        def json(self):
            return {'results': [{'id': 1, 'external_reference': 'ref', 'live_mode': False}], 'paging': {'total': 6}}
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **kw: Response())
    with pytest.raises(AppError) as error:
        MercadoPagoProvider().search_payment_ids('ref')
    assert error.value.code == 'mp_search_too_large'


def test_account_money_is_accepted_without_being_reclassified_as_pix(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    class Response:
        status_code = 200
        def json(self):
            return {'id': 42, 'status': 'approved', 'external_reference': 'p', 'transaction_amount': 10,
                    'payment_type_id': 'account_money', 'live_mode': False}
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **kw: Response())
    payment = MercadoPagoProvider().get_payment('42')
    assert payment.status == 'approved' and payment.method == 'unknown' and payment.amount_cents == 1000
