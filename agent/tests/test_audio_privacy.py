"""#290: isolamento de audio e limpeza de loopback, sem hardware ou captura real."""
import asyncio
import ctypes
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection

from consoleagent import webrtc


@pytest.mark.parametrize('has_audio', [False, True])
def test_session_never_falls_back_to_global_audio(monkeypatch, caplog, has_audio):
    fallback = Mock(side_effect=AssertionError('captura global proibida'))
    monkeypatch.setattr(webrtc, 'make_audio_track', fallback)

    async def run():
        hub = webrtc.WebRtcHub(audio=True)
        hub.ice = []
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        audio = AudioStreamTrack() if has_audio else None
        link = SimpleNamespace(running=False, video_frame=lambda: None,
                               audio_track=lambda: audio)
        try:
            peer.addTransceiver('video', direction='recvonly')
            peer.addTransceiver('audio', direction='recvonly')
            # Oferta sem coleta ICE; resposta sem STUN/TURN e sem enviar midia.
            offer = await peer.createOffer()
            _, message = await hub.answer('offline', 'session',
                                          {'type': offer.type, 'sdp': offer.sdp}, link)
            assert hub.peers['offline']['audio'] is audio
            senders = hub.peers['offline']['pc'].getSenders()
            assert [s.track for s in senders if s.track and s.track.kind == 'audio'] == ([audio] if has_audio else [])
            if not has_audio:
                assert 'audio indisponivel no link' in message
                assert 'event=audio.unavailable motivo=link_sem_audio' in caplog.text
            fallback.assert_not_called()
        finally:
            await peer.close()
            await hub.close('offline')
            closing = [e['closing_task'] for entries in hub._closing.values() for e in entries]
            if closing:
                await asyncio.gather(*closing)

    asyncio.run(run())


def test_loopback_disabled_by_default(monkeypatch):
    speaker = Mock(side_effect=AssertionError('captura global proibida'))
    monkeypatch.setitem(sys.modules, 'soundcard', SimpleNamespace(default_speaker=speaker))
    assert webrtc.make_audio_track() is None
    speaker.assert_not_called()


@pytest.mark.parametrize('hresult,broken', [(0, False), (1, False), (0, True), (-2147417850, False)])
def test_loopback_com_cleanup_and_join(monkeypatch, hresult, broken):
    thread = Mock()
    thread.is_alive.return_value = False
    monkeypatch.setattr(webrtc.threading, 'Thread', Mock(return_value=thread))
    ole = SimpleNamespace(CoInitializeEx=Mock(return_value=hresult), CoUninitialize=Mock())
    monkeypatch.setattr(ctypes, 'windll', SimpleNamespace(ole32=ole), raising=False)
    monkeypatch.setattr(webrtc.winutil, 'IS_WIN', True)
    sc = SimpleNamespace(default_speaker=Mock(side_effect=RuntimeError('offline')))
    monkeypatch.setitem(sys.modules, 'soundcard', sc)
    track = webrtc.make_audio_track(allow_global_loopback=True)
    if not broken:
        track._run = False
        sc.default_speaker.side_effect = None
        sc.default_speaker.return_value = SimpleNamespace(name='fake')
        recorder = Mock()
        recorder.__enter__ = Mock(return_value=recorder)
        recorder.__exit__ = Mock(return_value=False)
        sc.get_microphone = Mock(return_value=SimpleNamespace(recorder=lambda **kw: recorder))
    track._reader()
    assert ole.CoUninitialize.call_count == (1 if hresult in (0, 1) else 0)
    if hresult < 0:
        sc.default_speaker.assert_not_called()
    track.stop()
    thread.join.assert_called_once_with(timeout=1.0)
    assert track.readyState == 'ended'


def test_loopback_stop_reports_stuck_reader(monkeypatch, caplog):
    thread = Mock()
    thread.is_alive.return_value = True
    monkeypatch.setattr(webrtc.threading, 'Thread', Mock(return_value=thread))
    monkeypatch.setitem(sys.modules, 'soundcard', SimpleNamespace())
    track = webrtc.make_audio_track(allow_global_loopback=True)
    track.stop()
    thread.join.assert_called_once_with(timeout=1.0)
    assert 'event=audio.loopback_stop_timeout' in caplog.text


def test_loopback_real_thread_exits_and_releases_com_on_reader_thread(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    com_threads = []

    def initialize(*args):
        com_threads.append(threading.get_ident())
        return 0

    ole = SimpleNamespace(CoInitializeEx=initialize,
                          CoUninitialize=lambda: com_threads.append(threading.get_ident()))
    monkeypatch.setattr(ctypes, 'windll', SimpleNamespace(ole32=ole), raising=False)
    monkeypatch.setattr(webrtc.winutil, 'IS_WIN', True)

    def speaker():
        entered.set()
        release.wait(timeout=1)
        raise RuntimeError('fim da captura simulada')

    monkeypatch.setitem(sys.modules, 'soundcard', SimpleNamespace(default_speaker=speaker))
    track = webrtc.make_audio_track(allow_global_loopback=True)
    try:
        assert entered.wait(timeout=1)
    finally:
        release.set()
        track.stop()
    assert not track._thread.is_alive()
    assert len(com_threads) == 2
    assert com_threads[0] == com_threads[1] != threading.get_ident()
