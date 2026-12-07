"""Testes unitários para resolução de IP do cliente com proxies confiáveis (BUG-0043)."""
import asyncio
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
from app.services import auth as auth_svc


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
        assert captured_params == [('', '198.51.100.77', req.headers.get('x-request-id') or captured_params[0][2])]
    finally:
        actor_id_var.reset(tok_actor)
        actor_ip_var.reset(tok_ip)
        request_id_var.reset(tok_req)
