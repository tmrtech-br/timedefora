import asyncio
from types import SimpleNamespace

import pytest

from pyremoteplay.controller import Controller
from pyremoteplay.stream_packets import ControllerState, FeedbackEvent, FeedbackHeader, FeedbackPacket
from remoteplay import couch
from remoteplay.psn.play_session import Ps4Control


def test_packets_solo_and_guest_vectors():
    def event(seat):
        obj = FeedbackEvent(FeedbackEvent.Type.CROSS, is_active=True, seat=seat)
        data = bytearray(obj.length)
        obj.pack(data)
        return bytes(data)
    assert event(0) == bytes.fromhex('8088ff')
    assert event(1) == bytes.fromhex('8188ff')
    baseline = FeedbackPacket(FeedbackHeader.Type.STATE, sequence=7, host_type='PS5').bytes()
    explicit = FeedbackPacket(FeedbackHeader.Type.STATE, sequence=7, host_type='PS5', seat=0).bytes()
    guest = FeedbackPacket(FeedbackHeader.Type.STATE, sequence=7, host_type='PS5', seat=1).bytes()
    assert baseline == explicit == bytes.fromhex('060007000000000000000000a0ff7fff7fff7fff7f9999ff7ffef7ef1f0000000000000000000001')
    assert baseline[12] == 0xa0 and guest[12] == 0xa1
    assert baseline[:12] == guest[:12] and baseline[13:] == guest[13:]
    assert couch.user_join(1, bytes(range(8))) == (0x68, bytes(range(8)) + b'\x01\x03' + bytes(6))
    assert couch.pad_leave(1) == (9, b'\x01')
    assert couch.parse(0x8068, b'\x01\x00') == couch.Reply(0x8068, 1, 0)
    assert couch.controller_connection(1, True, couch.DS4) == bytes.fromhex('0815b20106080110011802')


def test_shared_event_and_state_sequences():
    sent = []
    stream = SimpleNamespace(send_feedback=lambda *a, **kw: sent.append((a, kw)), control_trace=None)
    session = SimpleNamespace(stream=stream, is_stopped=False, is_ready=True, type='PS5')
    c = Controller(session)
    assert c._button(FeedbackEvent.Type.CROSS, 'press')
    assert c.send_seat_event(1, FeedbackEvent.Type.CIRCLE, True)
    assert sent[1][0][1] == 1
    assert sent[1][1]['data'] == bytes.fromhex('8189ff8088ff')
    c.update_sticks()
    c.send_seat_state(1, ControllerState())
    assert sent[-2][0][1] == 0 and sent[-1][0][1] == 1
    with pytest.raises(ValueError):
        c.send_seat_event(1, FeedbackEvent.Type.PS, True)
    c.disconnect()


def test_full_queue_does_not_advance_cipher():
    class Cipher:
        count = 0
        def encrypt(self, payload):
            self.count += 1
            return payload
    class Channel:
        closed = False
        transport = object()
        _pending = {i: None for i in range(16)}
        sent = []
        async def send_ctrl(self, data):
            self.sent.append(data)
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.channel = Channel()
        control.cipher = Cipher()
        control.couch_replies = asyncio.Queue()
        with pytest.raises(BufferError):
            await control.send_couch(*couch.user_join(1, bytes(8)))
        assert control.cipher.count == 0 and not control.channel.sent
        control.channel._pending.pop(0)
        await control.send_couch(*couch.user_join(1, bytes(8)))
        assert control.cipher.count == 1
        assert control.channel.sent == [couch.frame(*couch.user_join(1, bytes(8)))]
    asyncio.run(run())


def test_real_cipher_queue_full_preserves_next_frame():
    from pyremoteplay.crypt import SessionCipher
    class Channel:
        closed = False
        transport = object()
        def __init__(self):
            self._pending = dict.fromkeys(range(16))
            self.sent = []
        async def send_ctrl(self, data):
            self.sent.append(data)
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.channel = Channel()
        control.cipher = SessionCipher('PS5', bytes(16), bytes(16))
        control.couch_replies = asyncio.Queue()
        kind, payload = couch.user_join(1, bytes(8))
        with pytest.raises(BufferError):
            await control.send_couch(kind, payload)
        assert control.cipher.enc_counter == 0
        control.channel._pending.pop(0)
        await control.send_couch(kind, payload)
        reference = SessionCipher('PS5', bytes(16), bytes(16))
        assert control.channel.sent == [couch.frame(kind, reference.encrypt(payload))]
        assert control.cipher.enc_counter == 1
    asyncio.run(run())


def test_receive_seat_reply_and_ps4_guard():
    class Cipher:
        def decrypt(self, value):
            return value
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS4'
        with pytest.raises(ConnectionError):
            control.enable_couch()
        control.platform = 'PS5'
        control.couch_replies = None
        control.cipher = Cipher()
        replies = control.enable_couch()
        control.frame = couch.frame(couch.JOIN_PS5_REPLY, b'\x01\x00')
        await control._consume()
        assert replies.get_nowait() == couch.Reply(couch.JOIN_PS5_REPLY, 1, 0)
    asyncio.run(run())


def test_control_without_initializer_starts_with_couch_disabled():
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        assert control.couch_replies is None
        queue = control.enable_couch()
        assert control.couch_replies is queue
        assert queue.empty()
    asyncio.run(run())

@pytest.mark.parametrize('payload', [b'', b'\x00\x00', b'\x01'])
def test_bad_seat_reply_does_not_stop_parser(payload):
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = asyncio.Queue()
        control.cipher = SimpleNamespace(decrypt=lambda value: value)
        control.identifier = None
        control.frame = couch.frame(couch.JOIN_PS5_REPLY, payload) + couch.frame(0x33, b'\x00' + b'A' * 24)
        await control._consume()
        assert control.identifier == b'A' * 24
        assert control.couch_replies.empty()
    asyncio.run(run())


def test_full_seat_reply_queue_does_not_stop_parser():
    async def run():
        control = object.__new__(Ps4Control)
        control.platform = 'PS5'
        control.couch_replies = asyncio.Queue(maxsize=1)
        control.couch_replies.put_nowait('existing')
        control.cipher = SimpleNamespace(decrypt=lambda value: value)
        control.identifier = None
        control.frame = couch.frame(couch.JOIN_PS5_REPLY, b'\x01\x00') + couch.frame(0x33, b'\x00' + b'A' * 24)
        await control._consume()
        assert control.identifier == b'A' * 24
        assert control.couch_replies.get_nowait() == 'existing'
    asyncio.run(run())
