from types import SimpleNamespace

import httpx
import pytest

from app.core import endpoint_http
from app.core import security
from app.core.db import tx, insert
from app.services import operational_leases as leases, ps5_psn
from conftest import admin_api
from test_ps5_selection import selected_world


@pytest.fixture(autouse=True)
def _guard_de_console_de_proprietario_fora_do_escopo(monkeypatch):
    """Estes testes exercitam serviços/rotas de conexão em consoles com dono; o guard do card 396 tem testes próprios."""
    from app.routers import admin as admin_routes
    monkeypatch.setattr(admin_routes, '_deny_owner_console', lambda *a, **k: None)


@pytest.fixture
def ps5_transport(selected_world, monkeypatch):
    w = selected_world
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='internet_psn' where console_id=%s", (w['console']['id'],))
        conn.execute("update console_agents set endpoint_url='https://agent.invalid',outbound_token_enc=%s where id=%s",
            (security.encrypt('synthetic'), w['agent']['id']))
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'ps5_psn_v1', 'diagnostic_cleanup_v1']}))
    return w


@pytest.mark.parametrize('failure', [False, True])
def test_panel_discover_dispatches_and_releases_diagnostic_lease(ps5_transport, monkeypatch, failure):
    w = ps5_transport
    api, _ = admin_api('discover_operator')
    calls = []
    def post(url, **kw):
        action = url.rsplit('/', 1)[-1]
        grant = kw['json']['operational_lease']
        calls.append((action, grant))
        with tx() as conn:
            row = conn.execute('select * from operational_leases where generation=%s', (grant['generation'],)).fetchone()
            assert row['diagnostic_run_id'] is not None and row['released_at'] is None
        if action == 'discover':
            if failure:
                raise httpx.ConnectError('offline')
            return SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'message': 'Agent discovery completed'})
        assert action == 'disconnect'
        receipt = {'generation': grant['generation'], 'binding': grant['binding']}
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'data': {'operational_cleanup': receipt}})
    monkeypatch.setattr(endpoint_http, 'post', post)
    response = api.post(f"/admin/consoles/{w['console']['id']}/tests/discover")
    assert response.status_code == 200, response.text
    assert response.json()['result'] == ('failed' if failure else 'passed')
    assert [a for a, _ in calls] == ['discover', 'disconnect']
    assert calls[0][1]['generation'] == calls[1][1]['generation']
    with tx() as conn:
        assert not conn.execute('select 1 from operational_lease_resources').fetchone()
        assert conn.execute('select released_at from operational_leases').fetchone()['released_at'] is not None


def test_panel_latency_without_lease_is_not_available(ps5_transport, monkeypatch):
    api, _ = admin_api('latency_operator')
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('latency must not create ownership or dispatch'))
    response = api.post(f"/admin/consoles/{ps5_transport['console']['id']}/tests/latency")
    assert response.status_code == 200, response.text
    assert response.json()['result'] == 'not_available'
    with tx() as conn:
        assert not conn.execute('select 1 from operational_leases').fetchone()


def test_session_metrics_without_lease_are_unavailable_without_state_change(world, freeze, monkeypatch):
    from test_console_reconnect import active
    api, _, sid = active(world, freeze)
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled','true')")
        account = insert(conn, 'psn_accounts', {'label': 'Metrics', 'agent_id': world['agent']['id'], 'status': 'linked', 'account_id': 'synthetic-sony'})
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s', (account['id'], world['console']['id']))
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='internet_psn' where console_id=%s", (world['console']['id'],))
        conn.execute("update console_agents set endpoint_url='https://agent.invalid',outbound_token_enc=%s where id=%s",
            (security.encrypt('synthetic'), world['agent']['id']))
        before = conn.execute('select * from game_sessions where id=%s', (sid,)).fetchone()
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('session metrics must not dispatch without ownership'))
    response = api.get(f'/sessions/{sid}')
    assert response.status_code == 200, response.text
    assert response.json()['metrics'] is None
    with tx() as conn:
        assert conn.execute('select * from game_sessions where id=%s', (sid,)).fetchone() == before
        assert not conn.execute('select 1 from operational_leases').fetchone()
