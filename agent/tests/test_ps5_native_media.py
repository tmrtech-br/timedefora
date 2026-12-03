import asyncio
from types import SimpleNamespace

import pytest

from remoteplay.psn.media import open_ps4_media, stream_options
from remoteplay.psn.play_session import RemotePlaySessionError
from pyremoteplay.session import Session


def test_ps5_forces_conservative_profile():
    assert stream_options('1080p', 60, 20000, platform='PS5') == {
        'resolution': '720p', 'fps': 30, 'quality': 'medium'}
    assert stream_options('540p', 60, 10000)['fps'] == 60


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
