import json

import pytest
from fastapi.testclient import TestClient

from consoleagent import cloud_launch
from consoleagent.config import AgentConfig
from consoleagent.server import create_app


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_launch, 'JOURNAL_DIR', tmp_path)
    journal = cloud_launch._Journal(tmp_path, 'local-duid', lambda: 100)
    journal.save(dict(state='inconclusive', blocked_until=4102444800,
                      operation_id='op', reservation_id='r', title_id='t'))
    cfg = AgentConfig('unused', 'synthetic', 'synthetic',
                      consoles={'bench': {'ps5_cloud_duid': 'local-duid'}})
    app = create_app(cfg)
    with TestClient(app) as client:
        yield client, journal, app


def call(client, action, **body):
    return client.post('/v1/cloud-suspensions/bench/' + action, json=body,
                       headers={'Authorization': 'Bearer synthetic'})


def test_query_and_release_only_touch_journal(rig):
    client, journal, app = rig
    assert 'cloud_suspension_v1' in client.get('/').json()['capabilities']
    status = call(client, 'status').json()['data']
    assert status['active'] is True
    response = call(client, 'release', expected=status, request_id='receipt')
    assert response.status_code == 200
    assert response.json()['data'] == {'released': True, 'request_id': 'receipt'}
    assert call(client, 'status').json()['data']['active'] is False
    assert not app.state.runtimes
    assert journal.read()['state'] == 'released'


def test_authentication_required(rig):
    client, journal, _ = rig
    before = journal.path.read_bytes()
    assert client.post('/v1/cloud-suspensions/bench/release', json={}).status_code == 401
    assert journal.path.read_bytes() == before


@pytest.mark.parametrize('contents', ['{broken', json.dumps({'state': 'pending'})])
def test_corrupt_journal_is_never_cleared(rig, contents):
    client, journal, _ = rig
    journal.path.write_text(contents)
    for action in ('status', 'release'):
        assert call(client, action, expected={}, request_id='r').status_code >= 400
        assert journal.path.read_text() == contents


def test_missing_or_changed_suspension_is_conflict(rig):
    client, journal, _ = rig
    status = call(client, 'status').json()['data']
    before = journal.path.read_bytes()
    assert call(client, 'release', expected={**status, 'operation_id': 'old'}, request_id='r').status_code == 409
    assert journal.path.read_bytes() == before
    journal.path.unlink()
    assert call(client, 'release', expected=status, request_id='r').status_code == 409


def test_locked_journal_is_not_cleared(rig):
    client, journal, _ = rig
    with journal.locked():
        assert call(client, 'release', expected={}, request_id='r').status_code == 409


def test_unknown_console_cannot_choose_duid(rig):
    client, journal, _ = rig
    response = client.post('/v1/cloud-suspensions/unknown/status', json={'duid': 'local-duid'},
                           headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 422
