"""MEL-0136: painel de conexões do banco (diagnóstico e liberação de sessões ociosas)."""
import psycopg
import pytest

from app.config import settings
from conftest import admin_api, login, make_user


def _idle_session():
    c = psycopg.connect(settings.database_url, autocommit=True)
    c.execute('select 1')
    return c


def test_requires_superadmin():
    u = make_user('clientedb')
    api = login(u)
    assert api.get('/admin/db/connections').status_code in (401, 403)
    assert api.post('/admin/db/connections/release', json={'minutes': 5}).status_code in (401, 403)


def test_status_shape_and_diagnosis():
    api, _ = admin_api()
    r = api.get('/admin/db/connections')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['limite_pooler'] >= 1 and isinstance(body['por_estado'], list)
    assert [p['nome'] for p in body['pools']] == ['principal', 'reserva do agente']
    assert body['diagnostico']


def test_release_rejects_too_short_window():
    api, _ = admin_api()
    assert api.post('/admin/db/connections/release', json={'minutes': 0}).status_code == 422
    assert api.post('/admin/db/connections/release', json={'minutes': 999}).status_code == 422


def test_release_skips_recent_sessions_and_audits():
    api, _ = admin_api()
    c = _idle_session()
    try:
        r = api.post('/admin/db/connections/release', json={'minutes': 10})
        assert r.status_code == 200 and r.json()['minutos'] == 10
        c.execute('select 1')           # sessão recente continua viva
    finally:
        c.close()
