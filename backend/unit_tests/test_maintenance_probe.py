"""Offline: instrumentation must preserve maintenance decisions and exceptions."""
import logging
import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response

from app import main


def test_read_only_probe_uses_single_autocommit_read_without_audit_transaction(monkeypatch):
    reads = []

    class Connection:
        def execute(self, query, params):
            reads.append((query, params))
            return self

        def fetchone(self):
            return None

    @contextmanager
    def connection():
        yield Connection()

    monkeypatch.setattr(main, 'get_pool', lambda: SimpleNamespace(connection=connection))
    monkeypatch.setattr(main, 'tx', lambda: pytest.fail('read-only probe opened audit transaction'))
    assert main._maintenance_status() == {'state': 'off'}
    assert len(reads) == 1
    assert reads[0][1] == ('system_maintenance',)


def test_probe_separates_connection_entry_and_query(monkeypatch, caplog):
    ticks = iter([10.0, 10.2, 10.25])
    monkeypatch.setattr(main, 'monotonic', lambda: next(ticks))
    connection = object()

    @contextmanager
    def transaction():
        yield connection

    result = {'state': 'active', 'message': 'private message'}
    monkeypatch.setattr(main, 'get_pool', lambda: SimpleNamespace(connection=transaction))
    monkeypatch.setattr(main.maintenance, 'status', lambda conn: result if conn is connection else None)
    with caplog.at_level(logging.DEBUG, logger='locaplay'):
        assert main._maintenance_status() is result
    assert 'connection_enter_ms=200.000 query_ms=50.000' in caplog.text
    assert 'private message' not in caplog.text


def test_dispatch_measures_queue_even_on_failure(monkeypatch, caplog):
    ticks = iter([10.2, 10.5])
    monkeypatch.setattr(main, 'monotonic', lambda: next(ticks))

    def fail():
        raise TimeoutError('synthetic pool timeout')

    monkeypatch.setattr(main, '_maintenance_status', fail)
    with caplog.at_level(logging.DEBUG, logger='locaplay'), pytest.raises(TimeoutError):
        main._timed_maintenance_status(10.0)
    assert 'thread_queue_ms=200.000 service_ms=300.000' in caplog.text
    assert 'synthetic pool timeout' not in caplog.text


def test_active_maintenance_preserves_503_cors_and_session_response(monkeypatch):
    monkeypatch.setattr(main.settings, 'cors_origins', ['http://localhost:3029'])
    monkeypatch.setattr(main, '_maintenance_status', lambda: {
        'state': 'active', 'message': 'Maintenance', 'ends_at': '2026-12-12T00:00:00Z', 'overdue': False,
    })
    client = TestClient(main.app)
    response = client.get('/catalog/home', headers={'Origin': 'http://localhost:3029'})
    assert response.status_code == 503
    assert response.json()['code'] == 'maintenance'
    assert response.headers['access-control-allow-origin'] == 'http://localhost:3029'
    assert response.headers['access-control-allow-credentials'] == 'true'
    denied = client.get('/catalog/home', headers={'Origin': 'http://untrusted.invalid'})
    assert denied.status_code == 503
    assert 'access-control-allow-origin' not in denied.headers
    assert client.get('/me/session').json() == {'authenticated': False}


@pytest.mark.parametrize('method,path', [
    ('GET', '/net/ping'), ('OPTIONS', '/catalog/home'), ('POST', '/agents/heartbeat'),
    ('POST', '/agents/operational-leases/renew'),
])
def test_open_routes_do_not_dispatch_probe(monkeypatch, method, path):
    def forbidden():
        raise AssertionError('maintenance probe on open route')

    monkeypatch.setattr(main, '_maintenance_status', forbidden)
    response = TestClient(main.app).request(method, path)
    assert response.status_code != 503


@pytest.mark.parametrize('access,mfa,method,path', [
    (True, True, 'GET', '/catalog/home'),
    (False, True, 'GET', '/me/session'),
    (False, False, 'POST', '/me/mfa/setup'),
    (False, False, 'POST', '/me/mfa/confirm'),
])
def test_superadmin_and_mfa_exemptions(monkeypatch, access, mfa, method, path):
    principal = SimpleNamespace(maintenance_access=access, mfa_enabled=mfa,
                                user_id='synthetic', has=lambda role: role == 'superadmin')
    monkeypatch.setattr(main, 'load_principal', lambda token: principal)
    monkeypatch.setattr(main, '_maintenance_status', lambda: pytest.fail('exempt principal probed'))
    cookie = f'{main.SESSION_COOKIE}=synthetic; {main.CSRF_COOKIE}=synthetic'
    request = Request({'type': 'http', 'method': method, 'path': path,
                       'headers': [(b'cookie', cookie.encode()), (b'x-csrf-token', b'synthetic')],
                       'query_string': b''})

    async def next_response(request):
        assert request.state.principal is principal
        return Response(status_code=204)

    assert asyncio.run(main.security_middleware(request, next_response)).status_code == 204
