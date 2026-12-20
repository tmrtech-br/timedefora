"""Fechamento offline: falhas terminais e retry limitado, sem hardware."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent.webrtc import WebRtcHub


@pytest.fixture
def deadline(monkeypatch):
    original = asyncio.wait_for

    async def short(awaitable, timeout):
        # 50ms/250ms preservam a razao 1:5 acima do tick de 15.625ms do agendador do Windows.
        return await original(awaitable, .05 if timeout == 5 else .25 if timeout == 20 else timeout)

    monkeypatch.setattr(asyncio, 'wait_for', short)


@pytest.mark.asyncio
async def test_control_failure_retries_real_stop_then_succeeds():
    hub = WebRtcHub()
    control = Mock(stop=AsyncMock(side_effect=[OSError('transiente'), None]))
    entry = dict(session_id='s', pc=Mock(close=AsyncMock()), video=None, audio=None, control=control)
    hub.peers['c'] = entry
    with pytest.raises(OSError):
        await hub.confirm_closed('c')
    await hub.confirm_closed('c')
    assert control.stop.await_count == 2
    assert not hub.peers and not hub._closing


@pytest.mark.asyncio
async def test_control_failure_stops_at_explicit_terminal_state():
    hub = WebRtcHub()
    control = Mock(stop=AsyncMock(side_effect=OSError('persistente')))
    pc = Mock(close=AsyncMock())
    entry = dict(session_id='s', pc=pc, video=None, audio=None, control=control)
    hub.peers['c'] = entry
    for _ in range(3):
        with pytest.raises(OSError):
            await hub.confirm_closed('c')
    for _ in range(2):
        with pytest.raises(RuntimeError, match='controle.*terminal'):
            await hub.confirm_closed('c')
    assert control.stop.await_count == 3
    assert entry['control_stop_terminal'] is True
    assert hub.peers['c'] is entry
    pc.close.assert_not_called()


@pytest.mark.asyncio
async def test_disposal_failure_is_terminal_without_repeating_partial_ice_stop(deadline):
    hub = WebRtcHub()
    released = asyncio.Event()
    ice = Mock(stop=AsyncMock(side_effect=OSError('parcial')))
    transport = Mock(stop=AsyncMock(), transport=ice)
    pc = Mock(close=AsyncMock(side_effect=released.wait), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
    entry = dict(session_id='s', pc=pc, video=None, audio=None)
    hub.peers['c'] = entry
    try:
        with pytest.raises(RuntimeError, match='Falha ao descartar'):
            await hub.confirm_closed('c')
        for _ in range(2):
            with pytest.raises(RuntimeError, match='descarte.*terminal'):
                await hub.confirm_closed('c')
        assert entry['transport_disposal_terminal'] is True
        assert entry in hub._closing['c']
        assert not entry['peer_close_task'].done()
        ice.stop.assert_awaited_once()
        pc.close.assert_awaited_once()
    finally:
        released.set()
        await entry['peer_close_task']
        await asyncio.gather(entry['closing_task'], return_exceptions=True)


@pytest.mark.asyncio
async def test_successful_disposal_keeps_peer_and_lease_until_original_close_finishes(deadline):
    hub = WebRtcHub()
    released = asyncio.Event()
    transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
    pc = Mock(close=AsyncMock(side_effect=released.wait), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
    lease = Mock()
    entry = dict(session_id='s', pc=pc, video=None, audio=None, resource_lease=lease)
    hub.peers['c'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry in hub._closing['c']
        original = entry['peer_close_task']
        assert not original.done()
        lease.release.assert_not_called()
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry['peer_close_task'] is original and not original.cancelled()
    finally:
        released.set()
        await hub.confirm_closed('c')
    assert not hub._closing
    lease.release.assert_called_once()
    pc.close.assert_awaited_once()
    transport.stop.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure_type', [OSError, asyncio.CancelledError])
async def test_peer_failure_after_disposal_is_terminal_without_retry(deadline, caplog, failure_type):
    hub = WebRtcHub()
    released = asyncio.Event()

    async def close():
        await released.wait()
        raise failure_type('detalhe privado simulado')

    transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
    pc = Mock(close=AsyncMock(side_effect=close), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
    lease = Mock()
    entry = dict(session_id='s', pc=pc, video=None, audio=None, resource_lease=lease)
    hub.peers['peer-r1'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('peer-r1')
        assert entry['transport_disposal'].done()
        assert entry['transport_disposal'].exception() is None
        original, closing = entry['peer_close_task'], entry['closing_task']
        assert not original.done()
        released.set()
        expected = RuntimeError if failure_type is asyncio.CancelledError else failure_type
        with pytest.raises(expected) as caught:
            await hub.confirm_closed('peer-r1')
        assert type(caught.value) is expected
        assert entry['peer_close_terminal'] is True
        for _ in range(3):
            with pytest.raises(RuntimeError, match='peer.*terminal'):
                await hub.confirm_closed('peer-r1')
        assert entry['closing_task'] is closing
        assert entry['peer_close_task'] is original
        assert entry in hub._closing['peer-r1']
        assert original.cancelled() is (failure_type is asyncio.CancelledError)
        lease.release.assert_not_called()
        pc.close.assert_awaited_once()
        transport.stop.assert_awaited_once()
        transport.transport.stop.assert_awaited_once()
        errors = [r for r in caplog.records if r.levelname == 'ERROR']
        assert len(errors) == 1
        assert 'card=291' in errors[0].getMessage()
        assert 'peer=peer-r1' in errors[0].getMessage()
        assert f'motivo={failure_type.__name__}' in errors[0].getMessage()
        assert 'detalhe privado' not in errors[0].getMessage()
    finally:
        released.set()
        await asyncio.gather(entry['closing_task'], entry['peer_close_task'], return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure_type', [OSError, asyncio.CancelledError, TimeoutError])
async def test_immediate_peer_failure_retains_retry_and_logs_once(caplog, failure_type):
    hub = WebRtcHub()
    pc = Mock(close=AsyncMock(side_effect=failure_type('detalhe privado')))
    lease = Mock()
    entry = dict(session_id='s', pc=pc, video=None, audio=None, resource_lease=lease)
    hub.peers['immediate'] = entry
    expected = RuntimeError if failure_type is asyncio.CancelledError else failure_type
    with pytest.raises(expected) as caught:
        await hub.confirm_closed('immediate')
    assert type(caught.value) is expected
    original = entry['peer_close_task']
    closing = entry['closing_task']
    for attempt in range(5):
        with pytest.raises(expected) as caught:
            await hub.confirm_closed('immediate')
        assert type(caught.value) is expected
        assert entry['peer_close_task'] is not original
        assert pc.close.await_count == attempt + 2
        # No autonomous retry runs after returning the failure.
        await asyncio.sleep(0)
        assert pc.close.await_count == attempt + 2
    assert 'immediate' not in hub.peers
    assert entry in hub._closing['immediate']
    assert not entry.get('peer_close_terminal')
    assert entry['closing_task'] is not closing
    assert 'transport_disposal' not in entry
    lease.release.assert_not_called()
    records = [r for r in caplog.records if r.levelname in ('WARNING', 'ERROR')]
    assert len(records) == 1
    assert records[0].levelname == 'ERROR'
    assert f'motivo={failure_type.__name__}' in records[0].getMessage()
    assert 'detalhe privado' not in records[0].getMessage()
    entry['resource_watchdog'].cancel()


@pytest.mark.asyncio
async def test_successful_peer_close_has_no_error_log(caplog):
    hub = WebRtcHub()
    pc = Mock(close=AsyncMock())
    hub.peers['ok'] = dict(session_id='s', pc=pc, video=None, audio=None)
    await hub.confirm_closed('ok')
    assert not hub.peers and not hub._closing
    pc.close.assert_awaited_once()
    assert not [r for r in caplog.records if r.levelname in ('WARNING', 'ERROR')]


@pytest.mark.asyncio
async def test_slow_close_times_out_once_without_restarting_peer(deadline, caplog, monkeypatch):
    wait_for = asyncio.wait_for
    expired = []

    async def record_timeout(awaitable, timeout):
        try:
            return await wait_for(awaitable, timeout)
        except TimeoutError:
            expired.append(timeout)
            raise

    monkeypatch.setattr(asyncio, 'wait_for', record_timeout)
    hub = WebRtcHub()
    released = asyncio.Event()
    transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
    pc = Mock(close=AsyncMock(side_effect=released.wait), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
    entry = dict(session_id='s', pc=pc, video=None, audio=None)
    hub.peers['slow'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('slow')
        assert expired.count(5) == 1  # Only the original pc.close deadline expires.
        assert expired.count(20) == 1  # The caller gets one bounded wait failure.
        assert not entry.get('peer_close_terminal')
        transport.stop.assert_awaited_once()
        pc.close.assert_awaited_once()
        assert not entry['peer_close_task'].cancelled()
    finally:
        released.set()
        await hub.confirm_closed('slow')
    assert not hub._closing
    assert not [r for r in caplog.records if r.levelname in ('WARNING', 'ERROR')]


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel_target', ['caller', 'closing', 'closing_and_peer'])
async def test_external_cancellation_is_not_converted_to_peer_error(cancel_target):
    hub = WebRtcHub()
    started = asyncio.Event()
    released = asyncio.Event()

    async def close():
        started.set()
        await released.wait()

    pc = Mock(close=AsyncMock(side_effect=close))
    entry = dict(session_id='s', pc=pc, video=None, audio=None)
    hub.peers['external'] = entry
    caller = asyncio.create_task(hub.confirm_closed('external'))
    await started.wait()
    try:
        if cancel_target == 'caller':
            caller.cancel()
        else:
            entry['closing_task'].cancel()
            if cancel_target == 'closing_and_peer':
                entry['peer_close_task'].cancel()
        with pytest.raises(asyncio.CancelledError) as caught:
            await caller
        assert type(caught.value) is asyncio.CancelledError
        if cancel_target != 'closing_and_peer':
            assert not entry['peer_close_task'].cancelled()
            assert not entry.get('peer_close_terminal')
    finally:
        released.set()
        await asyncio.gather(caller, entry['closing_task'], entry['peer_close_task'], return_exceptions=True)
        # confirm_closed may schedule a retry after a cancelled closing task.
        await asyncio.gather(entry['closing_task'], return_exceptions=True)
