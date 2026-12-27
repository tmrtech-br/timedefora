from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Thread
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent.video_encoder import FallbackSlots, ReservedSoftwareH264


def test_diagnostico_com_encoder_real_sem_hardware_preserva_classe_e_reserva(monkeypatch):
    from consoleagent.media_telemetry import ObservedEncoder, VideoDiagnostics, VideoTelemetry
    from consoleagent.video_encoder import PresetH264
    monkeypatch.setattr(PresetH264, 'encode', lambda self, frame, force_keyframe=False: ([b'fake'], 0))
    slots = FallbackSlots(1)
    raw = PresetH264(4000, 'medium')
    encoder = ReservedSoftwareH264(raw, slots, slots.reserve())
    metrics = VideoTelemetry()
    metrics.diagnostics = VideoDiagnostics()
    observed = ObservedEncoder(encoder, metrics)
    frame = SimpleNamespace(width=1280, height=720)
    assert observed.encode(frame) == ([b'fake'], 0)
    assert isinstance(raw, PresetH264)
    encoder.reset()
    assert slots.used == 0


class FakeEncoder:
    def __init__(self):
        self.target_bitrate = 1000
        self.opens = 0
        self.closed = 0
        self.fail = False
        self.keyframes = []
        self.codec = None
        self.max_bitrate = 6_000_000
        self.session_ceiling = 5_000_000

    def encode(self, frame, force_keyframe=False):
        if self.fail:
            raise RuntimeError('falha simulada')
        if frame != self.codec:
            self.codec = frame
            self.opens += 1
        self.keyframes.append(force_keyframe)
        return [b'fake'], 0

    def reset(self):
        self.closed += 1
        self.codec = None


def test_controle_n12_propagado_ao_encoder_software():
    from consoleagent.webrtc import n12_relay_ceiling
    slots = FallbackSlots(1)
    raw = FakeEncoder()
    raw.target_bitrate = 5_000_000
    encoder = ReservedSoftwareH264(raw, slots, slots.reserve())
    n12_relay_ceiling(encoder, 2000)
    assert raw.max_bitrate == 2_000_000
    assert raw.session_ceiling == 2_000_000
    assert raw.target_bitrate == 2_000_000
    encoder.n12_preallocated_slot = 'simulado'
    assert raw.n12_preallocated_slot == 'simulado'
    n12_relay_ceiling(encoder, None)
    assert raw.max_bitrate == 6_000_000
    assert raw.session_ceiling == 5_000_000
    encoder.reset()
    assert slots.used == 0


def test_fechamento_aguarda_codificacao_e_libera_uma_vez():
    started, finish, closed = Event(), Event(), Event()
    slots = FallbackSlots(1)
    raw = FakeEncoder()
    def encode(frame, force_keyframe=False):
        started.set()
        assert finish.wait(5)
        return [b'fake'], 0
    raw.encode = encode
    encoder = ReservedSoftwareH264(raw, slots, slots.reserve())
    worker = Thread(target=lambda: encoder.encode(None))
    worker.start()
    assert started.wait(5)
    closer = Thread(target=lambda: (encoder.reset(), closed.set()))
    closer.start()
    assert not closed.wait(0.05) and slots.used == 1
    finish.set()
    worker.join(5)
    closer.join(5)
    assert closed.is_set() and slots.used == 0
    encoder.reset()
    assert slots.used == 0


def test_descarte_web_rtc_preserva_encoder_ate_fechamento(monkeypatch):
    from consoleagent.webrtc import WebRtcHub
    original_wait_for = asyncio.wait_for
    async def short(awaitable, timeout):
        return await original_wait_for(awaitable, .05 if timeout == 5 else .25 if timeout == 20 else timeout)
    monkeypatch.setattr(asyncio, 'wait_for', short)

    async def scenario():
        hub = WebRtcHub()
        done = asyncio.Event()
        transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
        pc = Mock(close=AsyncMock(side_effect=done.wait), sctp=None)
        pc.getTransceivers.return_value = [SimpleNamespace(
            sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
        slots = FallbackSlots(1)
        lease = slots.reserve()
        raw = FakeEncoder()
        encoder = ReservedSoftwareH264(raw, slots, lease)
        entry = dict(session_id='s', pc=pc, video=None, audio=None,
                     fallback_lease=lease, n12_encoders=[encoder])
        hub.peers['c'] = entry
        try:
            with pytest.raises(TimeoutError):
                await hub.confirm_closed('c')
            assert entry['n12_encoders'] == [encoder] and slots.used == 1
        finally:
            done.set()
            await hub.confirm_closed('c')
        assert raw.closed == 1 and slots.used == 0
        lease.release()
        assert slots.used == 0
    asyncio.run(scenario())


@pytest.mark.parametrize('observed', [True, False])
def test_fabrica_web_rtc_reserva_software_ou_recusa_sem_observador(monkeypatch, observed):
    from collections import Counter
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from consoleagent import webrtc, h264_negotiation
    from consoleagent.config import N12Config
    from test_h264_main import main_codec

    config = N12Config(enabled=True)
    captured = {}
    async def admission(*args, **kwargs):
        return {'mode': 'software', 'slot': None, 'config': config, 'fps': 30,
                'profile': 'main', 'compatible': False, 'metrics': Counter()}
    async def sample():
        return 10, {'nvenc_pct': 90}, 0
    async def noop(*args):
        pass
    def observe(sender, metrics, factory):
        captured['factory'] = factory
        return observed
    monkeypatch.setattr(webrtc, 'n12_admission', admission)
    monkeypatch.setattr(webrtc, 'n12_host_sample', sample)
    monkeypatch.setattr(webrtc, 'observe_sender', observe)
    monkeypatch.setattr(h264_negotiation, 'enable_quality_for_connection',
                        lambda *args, **kwargs: 'oferta_qualidade_incompativel')
    monkeypatch.setattr(h264_negotiation, 'enable_mobile_for_connection', lambda *args, **kwargs: None)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)

    async def scenario():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = webrtc.WebRtcHub(audio=False, video_h264_fallback_limit=1, video_h264_preset='medium')
        link = SimpleNamespace(running=True, video_fps=30, video_max_width=1280,
                               video_frame=lambda: None, n12_auto_video=config)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            codec = main_codec()
            offer.media[0].rtp.codecs = [codec]
            offer.media[0].fmt = [110]
            if not observed:
                with pytest.raises(webrtc.WebRtcUnavailable):
                    await hub.answer('c', 's', {'type': 'offer', 'sdp': str(offer)}, link)
            else:
                await hub.answer('c', 's', {'type': 'offer', 'sdp': str(offer)}, link)
                encoder = captured['factory'](codec)
                from consoleagent.video_encoder import PresetH264
                assert isinstance(encoder, ReservedSoftwareH264)
                assert isinstance(encoder.encoder, PresetH264)
                assert encoder._software_fallback and hub.fallback_slots.used == 1
                webrtc.n12_relay_ceiling(encoder, 2000)
                assert encoder.encoder.max_bitrate <= 2_000_000
        finally:
            await hub.close('c')
            for entry in list(hub._closing.get('c', ())):
                await entry['closing_task']
            await peer.close()
        assert hub.fallback_slots.used == 0
    asyncio.run(scenario())


def test_reserva_inicial_recriacao_e_liberacao(monkeypatch):
    from consoleagent import video_encoder
    now = [1.0]
    monkeypatch.setattr(video_encoder.time, 'monotonic', lambda: now[0])
    slots = FallbackSlots(1)
    lease = slots.reserve()
    raw = FakeEncoder()
    first = ReservedSoftwareH264(raw, slots, lease)
    events = []
    second_raw = FakeEncoder()
    second = ReservedSoftwareH264(second_raw, slots, lease,
                                  lambda: events.append('blocked'), lambda: events.append('recovered'))
    assert first._software_fallback
    first.encode('720p')
    first.encode('1080p')  # troca interna de contexto mantém a reserva
    assert raw.opens == 2 and slots.used == 1
    assert second.encode(None) == ([], 0)
    assert second.encode(None) == ([], 0)
    assert events == ['blocked']
    first.release_direct()
    now[0] += 0.6
    second.encode(None)
    assert slots.used == 1 and second_raw.keyframes == [True]
    assert events == ['blocked', 'recovered']
    second.reset()
    second.reset()
    lease.release()
    assert slots.used == 0


def test_falha_de_abertura_libera_reserva():
    slots = FallbackSlots(1)
    raw = FakeEncoder()
    raw.fail = True
    encoder = ReservedSoftwareH264(raw, slots, slots.reserve())
    with pytest.raises(RuntimeError, match='falha simulada'):
        encoder.encode(None)
    assert raw.closed == 1 and slots.used == 0
    raw.fail = False
    encoder.encode(None)
    encoder.reset()
    assert slots.used == 0


def test_concorrencia_nao_ultrapassa_limite():
    slots = FallbackSlots(1)
    encoders = [ReservedSoftwareH264(FakeEncoder(), slots) for _ in range(2)]
    barrier = Barrier(2)

    def abrir(encoder):
        barrier.wait()
        return bool(encoder.encode(None)[0])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(abrir, encoders))
    assert sorted(results) == [False, True] and slots.used == 1
    for encoder in encoders:
        encoder.reset()
    assert slots.used == 0


def test_falha_ao_descartar_preserva_reserva():
    slots = FallbackSlots(1)
    raw = FakeEncoder()
    encoder = ReservedSoftwareH264(raw, slots, slots.reserve())
    def fail_reset():
        raise RuntimeError('descarte falhou')
    raw.reset = fail_reset
    with pytest.raises(RuntimeError, match='descarte falhou'):
        encoder.reset()
    assert slots.used == 1
    raw.reset = lambda: None
    encoder.reset()
    assert slots.used == 0


def test_novo_aviso_apos_retorno_ao_direto_e_fechamento_definitivo(monkeypatch):
    from consoleagent import video_encoder
    monkeypatch.setattr(video_encoder.time, 'monotonic', lambda: 1.0)
    slots = FallbackSlots(1)
    held = slots.reserve()
    notices = []
    raw = FakeEncoder()
    encoder = ReservedSoftwareH264(raw, slots, on_capacity=lambda: notices.append('lotado'))
    assert encoder.encode('720p') == ([], 0)
    encoder.release_direct()
    assert encoder.encode('720p') == ([], 0)
    assert notices == ['lotado', 'lotado']
    held.release()
    encoder.close_fallback()
    assert encoder.encode('720p') == ([], 0)
    assert slots.used == 0 and raw.opens == 0
