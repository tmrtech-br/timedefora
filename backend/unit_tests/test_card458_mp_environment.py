import pytest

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
