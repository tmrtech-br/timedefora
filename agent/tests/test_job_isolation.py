"""Troca de preparação sem hardware: barreiras tornam as corridas determinísticas."""
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent.runtime import ConsoleRuntime, Deps, Target
from test_psn_revisao import FlakyPsnLink, cfg


def target():
    return Target('c1', 'internet_psn', None, 'PS4', 'ps4', 'ps4', psn_account_id='profile-a')


def runtime(monkeypatch, link=None):
    link = link or FlakyPsnLink(0)
    rt = ConsoleRuntime(cfg(), Deps(link=link, sleep=lambda _: None))

    def opened(t, j, game):
        rt.ready_game = game['slug']
        return 'aberto'

    monkeypatch.setattr(rt, '_open_game', opened)
    return rt, link


@pytest.mark.parametrize('action', ['disconnect_if_idle', 'standby'])
def test_cleanup_deadline_preserves_running_job_until_retry(monkeypatch, action):
    from consoleagent import runtime as module
    from consoleagent.runtime import Job

    monkeypatch.setattr(module, 'JOB_STOP_TIMEOUT_SECONDS', .02, raising=False)
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(link, 'standby', lambda: True, raising=False)
    released, finished = threading.Event(), threading.Event()
    job = Job('connect', None)
    job.thread = threading.Thread(target=released.wait)
    rt.job, link._on = job, True
    job.thread.start()
    errors = []

    def cleanup():
        try:
            getattr(rt, action)()
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()

    caller = threading.Thread(target=cleanup)
    caller.start()
    try:
        assert finished.wait(.2), 'join do trabalho sem prazo'
        assert len(errors) == 1 and isinstance(errors[0], TimeoutError)
        assert rt.job is job and link.running and job.thread.is_alive()
        assert job.cancelled.is_set()
    finally:
        released.set()
        job.thread.join(2)
        caller.join(2)
    result = getattr(rt, action)()
    assert result if action == 'disconnect_if_idle' else result[0]
    assert rt.job is None and not link.running


@pytest.mark.parametrize('change', ['game', 'profile', 'route', 'kind'])
def test_different_request_waits_for_old_thread_and_confirmed_stop(monkeypatch, change):
    rt, link = runtime(monkeypatch)
    entered, release, stopped, allow_stop, connected = [threading.Event() for _ in range(5)]
    old_start, old_stop = link.start, link.stop

    def start(t, sleep=None):
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
        else:
            assert stopped.is_set() and allow_stop.is_set()
            connected.set()
        return old_start(t, sleep)

    def stop():
        stopped.set()
        assert allow_stop.wait(3)
        old_stop()

    monkeypatch.setattr(link, 'start', start)
    monkeypatch.setattr(link, 'stop', stop)
    t, game, kind = target(), {'slug': 'a'}, 'prepare'
    first = rt.start_job(t, kind, game, wait=0)
    assert entered.wait(1)
    if change == 'game': game = {'slug': 'b'}
    if change == 'profile': t = replace(t, psn_account_id='profile-b')
    if change == 'route': t = replace(t, resolution='1080p')
    if change == 'kind': kind = 'connect'
    try:
        second = rt.start_job(t, kind, game, wait=0)
        assert second is not first
        assert second.state == 'running'
        assert not connected.is_set()
        release.set()
        assert stopped.wait(1)
        assert second.state == 'running' and not connected.is_set()
        allow_stop.set()
        assert connected.wait(1)
        second.thread.join(2)
        assert rt.job is second and second.state == 'ok'
        assert rt.ready_game == (game['slug'] if kind == 'prepare' else None)
    finally:
        release.set()
        allow_stop.set()


def test_same_request_is_idempotent_but_profile_change_reconnects(monkeypatch):
    rt, link = runtime(monkeypatch)
    t, game = target(), {'slug': 'a'}
    j = rt.start_job(t, 'prepare', game)
    assert j.state == 'ok'
    assert rt.start_job(t, 'prepare', game) is j and link.starts == 1
    other = rt.start_job(replace(t, psn_account_id='b'), 'prepare', game)
    assert other is not j and other.state == 'ok'
    assert link.starts == 2 and link.stops >= 1


def test_active_player_cannot_be_replaced_or_stopped_by_preparation(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'prepare', {'slug': 'a'})
    assert rt.start_session('s1')[0]
    refused = rt.start_job(replace(target(), psn_account_id='b'), 'prepare', {'slug': 'b'})
    assert refused.state != 'ok'
    assert not rt.disconnect_if_idle()
    assert not rt.standby()[0]
    assert rt.session_id == 's1' and link.starts == 1 and link.stops == 0


def test_discarded_preparation_can_standby_and_old_thread_cannot_publish(monkeypatch):
    rt, link = runtime(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    standby_calls = []
    monkeypatch.setattr(link, 'standby', lambda: standby_calls.append(True) or True, raising=False)

    def opening(t, j, game):
        entered.set()
        assert release.wait(3)
        rt.ready_game = 'obsolete'
        return 'antigo'

    monkeypatch.setattr(rt, '_open_game', opening)
    old = rt.start_job(target(), 'prepare', {'slug': 'a'}, wait=0)
    assert entered.wait(1)
    done = threading.Event()
    result = []

    def stop():
        result.append(rt.standby())
        done.set()

    th = threading.Thread(target=stop)
    th.start()
    try:
        assert not done.wait(.05)
        release.set()
        th.join(2)
        assert done.is_set() and result[0][0]
        assert standby_calls == [True] and not rt.streaming
        assert rt.ready_game is None and rt.job is None
        assert old.state != 'ok'
    finally:
        release.set()
        th.join(3)


def test_stop_failure_never_opens_next_connection(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'prepare', {'slug': 'a'})
    monkeypatch.setattr(link, 'stop', lambda: None)  # não encerrou: running continua True
    second = rt.start_job(target(), 'prepare', {'slug': 'b'})
    assert second.state == 'failed' and link.starts == 1


def test_session_start_refuses_pending_job(monkeypatch):
    rt, link = runtime(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    def opening(t, j, game):
        entered.set()
        assert release.wait(3)
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opening)
    j = rt.start_job(target(), 'prepare', {'slug': 'a'}, wait=0)
    try:
        assert entered.wait(1)
        assert not rt.start_session('s1')[0]
        assert rt.session_id is None
    finally:
        release.set()


def test_preparation_stop_does_not_touch_panel_or_another_reservation(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'force': True})
    # O diagnóstico já encerrou sua conexão; o resultado continua disponível.
    old = rt.job
    assert not rt.standby('old-reservation', preparation_only=True)[0]
    assert rt.job is old
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'new-reservation'})
    old = rt.job
    stops = link.stops
    assert not rt.standby('old-reservation', preparation_only=True)[0]
    assert rt.job is old and link.stops == stops


def test_api_empty_session_stop_preserves_active_player(monkeypatch):
    from fastapi.testclient import TestClient
    from consoleagent.server import create_app
    link = FlakyPsnLink(0)
    link._on = True
    app = create_app(cfg(), deps=Deps(link=link))
    client = TestClient(app)
    headers = {'Authorization': 'Bearer t'}
    assert client.post('/v1/consoles/c1/stream/start', json={'session_id': 's1'}, headers=headers).json()['ok']
    result = client.post('/v1/consoles/c1/stream/stop', json={'standby': True}, headers=headers).json()
    assert not result['ok']
    assert app.state.runtimes['c1'].session_id == 's1' and link.stops == 0


def test_failed_process_stop_keeps_handle_for_confirmation():
    import subprocess
    from consoleagent.chiaki import ChiakiDriver
    class Process:
        def poll(self): return None
        def terminate(self): pass
        def wait(self, timeout): raise subprocess.TimeoutExpired('fake', timeout)
        def kill(self): raise OSError('não encerrou')
    driver = ChiakiDriver('fake')
    driver.proc = process = Process()
    with pytest.raises(OSError):
        driver.stop()
    assert driver.proc is process


def test_failed_psn_stop_keeps_connection_until_confirmed(monkeypatch):
    from consoleagent.links import PsnLink, LinkError
    link = PsnLink()
    link._connection = connection = object()
    def timeout(coro, seconds):
        coro.close()
        raise TimeoutError()
    monkeypatch.setattr(link, '_run', timeout)
    with pytest.raises(LinkError):
        link.stop()
    assert link._connection is connection


def test_running_identical_request_is_idempotent(monkeypatch):
    rt, link = runtime(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    original = link.start
    def start(t, sleep):
        entered.set()
        assert release.wait(3)
        return original(t, sleep)
    monkeypatch.setattr(link, 'start', start)
    j = rt.start_job(target(), 'prepare', {'slug': 'a'}, wait=0)
    try:
        assert entered.wait(1)
        assert rt.start_job(target(), 'prepare', {'slug': 'a'}, wait=0) is j
    finally:
        release.set()
        j.thread.join(2)
    assert j.state == 'ok' and link.starts == 1


@pytest.mark.asyncio
async def test_psn_stop_awaits_negotiation_context_exit(monkeypatch):
    import asyncio
    from consoleagent.links import PsnLink
    link = PsnLink()
    entered, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def connect(t):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            closing.set()
            await release.wait()
    monkeypatch.setattr(link, '_connect_remote', connect)
    opening = asyncio.create_task(link._open_owned(target()))
    await entered.wait()
    stopping = asyncio.create_task(link._stop_remote())
    try:
        await asyncio.wait_for(closing.wait(), 1)
        assert not stopping.done() and link._opening is opening
    finally:
        release.set()
        await asyncio.wait_for(stopping, 1)
    assert opening.done() and link._opening is None
