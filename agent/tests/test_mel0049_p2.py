import asyncio
from types import SimpleNamespace

import pytest

from remoteplay import couch
from remoteplay.psn.play_session import Ps4Control, RemotePlaySessionError


def test_timeout_rejects_late_acceptance_and_new_join():
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = None
        control.cipher = SimpleNamespace(encrypt=lambda x: x, decrypt=lambda x: x)
        control.channel = SimpleNamespace(closed=False, transport=object(), _pending={})

        async def send(_):
            pass

        control.channel.send_ctrl = send
        control._reader = asyncio.create_task(asyncio.Event().wait())
        try:
            with pytest.raises(TimeoutError):
                await control.request_guest(bytes(8), .01)
            control.frame = couch.frame(couch.JOIN_PS5_REPLY, b'\x01\x00')
            await control._consume()
            assert not control.seat_accepted
            with pytest.raises(RemotePlaySessionError):
                await control.send_couch(*couch.user_join(1, bytes(8)))
        finally:
            control._reader.cancel()
            await asyncio.gather(control._reader, return_exceptions=True)
    asyncio.run(run())


def test_concurrent_join_cannot_pass_pending_send():
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = asyncio.Queue()
        control.cipher = SimpleNamespace(encrypt=lambda x: x)
        entered, release = asyncio.Event(), asyncio.Event()
        async def send(_):
            entered.set()
            await release.wait()
        control.channel = SimpleNamespace(closed=False, transport=object(), _pending={}, send_ctrl=send)
        first = asyncio.create_task(control.send_couch(*couch.user_join(1, bytes(8))))
        await entered.wait()
        with pytest.raises(RemotePlaySessionError):
            await control.send_couch(*couch.user_join(1, bytes(8)))
        release.set()
        await first
    asyncio.run(run())


def test_guest_loss_wakes_monitor_without_touching_primary():
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = asyncio.Queue()
        control.seat_accepted = True
        control.cipher = SimpleNamespace(decrypt=lambda value: value)
        control._reader = asyncio.create_task(asyncio.Event().wait())
        monitor = asyncio.create_task(control.wait_guest_loss())
        try:
            control.frame = couch.frame(couch.DROPPED, b'\x01')
            await control._consume()
            assert await asyncio.wait_for(monitor, 1) == 'seat_dropped'
            assert not control.seat_accepted
            assert not control._reader.done()
        finally:
            control._reader.cancel()
            await asyncio.gather(control._reader, return_exceptions=True)
    asyncio.run(run())


def test_dropped_guest_can_recover_only_after_leave_ack():
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = asyncio.Queue()
        control.seat_accepted = False
        control.cipher = SimpleNamespace(encrypt=lambda value: value, decrypt=lambda value: value)
        async def send(_):
            control.frame = couch.frame(couch.LEAVE_REPLY, b'\x01\x00')
            await control._consume()
        control.channel = SimpleNamespace(closed=False, transport=object(), _pending={}, send_ctrl=send)
        control._reader = asyncio.create_task(asyncio.Event().wait())
        try:
            with pytest.raises(RemotePlaySessionError):
                await control.leave_guest(.5)
            control._join_pending = True
            with pytest.raises(RemotePlaySessionError):
                await control.leave_guest(.5, allow_lost=True)
            control._join_pending = False
            await control.leave_guest(.5, allow_lost=True)
            assert not control.seat_accepted and not control._join_uncertain
        finally:
            control._reader.cancel()
            await asyncio.gather(control._reader, return_exceptions=True)
    asyncio.run(run())


def test_leave_blocks_input_before_send_completes():
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = asyncio.Queue()
        control.seat_accepted = True
        control.cipher = SimpleNamespace(encrypt=lambda x: x)
        entered, release = asyncio.Event(), asyncio.Event()
        async def send(_):
            entered.set()
            await release.wait()
        control.channel = SimpleNamespace(closed=False, transport=object(), _pending={}, send_ctrl=send)
        control._reader = asyncio.create_task(asyncio.Event().wait())
        first = asyncio.create_task(control.leave_guest(.05))
        try:
            await entered.wait()
            assert not control.seat_accepted
            with pytest.raises(RemotePlaySessionError):
                await control.leave_guest(.05)
            release.set()
            with pytest.raises(TimeoutError):
                await first
            assert control._join_uncertain
        finally:
            control._reader.cancel()
            await asyncio.gather(control._reader, return_exceptions=True)
    asyncio.run(run())


@pytest.mark.parametrize('status', [0, 1, None])
def test_leave_requires_success_confirmation(status):
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = asyncio.Queue()
        control.seat_accepted = True
        control.cipher = SimpleNamespace(encrypt=lambda x: x, decrypt=lambda x: x)
        async def send(_):
            if status is not None:
                control.frame = couch.frame(couch.LEAVE_REPLY, bytes([1, status]))
                await control._consume()
        control.channel = SimpleNamespace(closed=False, transport=object(), _pending={}, send_ctrl=send)
        control._reader = asyncio.create_task(asyncio.Event().wait())
        try:
            if status == 0:
                await control.leave_guest(.5)
                assert not control.seat_accepted
            else:
                with pytest.raises((TimeoutError, RemotePlaySessionError)):
                    await control.leave_guest(.01)
                assert control._join_uncertain and not control.seat_accepted
                with pytest.raises(RemotePlaySessionError):
                    await control.send_couch(*couch.user_join(1, bytes(8)))
        finally:
            control._reader.cancel()
            await asyncio.gather(control._reader, return_exceptions=True)
    asyncio.run(run())
