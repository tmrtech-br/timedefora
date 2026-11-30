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
