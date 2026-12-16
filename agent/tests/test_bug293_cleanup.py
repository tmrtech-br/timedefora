import asyncio
import gc
from unittest.mock import Mock, AsyncMock
import pytest
from consoleagent.webrtc import WebRtcHub
from test_job_isolation import runtime


class Timer:
    def __init__(self, interval, callback, args=()):
        self.callback, self.args = callback, args
        self.cancelled = False
    def start(self):
        pass
    def cancel(self):
        self.cancelled = True
    def fire(self):
        self.callback(*self.args)


def test_idle_timer_replaces_previous_and_ignores_stale_callback(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr('consoleagent.runtime.threading.Timer', Timer)
    rt.release_unowned_connection = Mock()
    old, new = object(), object()
    rt._schedule_idle_release(old)
    first = rt._idle_release_timer
    rt._schedule_idle_release(new)
    second = rt._idle_release_timer
    assert first.cancelled
    first.fire()
    rt.release_unowned_connection.assert_not_called()
    second.fire()
    rt.release_unowned_connection.assert_called_once_with(new)
    assert rt._idle_release_timer is None


def test_successful_stop_cancels_idle_timer(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr('consoleagent.runtime.threading.Timer', Timer)
    rt._schedule_idle_release(None)
    timer = rt._idle_release_timer
    rt._stop_link()
    assert timer.cancelled and rt._idle_release_timer is None


@pytest.mark.asyncio
async def test_negotiation_locks_pruned_after_success_failure_and_waiters(monkeypatch):
    hub = WebRtcHub()
    entered, release = asyncio.Event(), asyncio.Event()
    active = maximum = 0
    async def answer(*args, **kwargs):
        nonlocal active, maximum
        active += 1
        maximum = max(active, maximum)
        entered.set()
        await release.wait()
        active -= 1
        return {}, ''
    monkeypatch.setattr(hub, '_answer', answer)
    first = asyncio.create_task(hub.answer('c', 's', {}, None))
    await entered.wait()
    second = asyncio.create_task(hub.answer('c', 's', {}, None))
    await asyncio.sleep(0)
    assert len(hub._negotiating) == 1
    release.set()
    await asyncio.gather(first, second)
    del first, second
    await asyncio.sleep(0)
    gc.collect()
    assert maximum == 1
    assert not hub._negotiating
    monkeypatch.setattr(hub, '_answer', AsyncMock(side_effect=ValueError))
    with pytest.raises(ValueError):
        await hub.answer('bad', 's', {}, None)
    gc.collect()
    assert not hub._negotiating

@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [False, True])
@pytest.mark.parametrize('robust_enabled', [False, True])
async def test_control_close_tracks_one_task_reused_by_peer_cleanup(monkeypatch, failure, robust_enabled):
    from consoleagent import webrtc
    from remoteplay.media import webrtc_control
    release = asyncio.Event()
    async def stop_control():
        await release.wait()
        if failure:
            raise RuntimeError('offline control stop failure')
    control = Mock(stop=AsyncMock(side_effect=stop_control))
    control.start.return_value = control
    monkeypatch.setattr(webrtc_control, 'ControlChannel', lambda *args, **kwargs: control)
    def no_video(*args, **kwargs):
        raise ValueError('offline video barrier')
    monkeypatch.setattr(webrtc, 'make_link_video_track', no_video)
    hub = WebRtcHub(ice_servers=[])
    from types import SimpleNamespace
    with pytest.raises(ValueError, match='offline video barrier'):
        await hub._answer('c', 's', {}, SimpleNamespace(controls_robust_enabled=robust_enabled), on_input=lambda _: None)
    entry = hub.peers['c']
    callbacks = {}
    class Channel:
        label = 'locaplay-controls'
        def on(self, event):
            def register(callback):
                callbacks[event] = callback
                return callback
            return register
    entry['pc'].emit('datachannel', Channel())
    try:
        callbacks['close']()
        callbacks['close']()
        assert 'control_stop_task' in entry
        task = entry['control_stop_task']
        await asyncio.sleep(0)
        assert control.stop.await_count == 1
        closing = asyncio.create_task(hub.confirm_closed('c'))
        await asyncio.sleep(0)
        assert not closing.done()
        assert entry['control_stop_task'] is task
        release.set()
        if failure:
            with pytest.raises(RuntimeError, match='offline control stop failure'):
                await closing
            assert entry['control_stop_attempts'] == 1
            assert hub.peers['c'] is entry
            control.stop.side_effect = None
            await hub.confirm_closed('c')
            assert entry['control_stop_attempts'] == 2
            assert control.stop.await_count == 2
        else:
            await closing
            assert control.stop.await_count == 1
        assert task.done() and not hub.peers and not hub._closing
    finally:
        release.set()
        await hub.confirm_closed('c')


def test_failed_stop_preserves_pending_idle_cleanup(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr('consoleagent.runtime.threading.Timer', Timer)
    rt._schedule_idle_release(None)
    timer = rt._idle_release_timer
    link.stop = Mock(side_effect=RuntimeError('offline'))
    with pytest.raises(RuntimeError):
        rt._stop_link()
    assert not timer.cancelled and rt._idle_release_timer is timer


def test_method_switch_updates_all_physical_aliases_without_retaining_old_runtime(monkeypatch):
    from uuid import uuid4
    import weakref
    from fastapi.testclient import TestClient
    from consoleagent import server
    from test_psn_revisao import cfg, FlakyPsnLink
    from test_job_isolation import target
    monkeypatch.setattr(server, 'target_from', lambda *args: target())
    monkeypatch.setattr(server, 'DirectLink', lambda **kwargs: FlakyPsnLink(0))
    monkeypatch.setattr(server, 'ChiakiLink', lambda *args, **kwargs: FlakyPsnLink(0))
    app = server.create_app(cfg())
    with TestClient(app) as client:
        def status(console, method, physical=None):
            response = client.post('/v1/consoles/' + console + '/stream/status',
                headers={'Authorization': 'Bearer t'}, json={'method': method,
                'target': {'physical_device_id': physical} if physical else {}})
            assert response.status_code == 200
        a, b = str(uuid4()), str(uuid4())
        status('c', 'remote_play_direct', a)
        old = weakref.ref(app.state.runtimes['c'])
        status('c', 'remote_play_direct', b)
        status('c', 'chiaki')
        replacement = app.state.runtimes['c']
        status('alias', None, a)
        assert app.state.runtimes['alias'] is replacement
        gc.collect()
        assert old() is None


def test_app_shutdown_cancels_pending_idle_timers(monkeypatch):
    from fastapi.testclient import TestClient
    from consoleagent.server import create_app
    from consoleagent.runtime import Deps
    from test_psn_revisao import cfg, FlakyPsnLink
    monkeypatch.setattr('consoleagent.runtime.threading.Timer', Timer)
    app = create_app(cfg(), deps=Deps(link=FlakyPsnLink(0)))
    rt, _ = runtime(monkeypatch)
    with TestClient(app):
        app.state.runtimes['c'] = rt
        rt._schedule_idle_release(None)
        timer = rt._idle_release_timer
    assert timer.cancelled and rt._idle_release_timer is None


def test_shutdown_deduplicates_unhashable_runtimes_and_accepts_stubs():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from fastapi.testclient import TestClient
    from consoleagent.server import create_app
    from test_psn_revisao import cfg
    cancel = Mock()
    rt = SimpleNamespace(_cancel_idle_release=cancel)
    app = create_app(cfg())
    app.state.runtimes.update(first=rt, alias=rt, stub=SimpleNamespace())
    with TestClient(app):
        pass
    cancel.assert_called_once_with()
