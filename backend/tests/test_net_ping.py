"""Testes do endpoint público GET /net/ping sem consultas ao banco de dados."""
import pytest

from app import main
from app.core.deps import SESSION_COOKIE
from conftest import Api


def test_net_ping_skips_db_and_authenticated_route_still_loads_principal(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError('db_called')

    monkeypatch.setattr(main, 'load_principal', boom)
    monkeypatch.setattr(main, '_maintenance_status', boom)

    api = Api()
    api.c.cookies.set(SESSION_COOKIE, 'sessao-teste')

    r = api.get('/net/ping')
    assert r.status_code == 204
    assert r.headers.get('Cache-Control') == 'no-store'

    with pytest.raises(RuntimeError, match='db_called'):
        api.get('/me/session')
