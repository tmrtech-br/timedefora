"""Regressões R1–R4 da revisão do BUG-002, sem hardware."""
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_job_isolation import runtime, target


@pytest.mark.parametrize('running', [False, True])
@pytest.mark.parametrize('operation', ['same-connect', 'other-connect', 'panel-test'])
def test_r1_panel_cannot_replace_paid_preparation(monkeypatch, running, operation):
    rt, link = runtime(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    original = rt._bringup
    if running:
        def bringup(t, j):
            entered.set()
            assert release.wait(3)
            return original(t, j)
        monkeypatch.setattr(rt, '_bringup', bringup)
    paid = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'}, wait=0 if running else 2)
    try:
        if running:
            assert entered.wait(1)
        if operation == 'panel-test':
            response = rt.start_job(target(), 'prepare', {'slug': 'a', 'force': True}, wait=0)
        else:
            t = target() if operation == 'same-connect' else replace(target(), psn_account_id='other')
            response = rt.start_job(t, 'connect', wait=0)
        assert rt.job is paid and not paid.cancelled.is_set()
        assert link.stops == 0
        if operation == 'same-connect':
            assert response is paid
        else:
            assert response.state != 'ok' and response.step == 'ocupado'
    finally:
        release.set()
        paid.thread.join(3)


def test_r1_paid_prepare_can_replace_panel_work(monkeypatch):
    rt, link = runtime(monkeypatch)
    panel = rt.start_job(target(), 'connect')
    paid = rt.start_job(replace(target(), psn_account_id='paid'), 'prepare',
                        {'slug': 'a', 'reservation_id': 'paid'})
    assert panel is not paid and paid.state == 'ok'
    assert panel.cancelled.is_set() and link.stops == 1 and link.starts == 2


@pytest.mark.parametrize('action', ['connect', 'discover', 'pair', 'screen/snapshot', 'script/test', 'stream/start',
                                  'connect-other-transport', 'script/test-other-transport'])
def test_r1_panel_api_preserves_pending_paid_job(monkeypatch, action):
    from fastapi.testclient import TestClient
    from consoleagent import server
    from consoleagent.runtime import Deps, target_from
    from test_psn_revisao import FlakyPsnLink, cfg
    class PsnDouble(FlakyPsnLink):
        def __init__(self, **kwargs):
            super().__init__(0)
    config, link = cfg(), PsnDouble()
    monkeypatch.setattr(server, 'PsnLink', PsnDouble)
    app = server.create_app(config, deps=Deps(link=link))
    client = TestClient(app)
    body = {'method': 'remote_play_native', 'target': {'route': 'internet_psn', 'platform_code': 'PS4',
            'console_identifier': 'ps4', 'psn_account_id': 'profile-a'}, 'game': {'slug': 'a'}}
    headers = {'Authorization': 'Bearer t'}
    client.post('/v1/consoles/c1/health', json=body, headers=headers)
    rt = app.state.runtimes['c1']
    entered, release = threading.Event(), threading.Event()
    def bringup(t, j):
        entered.set()
        assert release.wait(3)
        return 'conectado'
    monkeypatch.setattr(rt, '_bringup', bringup)
    monkeypatch.setattr(rt, '_open_game', lambda *a: 'aberto')
    paid = rt.start_job(target_from(config, 'c1', body), 'prepare', {'slug': 'a', 'reservation_id': 'paid'}, wait=0)
    try:
        assert entered.wait(1)
        if action.endswith('-other-transport'):
            action = action.removesuffix('-other-transport')
            body = {**body, 'target': {**body['target'], 'route': 'lan', 'host': '127.0.0.1'}}
        response = client.post('/v1/consoles/c1/' + action, json=body, headers=headers)
        assert response.status_code == 200
        assert rt.job is paid and not paid.cancelled.is_set() and link.stops == 0
        assert not response.json()['ok']
    finally:
        release.set()
        paid.thread.join(3)


def test_r2_identical_retry_keeps_healthy_connection_after_script_failure(monkeypatch):
    from consoleagent.runtime import Fail
    rt, link = runtime(monkeypatch)
    opened = []
    def opening(t, j, game):
        opened.append(True)
        if len(opened) == 1:
            raise Fail('roteiro falhou com imagem disponível')
        rt.ready_game = game['slug']
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opening)
    game = {'slug': 'a', 'reservation_id': 'paid'}
    failed = rt.start_job(target(), 'prepare', game)
    assert failed.state == 'failed' and rt.streaming
    ready = rt.start_job(target(), 'prepare', game)
    assert ready.state == 'ok' and len(opened) == 2
    assert ready.previous_error == failed.message
    assert link.starts == 1 and link.stops == 0


def test_r2_dirty_cancelled_retry_confirms_stop_before_reconnect(monkeypatch):
    rt, link = runtime(monkeypatch)
    game = {'slug': 'a', 'reservation_id': 'paid'}
    old = rt.start_job(target(), 'prepare', game)
    old.cancelled.set()  # uma parada anterior foi solicitada, mas ainda não executada
    ready = rt.start_job(target(), 'prepare', game)
    assert ready.state == 'ok' and link.starts == 2 and link.stops == 1


@pytest.mark.parametrize('invalidate', ['session-ended', 'identity-lost'])
def test_r3_new_reservation_reopens_game_when_ready_identity_is_invalid(monkeypatch, invalidate):
    rt, link = runtime(monkeypatch)
    opened = []
    def opening(t, j, game):
        opened.append(game['reservation_id'])
        rt.ready_game = game['slug']
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opening)
    first = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'first'})
    assert first.state == 'ok'
    if invalidate == 'session-ended':
        assert rt.start_session('session')[0]
        rt.revoke('session')
    else:
        rt.ready_identity = None
    ready = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'second'})
    assert ready is not first and ready.state == 'ok'
    assert opened == ['first', 'second']
    assert rt.ready_game == 'a' and rt.ready_identity == ready.identity
    assert link.starts == 1 and link.stops == 0


@pytest.mark.parametrize('stop_after_session', [False, True])
@pytest.mark.parametrize('keep_connected', [False, True])
def test_r4_no_standby_method_respects_session_disconnect_settings(stop_after_session, keep_connected):
    from fastapi.testclient import TestClient
    from consoleagent.server import create_app
    from consoleagent.runtime import Deps
    from test_psn_revisao import FlakyPsnLink, cfg
    link = FlakyPsnLink(0)
    link.kind, link._on = 'chiaki', True
    config = cfg(stop_chiaki_after_session=stop_after_session)
    app = create_app(config, deps=Deps(link=link))
    client, headers = TestClient(app), {'Authorization': 'Bearer t'}
    assert client.post('/v1/consoles/c1/stream/start', json={'session_id': 's1'}, headers=headers).json()['ok']
    response = client.post('/v1/consoles/c1/stream/stop', headers=headers,
                           json={'session_id': 's1', 'standby': True, 'keep_connected': keep_connected}).json()
    should_disconnect = stop_after_session and not keep_connected
    assert response['ok'] and app.state.runtimes['c1'].session_id is None
    assert link.running is not should_disconnect
    assert link.stops == int(should_disconnect)


def test_r4_preparation_cleanup_still_disconnects_without_standby_method(monkeypatch):
    from fastapi.testclient import TestClient
    from consoleagent.server import create_app
    from consoleagent.runtime import Deps, target_from
    from test_psn_revisao import FlakyPsnLink, cfg
    config, link = cfg(stop_chiaki_after_session=False), FlakyPsnLink(0)
    app = create_app(config, deps=Deps(link=link))
    client, headers = TestClient(app), {'Authorization': 'Bearer t'}
    body = {'target': {'route': 'internet_psn', 'psn_account_id': 'profile-a'}}
    client.post('/v1/consoles/c1/health', json=body, headers=headers)
    rt = app.state.runtimes['c1']
    def opening(t, j, game):
        rt.ready_game = game['slug']
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opening)
    assert rt.start_job(target_from(config, 'c1', body), 'prepare', {'slug': 'a', 'reservation_id': 'paid'}).state == 'ok'
    response = client.post('/v1/consoles/c1/stream/stop', headers=headers,
                           json={'standby': True, 'keep_connected': True, 'reservation_id': 'paid'}).json()
    assert response['ok'] and not link.running and rt.job is None and link.stops == 1
