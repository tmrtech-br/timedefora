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


@pytest.mark.parametrize('action', ['connect', 'discover', 'pair', 'screen/snapshot', 'script/test', 'stream/start'])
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
        response = client.post('/v1/consoles/c1/' + action, json=body, headers=headers)
        assert response.status_code == 200
        assert rt.job is paid and not paid.cancelled.is_set() and link.stops == 0
        assert not response.json()['ok']
    finally:
        release.set()
        paid.thread.join(3)
