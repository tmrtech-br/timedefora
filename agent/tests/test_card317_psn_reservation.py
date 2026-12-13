"""Desconexão PSN e posse da reserva, sem rede ou console."""
import asyncio
from dataclasses import replace
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import pytest

from consoleagent import links
from pyremoteplay.protobuf import ProtoHandler
from pyremoteplay.session import Session
from pyremoteplay.stream import RPStream
from remoteplay.psn import connection
from test_psn_revisao import cfg, psn_target, FlakyPsnLink
from consoleagent.runtime import ConsoleRuntime, Deps, Job


@pytest.mark.asyncio
async def test_new_link_opens_same_account_after_host_disconnect(monkeypatch):
    from remoteplay.psn import accounts
    sessions = []
    async def token(*args):
        return 'synthetic'
    monkeypatch.setattr(accounts, 'shared_store', lambda path: NS(access_token=token))
    monkeypatch.setattr('pyremoteplay.controller.Controller',
                        lambda session: NS(start=lambda: None, stop=lambda: None))

    @asynccontextmanager
    async def opened(*args, **kwargs):
        session = Session('127.0.0.1', {}, loop=asyncio.get_running_loop())
        session._stop_event = asyncio.Event()
        session._state = Session.State.RUNNING
        session._stream = RPStream(session, asyncio.Event())
        sessions.append(session)
        try:
            yield session
        finally:
            session.stop()
    monkeypatch.setattr(connection, 'open_ps4_connection', opened)
    first, second = links.PsnLink(), links.PsnLink()
    try:
        await first._connect_remote(psn_target())
        with pytest.raises(ConnectionError):
            await second._connect_remote(psn_target())
        msg = ProtoHandler.message()
        msg.type = msg.PayloadType.DISCONNECT
        msg.disconnect_payload.reason = 'Server shutting down'
        ProtoHandler(sessions[0].stream).handle(msg.SerializeToString())
        await asyncio.wait_for(asyncio.shield(first._connection), 1)
        await second._connect_remote(psn_target())
        assert len(sessions) == 2
        assert second._session is sessions[1]
        assert not second._connection.done()
    finally:
        await first._stop_remote()
        await second._stop_remote()


@pytest.mark.asyncio
@pytest.mark.parametrize('shared_event', [False, True])
async def test_host_disconnect_releases_account_for_new_session(shared_event):
    session = Session('127.0.0.1', {}, loop=asyncio.get_running_loop())
    session._stop_event = asyncio.Event()
    session._state = Session.State.RUNNING
    session._stream = RPStream(session, session.stop_event if shared_event else asyncio.Event())
    stream = session.stream
    opened = asyncio.Event()

    async def run():
        with connection.reserve_ps4_account('card317'):
            opened.set()
            await session.stop_event.wait()

    task = asyncio.create_task(run())
    try:
        await opened.wait()
        with pytest.raises(ConnectionError):
            with connection.reserve_ps4_account('card317'):
                pass
        msg = ProtoHandler.message()
        msg.type = msg.PayloadType.DISCONNECT
        msg.disconnect_payload.reason = 'Server shutting down'
        ProtoHandler(stream).handle(msg.SerializeToString())
        await asyncio.wait_for(asyncio.shield(task), .5)
        assert session.disconnect_reason == 'Server shutting down'
        assert session.stream is None
        with connection.reserve_ps4_account('card317'):
            pass
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        session.stop()


@pytest.mark.asyncio
async def test_dead_owner_recovered_and_old_cleanup_cannot_release_new_owner():
    leaked = connection.reserve_ps4_account('card317-stale')
    async def owner():
        leaked.__enter__()
    await asyncio.create_task(owner())
    try:
        with connection.reserve_ps4_account('card317-stale'):
            leaked.__exit__(None, None, None)
            with pytest.raises(ConnectionError):
                with connection.reserve_ps4_account('card317-stale'):
                    pass
    finally:
        leaked.__exit__(None, None, None)


@pytest.mark.asyncio
async def test_cancelled_connection_releases_account():
    opened = asyncio.Event()
    async def run():
        with connection.reserve_ps4_account('card317-cancel'):
            opened.set()
            await asyncio.Future()
    task = asyncio.create_task(run())
    await opened.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with connection.reserve_ps4_account('card317-cancel'):
        pass


@pytest.mark.parametrize('protected', [False, True])
def test_busy_error_reaches_job_without_retry_or_gap(monkeypatch, protected):
    link = links.PsnLink()
    monkeypatch.setattr(link, 'stop', lambda: None)
    monkeypatch.setattr(links, '_rp', lambda: (None, None, None))
    monkeypatch.setattr(links, '_make_receiver', lambda *a, **kw: None)
    monkeypatch.setattr(link, '_ensure_loop', lambda: None)
    def result(**kw):
        with connection.reserve_ps4_account('card317-busy'):
            pass
    def schedule(coro, loop):
        coro.close()
        return NS(result=result)
    monkeypatch.setattr(links.asyncio, 'run_coroutine_threadsafe', schedule)
    class Busy(FlakyPsnLink):
        def start(self, target, sleep=None):
            self.starts += 1
            link.start(target, sleep=sleep)
    busy = Busy(0)
    sleeps = []
    runtime = ConsoleRuntime(cfg(psn_connect_attempts=3), Deps(link=busy, sleep=sleeps.append))
    with connection.reserve_ps4_account('card317-busy'):
        with pytest.raises(links.LinkError, match='sessão anterior da conta PSN ainda ativa') as error:
            target = replace(psn_target(), protected_identity=protected, expected_account_id='42',
                             approved_mac='001122334455', approved_duid='ab' * 32)
            runtime._bringup(target, Job('connect', None))
    assert error.value.retryable is False
    assert busy.starts == 1
    assert 15 not in sleeps
    with connection.reserve_ps4_account('card317-busy'):
        job = runtime.start_job(target, 'connect', wait=5)
    assert job.state == 'failed'
    assert 'sessão anterior da conta PSN ainda ativa' in job.message
    assert busy.starts == 2
    assert 15 not in sleeps
