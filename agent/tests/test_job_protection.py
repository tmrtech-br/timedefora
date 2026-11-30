"""Regressões R6–R8 da revisão do BUG-002: validade da proteção do preparo pago e reconexão."""
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_job_isolation import runtime, target


def paid(rt):
    job = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert job.state == 'ok'
    return job


# ---------------------------------------------------------------- R6
def test_r6_failed_paid_prepare_does_not_block_panel_or_reconnect(monkeypatch):
    rt, link = runtime(monkeypatch)

    def broken(t, j, game):
        raise ValueError('roteiro')

    monkeypatch.setattr(rt, '_open_game', broken)
    failed = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert failed.state == 'failed'
    retry = rt.start_job(target(), 'connect')
    assert retry.step != 'ocupado' and retry.state == 'ok'


def test_r6_consumed_paid_prepare_does_not_block_panel(monkeypatch):
    rt, link = runtime(monkeypatch)
    job = paid(rt)
    assert rt.start_session('s1')[0]
    rt.revoke('s1')
    monkeypatch.setattr(rt, '_open_game', lambda t, j, game: 'aberto')
    test = rt.start_job(target(), 'prepare', {'slug': 'b', 'force': True})
    assert rt.job is test and test is not job and test.state == 'ok'


# ---------------------------------------------------------------- R7
def test_r7_reconnects_dropped_link_during_player_session(monkeypatch):
    rt, link = runtime(monkeypatch)
    paid(rt)
    assert rt.start_session('s1')[0]
    old_pad, starts = rt.pad, link.starts
    link.stop()
    assert not rt.streaming
    reconnect = rt.start_job(target(), 'connect')
    assert reconnect.state == 'ok', reconnect.message
    assert rt.streaming and link.starts == starts + 1
    assert rt.session_id == 's1'
    assert rt.pad is not None and rt.pad is not old_pad
    applied = []
    rt.pad.apply = applied.append
    rt.input('s1', {'type': 'button', 'name': 'cross', 'pressed': True})
    assert len(applied) == 1
    assert rt.start_job(target(), 'connect') is reconnect


@pytest.mark.parametrize('operation', ['other-profile', 'other-game', 'panel-test'])
def test_r7_session_still_refuses_other_work(monkeypatch, operation):
    rt, link = runtime(monkeypatch)
    paid(rt)
    assert rt.start_session('s1')[0]
    link.stop()
    starts = link.starts
    if operation == 'other-profile':
        response = rt.start_job(replace(target(), psn_account_id='other'), 'connect', wait=0)
    elif operation == 'other-game':
        response = rt.start_job(target(), 'prepare', {'slug': 'b', 'reservation_id': 'next'}, wait=0)
    else:
        response = rt.start_job(target(), 'prepare', {'slug': 'a', 'force': True}, wait=0)
    assert response.step == 'ocupado' and response.state != 'ok'
    assert link.starts == starts and rt.session_id == 's1'


def test_r7_ready_paid_prepare_reconnects_and_stays_protected(monkeypatch):
    rt, link = runtime(monkeypatch)
    paid(rt)
    link.stop()
    reconnect = rt.start_job(target(), 'connect')
    assert reconnect.state == 'ok' and rt.streaming
    assert reconnect.reservation_id == 'paid'
    test = rt.start_job(target(), 'prepare', {'slug': 'a', 'force': True}, wait=0)
    assert test.step == 'ocupado' and rt.job is reconnect
    ok, _ = rt.standby('paid', preparation_only=True)
    assert rt.job is None and not rt.streaming


# ---------------------------------------------------------------- R8
def test_r8_panel_method_change_keeps_paid_prepare(monkeypatch):
    from fastapi.testclient import TestClient
    from consoleagent import server
    from test_psn_revisao import FlakyPsnLink, cfg
    links = []

    def make(*a, **k):
        links.append(FlakyPsnLink(0))
        return links[-1]

    monkeypatch.setattr(server, 'PsnLink', make)
    monkeypatch.setattr(server, 'DirectLink', make)
    monkeypatch.setattr(server.ConsoleRuntime, '_open_game',
                        lambda self, t, j, game: setattr(self, 'ready_game', game['slug']) or 'aberto')
    config = cfg()
    config.api_to_agent_token = 'token-de-teste'
    app = server.create_app(config)
    client = TestClient(app)
    headers = {'Authorization': 'Bearer token-de-teste'}
    psn = {'method': 'remote_play_native',
           'target': {'route': 'internet_psn', 'platform_code': 'PS4', 'console_identifier': 'ps4',
                      'psn_account_id': 'profile-a'}}
    response = client.post('/v1/consoles/c1/console/prepare', headers=headers,
                           json={**psn, 'game': {'slug': 'a', 'reservation_id': 'paid'}})
    assert response.status_code == 200
    rt = app.state.runtimes['c1']
    rt.job.thread.join(3)
    job, link = rt.job, links[0]
    assert job.state == 'ok', job.message
    lan = {'method': 'remote_play_native',
           'target': {'route': 'lan', 'host': '127.0.0.1', 'platform_code': 'PS4', 'console_identifier': 'ps4'}}
    client.post('/v1/consoles/c1/connect', headers=headers, json=lan)
    assert app.state.runtimes['c1'] is rt and rt.job is job
    assert rt.streaming and link.stops == 0
