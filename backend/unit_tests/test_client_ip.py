"""Testes unitários para resolução de IP do cliente com proxies confiáveis (BUG-0043)."""
import asyncio
import hashlib
import hmac
import time
from contextlib import contextmanager

import pytest
from fastapi import Response
from starlette.requests import Request

from app.config import Settings, settings
from app.core import db, security
from app.core.context import actor_id_var, actor_ip_var, request_id_var
from app.core.deps import client_ip
from app.core.errors import AppError
from app.main import security_middleware
from app.routers import auth as auth_router
from app.routers import play as play_router
from app.routers import catalog
from app.services import auth as auth_svc


@pytest.fixture(autouse=True)
def disable_signed_ip_by_default(monkeypatch):
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', '', raising=False)
    monkeypatch.setattr(settings, 'tdf_client_ip_secret_prev', '', raising=False)


def _signed_headers(ip='198.51.100.11', ts=None, secret='fixture-only-key'):
    ts = str(int(time.time()) if ts is None else ts)
    return {'x-tdf-client-ip': ip, 'x-tdf-client-ts': ts,
            'x-tdf-client-sig': hmac.new(secret.encode(), f'{ip}|{ts}'.encode(), hashlib.sha256).hexdigest()}


@pytest.mark.parametrize('ip', ['198.51.100.11', '203.0.113.22', '2001:db8::1'])
def test_signed_ip_overrides_tunnel_peer(monkeypatch, ip):
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', 'fixture-only-key')
    monkeypatch.setattr(settings, 'trusted_proxy_ips', [])
    assert client_ip(_make_request('127.0.0.1', _signed_headers(ip))) == ip


@pytest.mark.parametrize('kind', ['unsigned', 'invalid', 'expired', 'future', 'bad_ip', 'scoped_ip', 'bad_ts', 'duplicate', 'unicode_sig'])
def test_bad_signed_ip_falls_back(monkeypatch, kind):
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', 'fixture-only-key')
    monkeypatch.setattr(settings, 'trusted_proxy_ips', [])
    headers = _signed_headers()
    if kind == 'unsigned': headers.pop('x-tdf-client-sig')
    if kind == 'invalid': headers['x-tdf-client-sig'] = '0' * 64
    if kind == 'expired': headers = _signed_headers(ts=int(time.time()) - 61)
    if kind == 'future': headers = _signed_headers(ts=int(time.time()) + 3600)
    if kind == 'bad_ip': headers = _signed_headers(ip='999.1.1.1')
    if kind == 'scoped_ip': headers = _signed_headers(ip='fe80::1%eth0')
    if kind == 'bad_ts': headers = _signed_headers(ts='NaN')
    if kind == 'unicode_sig': headers['x-tdf-client-sig'] = '\u00e9' * 64
    if kind == 'duplicate': headers = list(headers.items()) + [('x-tdf-client-ip', '203.0.113.99')]
    assert client_ip(_make_request('127.0.0.1', headers)) == '127.0.0.1'


def test_signed_ip_disabled_without_current_secret_and_rotation(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1'])
    monkeypatch.setattr(settings, 'tdf_client_ip_secret_prev', 'fixture-only-key')
    headers = {**_signed_headers(), 'x-forwarded-for': '203.0.113.22'}
    assert client_ip(_make_request('127.0.0.1', headers)) == '203.0.113.22'
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', 'fixture-new-key')
    assert client_ip(_make_request('127.0.0.1', headers)) == '198.51.100.11'
    headers['x-tdf-client-sig'] = '0' * 64
    assert client_ip(_make_request('127.0.0.1', headers)) == '203.0.113.22'


@pytest.mark.parametrize('offset,accepted', [(-61, False), (-60, True), (60, True), (61, False)])
def test_signed_timestamp_window(monkeypatch, offset, accepted):
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', 'fixture-only-key')
    monkeypatch.setattr(settings, 'trusted_proxy_ips', [])
    monkeypatch.setattr(time, 'time', lambda: 1800000000)
    assert client_ip(_make_request('127.0.0.1', _signed_headers(ts=1800000000 + offset))) == (
        '198.51.100.11' if accepted else '127.0.0.1')


def test_signed_ip_used_by_all_ip_rate_limits(monkeypatch):
    monkeypatch.setattr(settings, 'tdf_client_ip_secret', 'fixture-only-key')
    monkeypatch.setattr(settings, 'trusted_proxy_ips', [])
    recorded = []

    class ReachedLimit(Exception):
        pass

    def stop_at_limit(key, limit, window):
        recorded.append((key, limit, window))
        raise ReachedLimit

    @contextmanager
    def fake_tx():
        yield None

    monkeypatch.setattr(security, 'rate_limit', stop_at_limit)
    monkeypatch.setattr(auth_router, 'tx', fake_tx)
    monkeypatch.setattr(auth_router, 'require_enabled', lambda *args: None)
    for ip in ('198.51.100.11', '203.0.113.22'):
        req = _make_request('127.0.0.1', _signed_headers(ip))
        password = 'QwEr!9087-AsDf'
        calls = [
            lambda: auth_router.login(auth_router.LoginIn(email='fixture@example.com', password=password), req, Response()),
            lambda: auth_router.register(auth_router.RegisterIn(full_name='Fixture User', username='fixture_player', email='fixture@example.com', password=password, password_confirm=password, accept_terms=True, accept_privacy=True, confirm_adult=True), req, Response()),
            lambda: auth_router.forgot(auth_router.ForgotIn(email='fixture@example.com'), req),
            lambda: auth_router.reset(auth_router.ResetIn(token='fixture', password=password, password_confirm=password), req),
            lambda: catalog.net_download(req, kb=64),
        ]
        for call in calls:
            with pytest.raises(ReachedLimit):
                call()
        assert recorded[-5:] == [(f'login-ip:{ip}', 30, 900), (f'register:{ip}', 10, 3600),
                                  (f'forgot:{ip}', 10, 3600), (f'reset:{ip}', 10, 3600), (f'net:{ip}', 30, 600)]


def _make_request(
    peer: str | None,
    headers: dict[str, str] | list[tuple[str, str]] | None = None,
    *,
    method: str = 'POST',
    path: str = '/health',
    body: bytes = b'{}',
) -> Request:
    if isinstance(headers, dict):
        raw_headers = [(k.lower().encode('latin-1'), v.encode('latin-1')) for k, v in headers.items()]
    elif headers:
        raw_headers = [(k.lower().encode('latin-1'), v.encode('latin-1')) for k, v in headers]
    else:
        raw_headers = []

    scope = {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': method,
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode('ascii'),
        'query_string': b'',
        'headers': raw_headers,
        'client': (peer, 12345) if peer is not None else None,
        'server': ('localhost', 8000),
    }

    async def receive():
        return {'type': 'http.request', 'body': body, 'more_body': False}

    return Request(scope, receive=receive)


def test_trusted_proxy_ips_default_empty_and_ignores_wildcards_and_invalid(monkeypatch):
    monkeypatch.delenv('TRUSTED_PROXY_IPS', raising=False)
    assert Settings().trusted_proxy_ips == []

    monkeypatch.setenv(
        'TRUSTED_PROXY_IPS',
        ' , *, 10.0.0.*, 0.0.0.0/0, ::/0, nao-eh-ip, 999.999.999.999, 127.0.0.1/99, 127.0.0.1, 10.0.0.0/24, ::1 ',
    )
    assert Settings().trusted_proxy_ips == ['127.0.0.1', '10.0.0.0/24', '::1']


def test_dev_local_without_trusted_list_keeps_127_0_0_1(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', [])
    req = _make_request(
        '127.0.0.1',
        {
            'X-Forwarded-For': '203.0.113.9',
            'X-Real-IP': '203.0.113.9',
            'CF-Connecting-IP': '203.0.113.9',
            'X-Vercel-Forwarded-For': '203.0.113.9',
        },
    )
    assert client_ip(req) == '127.0.0.1'


def test_untrusted_peer_with_forged_headers_returns_peer(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1'])
    req = _make_request(
        '198.51.100.77',
        {
            'X-Forwarded-For': '203.0.113.9',
            'X-Real-IP': '203.0.113.9',
            'CF-Connecting-IP': '203.0.113.9',
            'X-Vercel-Forwarded-For': '203.0.113.9',
        },
    )
    assert client_ip(req) == '198.51.100.77'


def test_trusted_peer_walks_xff_right_to_left_and_picks_first_untrusted_hop(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1', '10.0.0.10'])
    req = _make_request(
        '127.0.0.1',
        {'X-Forwarded-For': '1.1.1.1, 198.51.100.42, 10.0.0.10'},
    )
    assert client_ip(req) == '198.51.100.42'


def test_trusted_peer_with_only_proxy_chain_returns_peer(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1', '10.0.0.10'])
    req = _make_request(
        '127.0.0.1',
        {'X-Forwarded-For': '10.0.0.10, 127.0.0.1'},
    )
    assert client_ip(req) == '127.0.0.1'


def test_trusted_peer_with_empty_or_invalid_xff_returns_peer_without_crashing(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1', 'bad-entry', '*'])
    assert client_ip(_make_request('127.0.0.1', {'X-Forwarded-For': '   '})) == '127.0.0.1'
    assert client_ip(_make_request('127.0.0.1', {'X-Forwarded-For': '198.51.100.1, lixo'})) == '127.0.0.1'


def test_missing_request_client_returns_unknown(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1'])
    assert client_ip(_make_request(None, {'X-Forwarded-For': '198.51.100.1'})) == 'unknown'


def test_two_clients_behind_same_proxy_get_distinct_login_and_webhook_rate_limit_keys(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1'])
    recorded_keys: list[str] = []

    def fake_rate_limit(key: str, limit: int, window_seconds: int) -> None:
        recorded_keys.append(key)

    class _FakeConn:
        def execute(self, *args, **kwargs):
            return self

        def fetchone(self):
            return None

    class _FakePool:
        @contextmanager
        def connection(self):
            yield _FakeConn()

    monkeypatch.setattr(security, 'rate_limit', fake_rate_limit)
    monkeypatch.setattr(security, 'verify_password', lambda *_args, **_kwargs: False)
    monkeypatch.setattr(auth_svc, 'get_pool', lambda: _FakePool())

    for ip in ('198.51.100.11', '198.51.100.22'):
        req_login = _make_request('127.0.0.1', {'X-Forwarded-For': ip}, path='/auth/login')
        with pytest.raises(AppError):
            auth_router.login(auth_router.LoginIn(email='user@example.com', password='wrong-password'), req_login, Response())

        req_wh = _make_request('127.0.0.1', {'X-Forwarded-For': ip}, path='/webhooks/mercadopago')
        with pytest.raises(AppError):
            asyncio.run(play_router.mp_webhook(req_wh, x_signature='', x_request_id=''))

    assert 'login-ip:198.51.100.11' in recorded_keys
    assert 'login-ip:198.51.100.22' in recorded_keys
    assert 'mp-webhook:198.51.100.11' in recorded_keys
    assert 'mp-webhook:198.51.100.22' in recorded_keys


def test_forging_header_directly_does_not_change_rate_limit_bucket(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1'])
    recorded_keys: list[str] = []

    def fake_rate_limit(key: str, limit: int, window_seconds: int) -> None:
        recorded_keys.append(key)

    class _FakeConn:
        def execute(self, *args, **kwargs):
            return self

        def fetchone(self):
            return None

    class _FakePool:
        @contextmanager
        def connection(self):
            yield _FakeConn()

    monkeypatch.setattr(security, 'rate_limit', fake_rate_limit)
    monkeypatch.setattr(security, 'verify_password', lambda *_args, **_kwargs: False)
    monkeypatch.setattr(auth_svc, 'get_pool', lambda: _FakePool())

    req_login = _make_request('203.0.113.50', {'X-Forwarded-For': '198.51.100.99'}, path='/auth/login')
    with pytest.raises(AppError):
        auth_router.login(auth_router.LoginIn(email='user@example.com', password='wrong-password'), req_login, Response())

    req_wh = _make_request('203.0.113.50', {'X-Forwarded-For': '198.51.100.99'}, path='/webhooks/mercadopago')
    with pytest.raises(AppError):
        asyncio.run(play_router.mp_webhook(req_wh, x_signature='', x_request_id=''))

    assert 'login-ip:203.0.113.50' in recorded_keys
    assert 'mp-webhook:203.0.113.50' in recorded_keys
    assert all('198.51.100.99' not in k for k in recorded_keys)


def test_actor_ip_in_tx_follows_resolved_client_ip(monkeypatch):
    monkeypatch.setattr(settings, 'trusted_proxy_ips', ['127.0.0.1'])
    captured_params: list[tuple] = []

    class _FakeConn:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, _query, params=None):
            if params is not None:
                captured_params.append(params)

    class _FakePool:
        @contextmanager
        def connection(self):
            yield _FakeConn()

    monkeypatch.setattr(db, 'get_pool', lambda: _FakePool())

    tok_actor = actor_id_var.set(None)
    tok_ip = actor_ip_var.set(None)
    tok_req = request_id_var.set(None)
    try:
        req = _make_request(
            '127.0.0.1',
            {'X-Forwarded-For': '1.1.1.1, 198.51.100.77, 127.0.0.1'},
            method='GET',
            path='/health',
        )

        async def call_next(_request: Request):
            with db.tx():
                pass
            return Response(status_code=200)

        resp = asyncio.run(security_middleware(req, call_next))
        assert resp.status_code == 200
        # Os parâmetros seguintes são os limites SET LOCAL de tempo da transação (card 401).
        assert [p[:3] for p in captured_params] == [('', '198.51.100.77', req.headers.get('x-request-id') or captured_params[0][2])]
    finally:
        actor_id_var.reset(tok_actor)
        actor_ip_var.reset(tok_ip)
        request_id_var.reset(tok_req)
