"""MEL-0012B: respostas do gateway nunca presumem sucesso financeiro."""
import httpx
import pytest

from app.core.errors import AppError
from app.services.payment_providers import MercadoPagoProvider


@pytest.mark.parametrize('body', [{}, {'id': None, 'status': 'approved'},
    {'id': '', 'status': 'approved'}, {'id': 1}, {'id': 1, 'status': 'pending'},
    {'id': 1, 'status': 'rejected'}, [], 'invalid-json'])
def test_uncertain_response_is_not_success(monkeypatch, body):
    provider = MercadoPagoProvider()
    monkeypatch.setattr(provider, '_headers', lambda key: {})
    response = (httpx.Response(201, text='{') if body == 'invalid-json'
                else httpx.Response(201, json=body))
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: response)
    with pytest.raises(AppError) as error:
        provider.refund('payment', 100, 'refund-stable')
    assert error.value.code == 'mp_refund_unknown'


def test_approved_response_keeps_idempotency_key(monkeypatch):
    provider = MercadoPagoProvider()
    monkeypatch.setattr(provider, '_headers', lambda key: {'X-Idempotency-Key': key})
    keys = []

    def post(*args, **kwargs):
        keys.append(kwargs['headers']['X-Idempotency-Key'])
        return httpx.Response(201, json={'id': 123, 'status': 'approved'})

    monkeypatch.setattr(httpx, 'post', post)
    assert provider.refund('payment', 100, 'refund-stable') == '123'
    assert provider.refund('payment', 100, 'refund-stable') == '123'
    assert keys == ['refund-stable', 'refund-stable']


@pytest.mark.parametrize('amount', [1.01, '1.001', None, True, 'invalid', 'NaN', 'Infinity', '1e9999999', -1])
def test_mismatched_or_invalid_amount_is_uncertain(monkeypatch, amount):
    provider = MercadoPagoProvider()
    monkeypatch.setattr(provider, '_headers', lambda key: {})
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: httpx.Response(201,
        json={'id': 123, 'status': 'approved', 'amount': amount}))
    with pytest.raises(AppError) as error:
        provider.refund('payment', 100, 'refund-stable')
    assert error.value.code == 'mp_refund_unknown'


@pytest.mark.parametrize('amount', [1, 1.0, '1.00'])
def test_matching_amount_is_accepted(monkeypatch, amount):
    provider = MercadoPagoProvider()
    monkeypatch.setattr(provider, '_headers', lambda key: {})
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: httpx.Response(201,
        json={'id': 123, 'status': 'approved', 'amount': amount}))
    assert provider.refund('payment', 100, 'refund-stable') == '123'
