"""Diagnóstico HTTP isolado, sem banco."""
from fastapi.testclient import TestClient
from app import main
from app.core.errors import too_many
from app.routers import catalog


def test_ping_bypasses_download_quota_and_session_database(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('ping não pode consultar banco nem consumir cota')
    monkeypatch.setattr(main, 'load_principal', forbidden)
    monkeypatch.setattr(main, '_maintenance_status', forbidden)
    monkeypatch.setattr(catalog.security, 'rate_limit', forbidden)
    client = TestClient(main.app)
    client.cookies.set(main.SESSION_COOKIE, 'invalid-test-session')
    for _ in range(36):
        response = client.get('/net/ping')
        assert response.status_code == 204
        assert response.headers['cache-control'] == 'no-store'


def test_download_retains_quota_and_ping_works_when_exhausted(monkeypatch):
    calls = []
    def exhausted(key, limit, window):
        calls.append((key, limit, window))
        raise too_many('Limite em teste', 600)
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)
    monkeypatch.setattr(catalog.security, 'rate_limit', exhausted)
    client = TestClient(main.app)
    assert client.get('/net/download?kb=64').status_code == 429
    assert calls == [('net:testclient', 30, 600)]
    assert client.get('/net/ping').status_code == 204
    assert len(calls) == 1


def test_download_size_and_no_cache(monkeypatch):
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)
    monkeypatch.setattr(catalog.security, 'rate_limit', lambda *args: None)
    client = TestClient(main.app)
    response = client.get('/net/download?kb=64')
    assert response.status_code == 200
    assert len(response.content) == 64 * 1024
    assert response.headers['content-encoding'] == 'identity'
    assert client.get('/net/download?kb=4097').status_code == 422

