import asyncio
import threading
import pytest
from consoleagent.links import DirectLink, PsnLink, LinkError


@pytest.mark.parametrize('factory', [DirectLink, PsnLink])
def test_stop_closes_owned_loop_and_can_restart(factory):
    link = factory()
    loop = link._ensure_loop()
    thread = link._thread
    try:
        link.stop()
        assert not thread.is_alive()
        assert loop.is_closed()
        link.stop()
        fresh = link._ensure_loop()
        assert fresh is not loop
        link.stop()
    finally:
        if thread.is_alive():
            loop.call_soon_threadsafe(loop.stop)
            thread.join(2)


def test_failed_remote_stop_preserves_loop_and_device(monkeypatch):
    link = DirectLink()
    loop = link._ensure_loop()
    device = link.device = object()
    async def fail(device):
        raise RuntimeError('offline failure')
    monkeypatch.setattr('consoleagent.links._shutdown_device', fail)
    try:
        with pytest.raises(LinkError):
            link.stop()
        assert link.device is device
        assert loop.is_running()
    finally:
        link.device = None
        link.stop()
        if not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
            link._thread.join(2)


def test_stop_from_owned_thread_fails_without_deadlock():
    link = DirectLink()
    loop = link._ensure_loop()
    async def stop_inside():
        with pytest.raises(LinkError):
            link.stop()
    try:
        asyncio.run_coroutine_threadsafe(stop_inside(), loop).result(1)
    finally:
        link.stop()
        if not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
            link._thread.join(2)

@pytest.mark.parametrize('factory', [DirectLink, PsnLink])
def test_stop_cancels_pending_owned_tasks(factory):
    link = factory()
    cancelled = threading.Event()
    started = threading.Event()
    async def pending():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    asyncio.run_coroutine_threadsafe(pending(), link._ensure_loop())
    assert started.wait(1)
    link.stop()
    assert cancelled.is_set()


def test_join_timeout_retains_loop_for_retry(monkeypatch):
    from unittest.mock import Mock
    link = DirectLink()
    loop = link._loop = Mock()
    loop.is_closed.return_value = False
    thread = link._thread = Mock()
    thread.is_alive.return_value = True
    with pytest.raises(LinkError):
        link.stop()
    thread.join.assert_called_once_with(timeout=3)
    assert link._loop is loop and link._thread is thread
    thread.is_alive.return_value = False
    link.stop()
    assert link._loop is None and link._thread is None


def test_ensure_rejects_restart_while_stop_is_joining(monkeypatch):
    link = DirectLink()
    old_loop = link._ensure_loop()
    old_thread = link._thread
    joined, release = threading.Event(), threading.Event()
    original_join = old_thread.join
    errors = []
    def gated_join(timeout=None):
        original_join(timeout)
        joined.set()
        assert release.wait(2)
    monkeypatch.setattr(old_thread, 'join', gated_join)
    def stop():
        try:
            link.stop()
        except BaseException as exc:
            errors.append(exc)
    stopper = threading.Thread(target=stop)
    stopper.start()
    extra = None
    try:
        assert joined.wait(1)
        assert old_loop.is_closed()
        with pytest.raises(LinkError):
            extra = (link._ensure_loop(), link._thread)
    finally:
        release.set()
        stopper.join(2)
        if extra is not None:
            loop, thread = extra
            loop.call_soon_threadsafe(loop.stop)
            thread.join(2)
    assert not errors and not stopper.is_alive()
    assert link._loop is None and link._thread is None
    link._ensure_loop()
    link.stop()


def test_concurrent_ensure_creates_only_one_owned_loop(monkeypatch):
    link = DirectLink()
    original_new = asyncio.new_event_loop
    creating, release = threading.Event(), threading.Event()
    created, results, errors = [], [], []
    def new_loop():
        loop = original_new()
        created.append(loop)
        if len(created) == 1:
            creating.set()
            assert release.wait(2)
        return loop
    monkeypatch.setattr(asyncio, 'new_event_loop', new_loop)
    def ensure():
        try:
            results.append(link._ensure_loop())
        except BaseException as exc:
            errors.append(exc)
    first = threading.Thread(target=ensure)
    second = threading.Thread(target=ensure)
    first.start()
    assert creating.wait(1)
    second.start()
    release.set()
    first.join(2)
    second.join(2)
    try:
        assert not errors
        assert len(created) == 1
        assert results == [created[0], created[0]]
    finally:
        link.stop()
        for loop in created:
            if not loop.is_closed():
                loop.call_soon_threadsafe(loop.stop)


def test_ensure_on_owned_loop_during_stop_does_not_wait_for_join(monkeypatch):
    link = DirectLink()
    loop = link._ensure_loop()
    old_thread = link._thread
    joining, release = threading.Event(), threading.Event()
    original_join = old_thread.join
    original_stop = loop.stop
    monkeypatch.setattr(loop, 'stop', lambda: None)
    def gated_join(timeout=None):
        joining.set()
        assert release.wait(2)
        monkeypatch.setattr(loop, 'stop', original_stop)
        loop.call_soon_threadsafe(original_stop)
        original_join(timeout)
    monkeypatch.setattr(old_thread, 'join', gated_join)
    errors = []
    def stop():
        try:
            link.stop()
        except BaseException as exc:
            errors.append(exc)
    stopper = threading.Thread(target=stop)
    stopper.start()
    async def ensure_inside():
        with pytest.raises(LinkError):
            link._ensure_loop()
    try:
        assert joining.wait(1)
        asyncio.run_coroutine_threadsafe(ensure_inside(), loop).result(1)
    finally:
        release.set()
        stopper.join(2)
    assert not errors and not stopper.is_alive()


def test_run_rejected_during_stop_closes_unscheduled_coroutine():
    import inspect
    link = DirectLink()
    link._loop_stopping = True
    async def operation():
        return True
    coro = operation()
    with pytest.raises(LinkError):
        link._run(coro, 1)
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED


def test_stop_timeout_rejects_ensure_until_successful_retry():
    from unittest.mock import Mock
    link = DirectLink()
    loop, thread = Mock(), Mock()
    link._loop, link._thread = loop, thread
    loop.is_closed.return_value = False
    thread.is_alive.return_value = True
    with pytest.raises(LinkError):
        link.stop()
    with pytest.raises(LinkError):
        link._ensure_loop()
    thread.is_alive.return_value = False
    loop.is_closed.return_value = True
    link.stop()
    assert not link._loop_stopping
    assert link._loop is None and link._thread is None
