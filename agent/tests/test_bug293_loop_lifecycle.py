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
