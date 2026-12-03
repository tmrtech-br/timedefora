import asyncio
import base64
import struct
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from remoteplay.psn.media import open_ps4_media, stream_options
from remoteplay.psn.play_session import Ps4Control, RemotePlaySessionError
from pyremoteplay.session import Session


def test_ps5_forces_conservative_profile():
    assert stream_options('1080p', 60, 20000, platform='PS5') == {
        'resolution': '720p', 'fps': 30, 'quality': 'medium'}
    assert stream_options('540p', 60, 10000)['fps'] == 60


@pytest.mark.asyncio
@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
@pytest.mark.parametrize('payload,valid', [
    (None, False),
    (b'A1b2C3d4E5f6G7h8', False),
    (b'A' * 23, False),
    (b'A1' * 12, True),
    (b'Z' * 79, True),
    (b'A' * 80, False),
    (b'A' * 23 + b'!', False),
], ids=['absent', 'bench-16', 'short-23', 'valid-24', 'valid-79', 'long-80', 'non-alnum'])
async def test_control_session_id_reaches_media_or_uses_fallback(monkeypatch, platform, payload, valid):
    # Exercita o parser real de 0x33 sem leitor, rede ou cifra de console.
    control = object.__new__(Ps4Control)
    control.identifier = None
    data = b'\x10' + payload if payload is not None else b''
    control.frame = struct.pack('!IH2x', len(data), 0x33) + data if data else b''
    control.cipher = SimpleNamespace(decrypt=lambda value: value)
    await control._consume()
    assert control.identifier == (payload if valid else None)

    async def start(session, transport, endpoint, cipher, identifier, **kwargs):
        assert identifier == (payload if valid else b'12345' + base64.b64encode(b'\x01' * 48))
        assert kwargs == ({'host_type': 'PS5'} if platform == 'PS5' else {})

    class FakeSession:
        is_stopped = False
        def __init__(self, *args, **kwargs):
            self._thread_executor = Mock()
        start_negotiated_stream = start
        def stop(self):
            self.is_stopped = True

    token_bytes = Mock(return_value=b'\x01' * 48)
    monkeypatch.setattr('remoteplay.psn.media.secrets.token_bytes', token_bytes)
    monkeypatch.setattr('remoteplay.psn.media.time', SimpleNamespace(monotonic=lambda: 12345.0))
    monkeypatch.setattr('remoteplay.psn.media.Session', FakeSession)
    monkeypatch.setattr('remoteplay.psn.media.control_probe_responder', lambda *args: None)
    raw = Mock()
    raw.is_closing.return_value = False
    receiver = SimpleNamespace(latest_video=object(), audio_snapshot=lambda: [object()])
    async with open_ps4_media(SimpleNamespace(transport=raw), {'addr': '192.0.2.10', 'port': 9296},
                              {}, {}, None, control.identifier, receiver, platform=platform) as session:
        assert not session.is_stopped
    if valid:
        token_bytes.assert_not_called()
    else:
        token_bytes.assert_called_once_with(48)
    assert session.is_stopped
    raw.close.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
async def test_platform_reaches_media_handshake(monkeypatch, platform):
    seen = []
    class Stream:
        def __init__(self, session, *args, **kw):
            seen.append(session.type)
        async def async_connect(self, *a): pass
        def stop(self): pass
    monkeypatch.setattr('pyremoteplay.session.RPStream', Stream)
    s = Session('192.0.2.10', {}, loop=asyncio.get_running_loop())
    try:
        await s.start_negotiated_stream(None, ('192.0.2.10', 9296), None, b'synthetic', host_type=platform)
        assert seen == [platform] and s.type == platform
    finally:
        s.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('audio,success', [(False, False), (True, True)])
async def test_ps5_requires_audio_and_video_and_closes(monkeypatch, audio, success):
    stopped = []
    types = []
    class FakeSession:
        is_stopped = False
        error = ''
        def __init__(self, *a, **kw):
            from concurrent.futures import ThreadPoolExecutor
            self._thread_executor = ThreadPoolExecutor()
        async def start_negotiated_stream(self, *a, **kw): types.append(kw['host_type'])
        def stop(self): stopped.append(True)
    class Udp:
        from unittest.mock import Mock
        transport = Mock()
        transport.is_closing.return_value = False
        async def receive_peer_packet(self): await asyncio.Future()
    monkeypatch.setattr('remoteplay.psn.media.Session', FakeSession)
    monkeypatch.setattr('remoteplay.psn.media.control_probe_responder', lambda *a: None)
    receiver = SimpleNamespace(latest_video=object(), audio_snapshot=lambda: [object()] if audio else [])
    async def run():
        async with open_ps4_media(Udp(), {'addr':'192.0.2.10','port':9296}, {}, {}, None, b'id', receiver,
                                  platform='PS5', timeout=.02):
            assert success
    if success:
        await run()
    else:
        with pytest.raises(RemotePlaySessionError, match='áudio'):
            await run()
    assert types == ['PS5'] and stopped == [True]


@pytest.mark.parametrize('platform,version', [('PS4',9),('PS5',12)])
def test_actual_big_handshake_version_and_sensitive_logging(monkeypatch,platform,version):
    from pyremoteplay.stream import RPStream
    captured=[]
    dumps=[]
    def big(**kw):
        captured.append(kw)
        return b'synthetic-handshake'
    monkeypatch.setattr('pyremoteplay.stream.ProtoHandler.big_payload',big)
    monkeypatch.setattr('pyremoteplay.stream.log_bytes',lambda *a:dumps.append(a))
    stream=SimpleNamespace(_session=SimpleNamespace(type=platform,session_id=b'SECRET',ps5_psn_native=platform=='PS5'),
                           _is_test=False,_ecdh=SimpleNamespace(handshake_key=b'key',public_key=b'pub',public_sig=b'sig'),
                           _format_launch_spec=lambda key:b'spec',send_data=lambda *a:None)
    RPStream._send_big(stream)
    assert captured[0]['client_version']==version
    assert not dumps if platform=='PS5' else dumps


def test_ps5_buttons_and_analogs_use_existing_feedback(monkeypatch):
    from consoleagent.links import DirectPad
    from pyremoteplay.controller import Controller
    from pyremoteplay.stream import RPStream
    from pyremoteplay.stream_packets import FeedbackHeader
    sent=[]
    class Packet:
        def __init__(self,kind,**kw): sent.append((kind,kw))
        def bytes(self,*a): return b'packet'
    monkeypatch.setattr('pyremoteplay.stream.FeedbackPacket',Packet)
    session=SimpleNamespace(type='PS5',is_ready=True,is_stopped=False)
    stream=SimpleNamespace(_session=session,_cipher=None,_protocol=None,stop_event=asyncio.Event(),send=lambda data:None)
    stream._send_feedback=lambda *a,**kw:RPStream._send_feedback(stream,*a,**kw)
    stream.send_feedback=lambda *a,**kw:RPStream.send_feedback(stream,*a,**kw)
    session.stream=stream
    controller=Controller(session)
    pad=DirectPad(controller)
    pad.apply({'type':'button','name':'cross','pressed':True})
    pad.apply({'type':'axis','name':'right_x','value':.75})
    controller.update_sticks()
    pad.reset()
    controller.update_sticks()
    assert all(kw['host_type']=='PS5' for _,kw in sent)
    assert any(kind==FeedbackHeader.Type.EVENT for kind,_ in sent)
    states=[kw['state'] for kind,kw in sent if kind==FeedbackHeader.Type.STATE]
    assert states[0].right.x>0 and states[-1].right.x==0
