"""Dois cadastros do hardware compartilham as proteções locais de sessão/preparo."""
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent.server import create_app
from consoleagent.runtime import Deps
from test_psn_revisao import FlakyPsnLink, StandbyLink, cfg


@pytest.mark.parametrize('state', ['session', 'preparation'])
@pytest.mark.parametrize('expired_session', [False, True])
def test_stale_stop_from_other_registration_preserves_hardware(monkeypatch, state, expired_session):
    link = StandbyLink()
    app = create_app(cfg(), deps=Deps(link=link, sleep=lambda _: None))
    client = TestClient(app)
    body = {'method': 'remote_play_native', 'target': {'route': 'internet_psn',
            'platform_code': 'PS4', 'psn_account_id': 'acc', 'physical_device_id': str(uuid4())}}
    headers = {'Authorization': 'Bearer t'}
    client.post('/v1/consoles/B/health', json=body, headers=headers)
    runtime = app.state.runtimes['B']
    monkeypatch.setattr(runtime, '_open_game', lambda *args: 'aberto')
    prepared = client.post('/v1/consoles/B/console/prepare', json={**body,
                          'game': {'slug': 'a', 'reservation_id': 'reservation-b'}}, headers=headers)
    assert prepared.json()['ok'], prepared.text
    if state == 'session':
        assert client.post('/v1/consoles/B/stream/start', json={**body, 'session_id': 'session-b'},
                           headers=headers).json()['ok']
    stops, standbys = link.stops, link.standbys
    response = client.post('/v1/consoles/A/stream/stop', json={**body, 'session_id': 'expired-session' if expired_session else '', 'preparation_only': True,
                           'reservation_id': 'expired-a', 'standby': True}, headers=headers)
    assert response.status_code == 200
    assert app.state.runtimes['A'] is runtime
    assert link.stops == stops and link.standbys == standbys
    assert runtime.session_id == ('session-b' if state == 'session' else None)
    if state == 'session':
        runtime.revoke('session-b')


def test_different_devices_have_distinct_runtimes():
    app = create_app(cfg(), deps=Deps(link=FlakyPsnLink(0)))
    client = TestClient(app)
    for registration in ['A', 'B']:
        assert client.post(f'/v1/consoles/{registration}/health', json={
            'target': {'physical_device_id': str(uuid4())}},
            headers={'Authorization': 'Bearer t'}).status_code == 200
    assert app.state.runtimes['A'] is not app.state.runtimes['B']


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
@pytest.mark.parametrize('action', ['disconnect', 'stream/stop'])
def test_alias_cleanup_stops_existing_physical_runtime(monkeypatch, platform, action):
    from consoleagent import server

    link = FlakyPsnLink(0)
    app = create_app(cfg(), deps=Deps(link=link))
    headers = {'Authorization': 'Bearer t'}
    body = {'method': 'remote_play_native', 'target': {'route': 'internet_psn',
            'platform_code': 'PS4', 'psn_account_id': 'acc', 'physical_device_id': str(uuid4())}}
    with TestClient(app) as client:
        assert client.post('/v1/consoles/A/health', json=body, headers=headers).json()['ok']
        runtime = app.state.runtimes['A']
        link._on = True  # transporte existente, inclusive antes de desabilitar PS5
        body['target']['platform_code'] = platform
        assert 'B' not in app.state.runtimes
        def no_open(*args, **kwargs):
            pytest.fail('limpeza nao pode criar runtime nem reautorizar abertura')
        monkeypatch.setattr(server, 'ConsoleRuntime', no_open)
        monkeypatch.setattr(server, 'target_from', no_open)
        response = client.post(f'/v1/consoles/B/{action}', json=body, headers=headers)
        assert response.status_code == 200 and response.json()['ok'], response.text
        assert not link.running and link.stops == 1
        assert app.state.runtimes['B'] is runtime


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
@pytest.mark.parametrize('action', ['disconnect', 'stream/stop'])
def test_alias_cleanup_cannot_confirm_lease_while_session_is_active(monkeypatch, tmp_path, platform, action):
    import time
    from consoleagent import server
    from consoleagent.operational_lease import LeaseGuard

    guard = LeaseGuard(tmp_path / 'leases')
    monkeypatch.setattr(server, 'LeaseGuard', lambda: guard)
    link = FlakyPsnLink(0)
    app = create_app(cfg(), deps=Deps(link=link))
    headers = {'Authorization': 'Bearer t'}
    physical_id = str(uuid4())
    body = {'method': 'remote_play_native', 'target': {'route': 'internet_psn',
            'platform_code': 'PS4', 'psn_account_id': 'acc', 'physical_device_id': physical_id}}
    with TestClient(app) as client:
        assert client.post('/v1/consoles/A/health', json=body, headers=headers).json()['ok']
        runtime = app.state.runtimes['A']
        runtime.session_id = 'current-session'
        link._on = True
        body['target']['platform_code'] = platform
        grant = dict(console_id='B', generation=1, agent_id='agent', binding='b'*64,
                     resources=['physical:' + physical_id], expires_at=time.time()+60)
        body.update(operational_lease=grant, session_id='expired-session')
        response = client.post(f'/v1/consoles/B/{action}', json=body, headers=headers)
        assert response.status_code == 200
        assert 'operational_cleanup' not in response.json()['data']
        assert guard.live('B')
        assert runtime.session_id == 'current-session' and link.running and link.stops == 0
        runtime.revoke('current-session')
        assert runtime.disconnect_if_idle()
        guard.finish(grant, confirmed=True)


@pytest.mark.parametrize('action', ['health', 'input/revoke'])
def test_ps5_alias_health_and_revoke_use_existing_runtime(monkeypatch, action):
    from consoleagent import server

    app = create_app(cfg(), deps=Deps(link=FlakyPsnLink(0)))
    headers = {'Authorization': 'Bearer t'}
    body = {'target': {'physical_device_id': str(uuid4())}}
    with TestClient(app) as client:
        assert client.post('/v1/consoles/A/health', json=body, headers=headers).json()['ok']
        runtime = app.state.runtimes['A']
        runtime.session_id = 'session-a'
        body.update(session_id='session-a')
        body['target'].update(platform_code='PS5', route='internet_psn')
        def no_open(*args, **kwargs):
            pytest.fail('consulta/revogacao nao pode abrir transporte')
        monkeypatch.setattr(server, 'ConsoleRuntime', no_open)
        monkeypatch.setattr(server, 'target_from', no_open)
        assert client.post(f'/v1/consoles/B/{action}', json=body, headers=headers).json()['ok']
        assert app.state.runtimes['B'] is runtime
        assert runtime.session_id == ('session-a' if action == 'health' else None)
        runtime.revoke()
