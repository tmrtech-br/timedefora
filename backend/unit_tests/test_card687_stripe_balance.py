"""Card 687: testes unitários do saldo Stripe (teste) na Visão geral — sem Stripe real e sem Postgres."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.core import timeutil
from app.core.deps import Principal, authorize_staff
from app.core.errors import AppError
from app.routers import admin
from app.services import stripe_balance, stripe_provider


def _principal(*roles: str, mfa: bool = True, permissions: dict | None = None) -> Principal:
    return Principal(
        user_id='u-1',
        session_id='s-1',
        username='staff',
        full_name='Staff',
        email='staff@example.invalid',
        status='active',
        email_verified=True,
        roles=set(roles),
        mfa_enabled=mfa,
        mfa_verified=mfa,
        permissions=permissions or {},
    )


@pytest.fixture(autouse=True)
def _clean_balance_cache(monkeypatch):
    stripe_balance.clear_cache()
    monkeypatch.setattr(stripe_provider.settings, 'stripe_secret_key', 'sk_test_card687_secret_token')
    yield
    stripe_balance.clear_cache()


def test_route_is_get_only_and_requires_superadmin():
    routes = [r for r in admin.router.routes if getattr(r, 'path', None) == '/admin/stripe-balance']
    assert len(routes) == 1
    route = routes[0]
    assert route.methods == {'GET'}
    assert route.dependant.dependencies[0].call is admin.SUPER

    for roles in (('client',), ('owner',), ('operator',), ('admin',)):
        p = _principal(*roles, permissions={'menu:financeiro': True, 'level:admin': True})
        with pytest.raises(AppError) as exc:
            authorize_staff(p, 'superadmin', 'GET', '/admin/stripe-balance')
        assert exc.value.status == 403

    super_p = _principal('superadmin', mfa=True)
    assert authorize_staff(super_p, 'superadmin', 'GET', '/admin/stripe-balance') is super_p


def test_brl_parsing_with_and_without_connect_reserved(monkeypatch):
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(timeutil, 'now', lambda: now)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                'object': 'balance',
                'livemode': False,
                'available': [
                    {'amount': 12540, 'currency': 'brl'},
                    {'amount': 460, 'currency': 'BRL'},
                    {'amount': 9999, 'currency': 'usd'},
                ],
                'pending': [
                    {'amount': 3400, 'currency': 'brl'},
                    {'amount': 500, 'currency': 'eur'},
                ],
                'connect_reserved': [
                    {'amount': 1500, 'currency': 'brl'},
                    {'amount': 200, 'currency': 'usd'},
                ],
            },
        )

    monkeypatch.setattr(stripe_provider.httpx, 'request', fake_request)
    res = stripe_balance.get_balance(payments_live=False)
    assert len(calls) == 1
    assert calls[0][0] == 'GET' and calls[0][1] == 'https://api.stripe.com/v1/balance'
    assert res['status'] == 'ok'
    assert res['mode'] == 'test'
    assert res['payments_live'] is False
    assert res['currency'] == 'BRL'
    assert res['available_cents'] == 13000
    assert res['pending_cents'] == 3400
    assert res['connect_reserved_cents'] == 1500
    assert res['cached'] is False
    assert 'sk_test_card687_secret_token' not in str(res)

    # Sem connect_reserved na resposta: campo vem None (omitido na tela).
    stripe_balance.clear_cache()
    monkeypatch.setattr(
        stripe_provider.httpx,
        'request',
        lambda *a, **kw: SimpleNamespace(
            status_code=200,
            json=lambda: {
                'object': 'balance',
                'livemode': False,
                'available': [{'amount': -250, 'currency': 'brl'}],
                'pending': [],
            },
        ),
    )
    res2 = stripe_balance.get_balance(payments_live=False)
    assert res2['status'] == 'ok'
    assert res2['available_cents'] == -250
    assert res2['pending_cents'] == 0
    assert res2['connect_reserved_cents'] is None


def test_cache_60_seconds_avoids_repeated_stripe_calls(monkeypatch):
    clock = [datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(timeutil, 'now', lambda: clock[0])
    calls = [0]

    def fake_request(*args, **kwargs):
        calls[0] += 1
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                'object': 'balance',
                'livemode': False,
                'available': [{'amount': calls[0] * 1000, 'currency': 'brl'}],
                'pending': [{'amount': 500, 'currency': 'brl'}],
            },
        )

    monkeypatch.setattr(stripe_provider.httpx, 'request', fake_request)

    first = stripe_balance.get_balance(payments_live=False)
    assert first['available_cents'] == 1000 and first['cached'] is False and calls[0] == 1

    clock[0] += timedelta(seconds=30)
    second = stripe_balance.get_balance(payments_live=False)
    assert second['available_cents'] == 1000 and second['cached'] is True and calls[0] == 1

    clock[0] += timedelta(seconds=29)
    third = stripe_balance.get_balance(payments_live=True)
    assert third['available_cents'] == 1000 and third['cached'] is True and third['payments_live'] is True
    assert third['mode'] == 'test' and calls[0] == 1

    clock[0] += timedelta(seconds=1)
    fourth = stripe_balance.get_balance(payments_live=False)
    assert fourth['available_cents'] == 2000 and fourth['cached'] is False and calls[0] == 2


@pytest.mark.parametrize('key', ['', '   ', 'sk_live_never_allowed'])
def test_missing_or_live_key_returns_unavailable_without_http_call(monkeypatch, key):
    monkeypatch.setattr(stripe_provider.settings, 'stripe_secret_key', key)

    def must_not_call(*args, **kwargs):
        raise AssertionError('Stripe HTTP não pode ser chamado sem chave de teste válida')

    monkeypatch.setattr(stripe_provider.httpx, 'request', must_not_call)
    res = stripe_balance.get_balance(payments_live=False)
    assert res['status'] == 'unavailable'
    assert res['available_cents'] is None
    assert res['pending_cents'] is None
    assert res['connect_reserved_cents'] is None
    assert res['mode'] == 'test'
    assert 'sk_live' not in str(res)


def test_timeout_http_error_and_livemode_fail_safely_without_secrets(monkeypatch):
    clock = [datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(timeutil, 'now', lambda: clock[0])

    # 1) Timeout (também fica em cache por 60 s para não martelar o Stripe)
    calls = [0]

    def timeout_request(*args, **kwargs):
        calls[0] += 1
        raise httpx.ReadTimeout('timeout segredo sk_test_card687_secret_token')

    monkeypatch.setattr(stripe_provider.httpx, 'request', timeout_request)
    r1 = stripe_balance.get_balance(payments_live=False)
    r2 = stripe_balance.get_balance(payments_live=False)
    assert r1['status'] == 'unavailable' and r1['cached'] is False
    assert r2['status'] == 'unavailable' and r2['cached'] is True
    assert calls[0] == 1
    assert 'sk_test_card687_secret_token' not in str(r1)
    assert 'timeout' not in str(r1).lower()

    # 2) HTTP 500 do Stripe
    stripe_balance.clear_cache()
    monkeypatch.setattr(
        stripe_provider.httpx,
        'request',
        lambda *a, **kw: SimpleNamespace(status_code=500, json=lambda: {'error': {'message': 'boom'}}),
    )
    r3 = stripe_balance.get_balance(payments_live=False)
    assert r3['status'] == 'unavailable' and 'boom' not in str(r3)

    # 3) Resposta livemode=True é recusada
    stripe_balance.clear_cache()
    monkeypatch.setattr(
        stripe_provider.httpx,
        'request',
        lambda *a, **kw: SimpleNamespace(
            status_code=200,
            json=lambda: {
                'object': 'balance',
                'livemode': True,
                'available': [{'amount': 99999, 'currency': 'brl'}],
                'pending': [{'amount': 0, 'currency': 'brl'}],
            },
        ),
    )
    r4 = stripe_balance.get_balance(payments_live=False)
    assert r4['status'] == 'unavailable' and r4['available_cents'] is None

    # 4) Valor booleano em amount é recusado como inválido
    stripe_balance.clear_cache()
    monkeypatch.setattr(
        stripe_provider.httpx,
        'request',
        lambda *a, **kw: SimpleNamespace(
            status_code=200,
            json=lambda: {
                'object': 'balance',
                'livemode': False,
                'available': [{'amount': True, 'currency': 'brl'}],
                'pending': [],
            },
        ),
    )
    r5 = stripe_balance.get_balance(payments_live=False)
    assert r5['status'] == 'unavailable'


def test_router_passes_payments_live_setting(monkeypatch):
    monkeypatch.setattr(admin, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(admin, 'get_settings', lambda conn: {'payments_live': False})
    monkeypatch.setattr(
        stripe_provider.httpx,
        'request',
        lambda *a, **kw: SimpleNamespace(
            status_code=200,
            json=lambda: {
                'object': 'balance',
                'livemode': False,
                'available': [{'amount': 5000, 'currency': 'brl'}],
                'pending': [{'amount': 1200, 'currency': 'brl'}],
                'connect_reserved': [{'amount': 0, 'currency': 'brl'}],
            },
        ),
    )
    out = admin.stripe_balance_status(_principal('superadmin'))
    assert out['status'] == 'ok'
    assert out['payments_live'] is False
    assert out['mode'] == 'test'
    assert out['available_cents'] == 5000
    assert out['pending_cents'] == 1200
    assert out['connect_reserved_cents'] == 0
    assert isinstance(out['checked_at'], str)


def test_lock_timeout_and_safe_diagnostic_logs(monkeypatch, caplog):
    monkeypatch.setattr(stripe_balance, 'LOCK_WAIT_SECONDS', 0.01)

    # 1) Se outra chamada já estiver consultando o Stripe, falha com timeout de trava sem bloquear nem chamar HTTP.
    def must_not_call(*args, **kwargs):
        raise AssertionError('Não deveria chamar HTTP quando a trava está ocupada')

    monkeypatch.setattr(stripe_provider.httpx, 'request', must_not_call)
    assert stripe_balance._fetch_lock.acquire(blocking=False)
    try:
        with caplog.at_level('WARNING', logger=stripe_balance.log.name):
            busy = stripe_balance.get_balance(payments_live=False)
    finally:
        stripe_balance._fetch_lock.release()
    assert busy['status'] == 'unavailable'
    assert any('motivo=lock_timeout' in rec.getMessage() for rec in caplog.records)

    # 2) HTTP 403 (chave restrita sem permissão de saldo) registra código e status HTTP sem vazar mensagem/segredo.
    caplog.clear()
    stripe_balance.clear_cache()
    monkeypatch.setattr(
        stripe_provider.httpx,
        'request',
        lambda *a, **kw: SimpleNamespace(
            status_code=403,
            json=lambda: {'error': {'message': 'secret_raw_error sk_test_card687_secret_token'}},
        ),
    )
    with caplog.at_level('WARNING', logger=stripe_balance.log.name):
        r403 = stripe_balance.get_balance(payments_live=False)
    assert r403['status'] == 'unavailable'
    joined_403 = '\n'.join(rec.getMessage() for rec in caplog.records)
    assert 'motivo=stripe_error' in joined_403 and 'http=403' in joined_403
    assert 'secret_raw_error' not in joined_403 and 'sk_test_card687_secret_token' not in joined_403

    # 3) Erro inesperado registra apenas tipo da exceção, nunca a mensagem.
    caplog.clear()
    stripe_balance.clear_cache()

    def unexpected_fail(*args, **kwargs):
        raise RuntimeError('payload_sensivel_nunca_logar')

    monkeypatch.setattr(stripe_provider.httpx, 'request', unexpected_fail)
    with caplog.at_level('WARNING', logger=stripe_balance.log.name):
        r_err = stripe_balance.get_balance(payments_live=False)
    assert r_err['status'] == 'unavailable'
    joined_err = '\n'.join(rec.getMessage() for rec in caplog.records)
    assert 'motivo=unexpected' in joined_err and 'tipo=RuntimeError' in joined_err
    assert 'payload_sensivel_nunca_logar' not in joined_err
