"""Cancelamento backend → protocolo do agente, em memória e sem PostgreSQL/rede."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'agent'))
sys.path.insert(0, str(ROOT / 'agent/tests'))
sys.path.insert(0, str(ROOT / 'backend'))
from app.services import console_power
from app.gamebridge.agent_client import DirectRemotePlayAdapter
from consoleagent.runtime import Deps, target_from
from consoleagent.server import create_app
from test_psn_revisao import FlakyPsnLink, cfg


def setup(monkeypatch, standby_allowed=False, physical_busy=False):
    config, link = cfg(), FlakyPsnLink(0)
    standbys, calls = [], []
    monkeypatch.setattr(link, 'standby', lambda: standbys.append(True) or True, raising=False)
    app = create_app(config, deps=Deps(link=link))
    client = TestClient(app)
    body = {'method': 'remote_play_native', 'target': {'route': 'internet_psn', 'platform_code': 'PS4',
            'console_identifier': 'ps4', 'psn_account_id': 'profile-a'}}
    headers = {'Authorization': 'Bearer t'}
    client.post('/v1/consoles/c1/health', json=body, headers=headers)
    rt = app.state.runtimes['c1']
    def opened(t, j, game):
        rt.ready_game = game['slug']
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opened)
    adapter = DirectRemotePlayAdapter()
    def call(ref, action, payload=None, timeout=None):
        calls.append((action, payload))
        response = client.post('/v1/consoles/c1/' + action, headers=headers, json={**body, **(payload or {})})
        assert response.status_code == 200
        return response.json()
    monkeypatch.setattr(adapter, '_call', call)
    @contextmanager
    def tx():
        class Conn:
            def execute(self, sql, args):
                if 'from preparation_cleanup_receipts' in sql:
                    return SimpleNamespace(fetchone=lambda: None)
                assert 'physical_console_ids' in sql
                assert args == ('c1', 'c1', 'c1', 'c1')
                return SimpleNamespace(fetchone=lambda: {'occupied': True} if physical_busy else None)
        yield Conn()
    monkeypatch.setattr(console_power, 'tx', tx)
    monkeypatch.setattr(console_power, 'console_ref', lambda *a: SimpleNamespace(method='remote_play_native', settings={}))
    monkeypatch.setattr(console_power, 'should_standby', lambda *a: standby_allowed)
    monkeypatch.setattr(console_power, 'get_adapter', lambda *a: adapter)
    monkeypatch.setattr(console_power.agent_audit, 'record', lambda *a, **kw: None)
    return rt, link, target_from(config, 'c1', body), standbys, calls


def test_physical_sibling_blocks_cleanup_before_contacting_agent(monkeypatch):
    rt, link, t, standbys, calls = setup(monkeypatch, physical_busy=True)
    paid = rt.start_job(t, 'prepare', {'slug': 'b', 'reservation_id': 'sibling'})
    console_power.standby_after_cancel('c1', 'expired')
    assert paid.is_protected() and rt.job is paid
    assert calls == [] and standbys == []


def test_cancelled_ready_preparation_releases_panel_when_standby_is_refused(monkeypatch):
    rt, link, t, standbys, calls = setup(monkeypatch)
    paid = rt.start_job(t, 'prepare', {'slug': 'a', 'reservation_id': 'cancelled'})
    assert paid.is_protected()
    console_power.standby_after_cancel('c1', 'cancelled')
    assert not paid.is_protected() and rt.job is None and not rt.streaming
    assert standbys == [] and len(calls) == 1
    panel = rt.start_job(t, 'prepare', {'slug': 'b', 'force': True})
    assert panel.state == 'ok' and panel.step != 'ocupado'


@pytest.mark.parametrize('owner', ['next-reservation', 'player', 'panel'])
def test_cancelled_reservation_cannot_stop_successor_or_player(monkeypatch, owner):
    rt, link, t, standbys, calls = setup(monkeypatch)
    if owner == 'panel':
        current = rt.start_job(t, 'connect')
    else:
        rid = 'next' if owner == 'next-reservation' else 'cancelled'
        current = rt.start_job(t, 'prepare', {'slug': 'a', 'reservation_id': rid})
        if owner == 'player':
            assert rt.start_session('session')[0]
    starts, stops, pad = link.starts, link.stops, rt.pad
    console_power.standby_after_cancel('c1', 'cancelled')
    assert rt.job is current and not current.cancelled.is_set()
    assert link.starts == starts and link.stops == stops and rt.pad is pad
    assert rt.streaming and standbys == []
    if owner == 'player':
        assert rt.session_id == 'session'


def test_allowed_standby_still_hibernates_cancelled_preparation(monkeypatch):
    rt, link, t, standbys, calls = setup(monkeypatch, standby_allowed=True)
    rt.start_job(t, 'prepare', {'slug': 'a', 'reservation_id': 'cancelled'})
    console_power.standby_after_cancel('c1', 'cancelled')
    assert standbys == [True] and not rt.streaming and rt.job is None


def test_cancel_in_flight_and_successor_finish_without_lock_deadlock(monkeypatch):
    rt, link, t, standbys, calls = setup(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    def opening(target, j, game):
        if game['reservation_id'] == 'cancelled':
            entered.set()
            assert release.wait(3)
        rt.ready_game = game['slug']
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opening)
    old = rt.start_job(t, 'prepare', {'slug': 'a', 'reservation_id': 'cancelled'}, wait=0)
    with ThreadPoolExecutor(1) as pool:
        try:
            assert entered.wait(1)
            cancellation = pool.submit(console_power.standby_after_cancel, 'c1', 'cancelled')
            assert old.cancelled.wait(1)
            successor = rt.start_job(t, 'prepare', {'slug': 'b', 'reservation_id': 'next'}, wait=0)
            release.set()
            cancellation.result(timeout=2)
            successor.thread.join(2)
            assert rt.job is successor and successor.state == 'ok' and successor.is_protected()
            assert rt.streaming and rt.ready_game == 'b' and standbys == []
        finally:
            release.set()


def test_scoped_cleanup_cannot_replace_panel_transport(monkeypatch):
    from consoleagent import server
    links = []
    def make(**kwargs):
        links.append(FlakyPsnLink(0))
        return links[-1]
    monkeypatch.setattr(server, 'PsnLink', make)
    monkeypatch.setattr(server, 'DirectLink', make)
    client_app = server.create_app(cfg())
    client = TestClient(client_app)
    headers = {'Authorization': 'Bearer t'}
    psn = {'method': 'remote_play_native', 'target': {'route': 'internet_psn', 'platform_code': 'PS4',
           'psn_account_id': 'profile-a', 'console_identifier': 'ps4'}}
    assert client.post('/v1/consoles/c1/connect', headers=headers, json=psn).json()['ok']
    rt = client_app.state.runtimes['c1']
    panel = rt.job
    payload = {'method': 'remote_play_native', 'target': {'route': 'lan', 'platform_code': 'PS4'},
               'preparation_only': True, 'reservation_id': 'cancelled', 'standby': False}
    response = client.post('/v1/consoles/c1/stream/stop', headers=headers, json=payload)
    assert response.status_code == 200 and not response.json()['ok']
    assert client_app.state.runtimes['c1'] is rt and rt.job is panel
    assert rt.streaming and not panel.cancelled.is_set() and len(links) == 1
