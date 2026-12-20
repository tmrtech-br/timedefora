from dataclasses import replace
import pytest

from consoleagent.n12_policy import Sample, State, decide


def sample(now, **kwargs):
    base = Sample(now, True, 30, 0, 20, False, 10)
    return replace(base, **kwargs)


def test_incompatible_at_capacity_uses_software_only_with_cpu_headroom():
    state, reason = decide(State(), sample(0, compatible=False, nvenc_sessions=4, cpu_percent=69))
    assert (state.mode, reason) == ('software', 'perfil_incompativel_cpu')
    state, reason = decide(State(), sample(0, compatible=False, nvenc_sessions=4, cpu_percent=70))
    assert (state.mode, reason) == ('reject', 'capacidade_host')
    state, reason = decide(State(), sample(0, compatible=False, nvenc_sessions=None, cpu_percent=None))
    assert (state.mode, reason) == ('reject', 'capacidade_host')


def test_bad_network_requires_sustained_signal_and_nvenc_capacity():
    state, _ = decide(State(), sample(0, network_bad=True))
    for now in range(1, 10):
        state, _ = decide(state, sample(now, network_bad=True))
    assert state.mode == 'passthrough'
    state, _ = decide(state, sample(10, network_bad=True, nvenc_sessions=4))
    assert state.mode == 'passthrough'
    state, reason = decide(state, sample(11, network_bad=True, nvenc_sessions=3))
    assert (state.mode, reason) == ('nvenc', 'rede_ruim')


def test_flapping_and_missing_samples_reset_windows_and_respect_cooldown():
    state, _ = decide(State(), sample(0, network_bad=True))
    state, _ = decide(state, sample(9, network_bad=None))
    state, _ = decide(state, sample(10, network_bad=True))
    for now in range(11, 21):
        state, _ = decide(state, sample(now, network_bad=True))
    assert state.mode == 'nvenc'
    state, _ = decide(state, sample(21))
    for now in range(22, 53):
        state, _ = decide(state, sample(now))
    assert state.mode == 'nvenc'
    for now in range(53, 81):
        state, _ = decide(state, sample(now))
    assert state.mode == 'passthrough'


def test_unknown_sps_at_capacity_selects_software_or_rejects():
    state, reason = decide(State(), sample(0, compatible=None, nvenc_sessions=4, cpu_percent=69))
    assert (state.mode, reason) == ('software', 'sps_indisponivel_cpu')
    state, reason = decide(State(), sample(0, compatible=None, nvenc_sessions=4, cpu_percent=70))
    assert (state.mode, reason) == ('reject', 'capacidade_host')


def test_sps_unavailable_and_profile_negotiation():
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from consoleagent.n12_policy import source_compatible
    offer = ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
             'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n'
             'a=fmtp:96 packetization-mode=1;profile-level-id=4d401f\r\n')
    buf = EncodedH264Buffer()
    assert source_compatible(offer, buf) is None
    buf._parameters[7] = b'\x00\x00\x00\x01\x67\x4d\x40\x1f'
    assert source_compatible(offer, buf) is True
    buf._parameters[7] = b'\x00\x00\x00\x01\x67\x64\x00\x1f'
    assert source_compatible(offer, buf) is False


@pytest.mark.parametrize('source,asymmetry,expected', [
    ('4d0028', '1', True),
    ('4d0028', '0', False),
    ('4d0032', '1', False),
    ('640028', '1', False),
])
def test_source_level_asymmetry_and_profile(source, asymmetry, expected):
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from consoleagent.n12_policy import source_compatible
    offer = ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
             'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n'
             'a=fmtp:96 packetization-mode=1;profile-level-id=4d001f;'
             f'level-asymmetry-allowed={asymmetry}\r\n')
    buf = EncodedH264Buffer()
    buf._parameters[7] = b'\x00\x00\x00\x01\x67' + bytes.fromhex(source)
    assert source_compatible(offer, buf) is expected


def test_n12_console_config_is_on_by_default_and_validated():
    import pytest
    from consoleagent.config import AgentConfig, ConfigError, N12Config
    from consoleagent.video_quality import resolve_console_flag
    cfg = AgentConfig(api_url='https://example.com', agent_token='x', api_to_agent_token='y')
    default = resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video')
    assert default.enabled and not default.n12_estimador_teto and not default.n12_relay_cap
    cfg.consoles['c1'] = {}
    assert resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video').enabled
    cfg.consoles['c1'] = {'n12_auto_video': {'enabled': False}}
    assert not resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video').enabled
    cfg.consoles['c1'] = {'n12_auto_video': {'cpu_limit': 65}}
    assert resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video').enabled
    cfg.consoles['c1'] = {'n12_auto_video': {'enabled': True, 'cpu_limit': 65}}
    assert resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video') == N12Config(enabled=True, cpu_limit=65)
    for raw in ({'enabled': 1}, {'bad_seconds': 9}, {'cooldown_seconds': 1}, {'cpu_limit': float('nan')}, {'other': 1}):
        with pytest.raises(ConfigError):
            N12Config.from_local(raw)


def test_unknown_or_saturated_nvenc_is_not_selected():
    for load in (None, 60, 100):
        state, reason = decide(State(), sample(0, compatible=False, nvenc_percent=load, cpu_percent=20))
        assert (state.mode, reason) == ('software', 'perfil_incompativel_cpu')


import pytest


@pytest.mark.asyncio
async def test_no_h264_rejects_only_new_connection_when_enabled(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from consoleagent.config import N12Config
    from consoleagent.webrtc import WebRtcHub, N12CodecUnavailable
    hub = WebRtcHub()
    previous = {'session_id': 'old'}
    hub.peers['c1'] = previous
    called = []
    async def answer(*args, **kwargs):
        called.append(True)
        return {}, 'ok'
    monkeypatch.setattr(hub, '_answer', answer)
    offer = {'sdp': ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
                     'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 VP8/90000\r\n'), 'type': 'offer'}
    link = SimpleNamespace(n12_auto_video=N12Config.from_local({'enabled': True}))
    with pytest.raises(N12CodecUnavailable) as error:
        await hub.answer('c1', 'new', offer, link)
    assert error.value.code == 'n12_codec_incompativel'
    assert hub.peers['c1'] is previous and not called
    link.n12_auto_video = N12Config(enabled=False)
    assert await hub.answer('c1', 'new', offer, link) == ({}, 'ok')
    assert called


def test_initial_admission_reserves_atomically_or_uses_software():
    from consoleagent.config import N12Config
    from consoleagent.n12_policy import initial_admission
    from consoleagent.n12_slots import NvencSlots
    slots = NvencSlots()
    kwargs = dict(compatible=None, fps=30, cpu_percent=20, nvenc_percent=10,
                  slots=slots, config=N12Config(enabled=True), now=1)
    reservations = []
    for _ in range(4):
        state, _, slot = initial_admission(**kwargs)
        assert state.mode == 'nvenc' and slot is not None
        reservations.append(slot)
    state, reason, slot = initial_admission(**kwargs)
    assert (state.mode, reason, slot) == ('software', 'sps_indisponivel_cpu', None)
    kwargs['cpu_percent'] = 70
    state, reason, slot = initial_admission(**kwargs)
    assert (state.mode, reason, slot) == ('reject', 'capacidade_host', None)
    for slot in reservations:
        slot.release()


@pytest.mark.asyncio
async def test_admission_rejects_high_cpu_when_nvenc_busy(monkeypatch):
    from types import SimpleNamespace
    import psutil
    from consoleagent.config import N12Config
    from consoleagent.webrtc import n12_admission, N12HostCapacity
    from consoleagent.n12_slots import NvencSlots
    import consoleagent.n12_slots as registry
    import consoleagent.video_quality as quality
    import consoleagent.webrtc as webrtc
    slots = NvencSlots()
    monkeypatch.setattr(registry, 'NVENC_SLOTS', slots)
    reservations = [slots.try_acquire(30) for _ in range(4)]
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (80, webrtc.time.monotonic()))
    monkeypatch.setattr(quality, 'sample_gpu', lambda: {'nvenc_pct': 60})
    config = N12Config(enabled=True)
    with pytest.raises(N12HostCapacity) as error:
        await n12_admission({'sdp': ''}, SimpleNamespace(receiver=None), config)
    assert error.value.code == 'n12_capacidade_host'
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (40, webrtc.time.monotonic()))
    context = await n12_admission({'sdp': ''}, SimpleNamespace(receiver=None), config)
    assert context['mode'] == 'software'
    assert context['reason'] == 'sps_indisponivel_cpu'
    for item in reservations:
        item.release()


@pytest.mark.asyncio
async def test_capacity_refusal_preserves_existing_peer_even_for_same_session(monkeypatch):
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    import consoleagent.webrtc as webrtc
    hub = webrtc.WebRtcHub()
    previous = {'session_id': 'same'}
    hub.peers['c1'] = previous
    async def refuse(*args, **kwargs):
        raise webrtc.N12HostCapacity('sem capacidade')
    monkeypatch.setattr(webrtc, 'n12_admission', refuse)
    async def sample():
        return 10, {'nvenc_pct': 10}, 0
    monkeypatch.setattr(webrtc, 'n12_host_sample', sample)
    offer = {'sdp': ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
                     'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n'
                     'a=fmtp:96 packetization-mode=1;profile-level-id=42e01f\r\n'), 'type': 'offer'}
    with pytest.raises(webrtc.N12HostCapacity):
        await hub.answer('c1', 'same', offer, SimpleNamespace(n12_auto_video=N12Config(enabled=True)))
    assert hub.peers['c1'] is previous


def test_mobile_nvenc_follows_negotiated_profile():
    from types import SimpleNamespace
    from consoleagent.video_encoder import encoder_for, CapacityNVENC
    codec = SimpleNamespace(mimeType='video/H264', parameters={'profile-level-id': '42e01f', 'packetization-mode': '1'})
    capacity = SimpleNamespace(codec=codec, max_kbps=4000, fps=30, profile='Baseline', level=31)
    encoder = encoder_for(codec, 6000, mobile_capacity=capacity, mobile_nvenc=True)
    assert isinstance(encoder, CapacityNVENC)
    assert encoder.profile == 'Baseline' and encoder.max_bitrate == 4000000


@pytest.mark.asyncio
async def test_control_requires_sustained_loss_and_cooldown(monkeypatch):
    import asyncio
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    clock = [0.0]
    changes = []
    class Track:
        readyState = 'live'
        fallback = False
        recoverable = True
        n12_recovery_ready = False
        last_change = None
        n8_remb_enabled = False
        _state_lock = threading.RLock()
        bandwidth_samples = deque()
        def use_fallback(self, reason):
            self.fallback = True
            self.last_change = clock[0]
            changes.append(('nvenc', clock[0]))
    track = Track()
    sender = SimpleNamespace(_RTCRtpSender__rtt=0.05)
    context = {'mode': 'passthrough', 'config': N12Config(enabled=True), 'fps': 30, 'compatible': True, 'metrics': Counter()}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def fake_thread(fn, *args):
        return {'nvenc_pct': 10}
    async def fake_sleep(seconds):
        clock[0] += seconds
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 1000, 1000))
        track.n12_loss = (clock[0], 20 if clock[0] <= 11 else 0)
        if track.n12_recovery_ready and track.fallback:
            track.fallback = False
            track.last_change = clock[0]
            changes.append(('passthrough', clock[0]))
        if clock[0] > 72:
            track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', fake_thread)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', fake_sleep)
    track.bandwidth_samples.append((0.0, 1000, 1000))
    track.n12_loss = (0.0, 20)
    await webrtc.n12_control(track, sender, context)
    assert changes[0] == ('nvenc', 10)
    assert changes[1][0] == 'passthrough' and changes[1][1] >= 70
    assert context['metrics']['rede_ruim'] == 1


@pytest.mark.asyncio
async def test_webrtc_n12_admission_uses_software_with_no_sps_and_busy_nvenc(monkeypatch):
    import av
    import psutil
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import perf_diagnostics, video_quality, video_encoder
    from consoleagent.n12_slots import NvencSlots
    import consoleagent.n12_slots as registry
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from test_h264_main import main_codec
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    monkeypatch.setattr(video_encoder.QualityNVENC, '_encode_frame', lambda *a: iter([b'\x65\x88']))
    import consoleagent.webrtc as webrtc
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (20, webrtc.time.monotonic()))
    monkeypatch.setattr(video_quality, 'sample_gpu', lambda: {'nvenc_pct': 70})
    monkeypatch.setattr(registry, 'NVENC_SLOTS', NvencSlots())
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = WebRtcHub(audio=False)
    buffer = EncodedH264Buffer()
    frame = av.VideoFrame(1280, 720, 'yuv420p')
    link = SimpleNamespace(running=True, video_fps=30, video_max_width=1280,
                           video_frame=lambda: frame, receiver=SimpleNamespace(encoded=buffer),
                           n12_auto_video=N12Config(enabled=True))
    link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
    try:
        peer.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await peer.createOffer()).sdp)
        offer.media[0].rtp.codecs = [main_codec()]
        offer.media[0].fmt = [110]
        answer, _ = await hub.answer('c1', 's1', {'type': 'offer', 'sdp': str(offer), 'max_kbps': 10000}, link)
        entry = hub.peers['c1']
        assert entry['video'].fallback is True
        assert entry['n12_metrics']['sps_indisponivel_cpu'] == 1
        assert entry['n12_slot'] is None
        codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
        sender = next(t.sender for t in entry['pc'].getTransceivers() if t.kind == 'video')
        result = await sender._next_encoded_frame(codec, entry['video'])
        assert result.payloads
        encoder = sender._RTCRtpSender__encoder.encoder
        assert encoder.hardware is None
    finally:
        await hub.close('c1')
        for entry in hub._closing.get('c1', ()):
            await entry['closing_task']
        await peer.close()


@pytest.mark.asyncio
async def test_passthrough_recovery_releases_nvenc_context():
    from types import SimpleNamespace
    from consoleagent.webrtc import connect_passthrough_feedback
    resets = []
    class Sender:
        _ssrc = 1
        _RTCRtpSender__encoder = SimpleNamespace(encoder=SimpleNamespace(reset=lambda: resets.append(True)))
        transport = SimpleNamespace(_send_rtp=lambda data: None)
        def _send_keyframe(self):
            pass
        async def _handle_rtcp_packet(self, packet):
            pass
        async def _next_encoded_frame(self, codec, source):
            source.fallback = False
            return SimpleNamespace(payloads=[b'x'], timestamp=1)
    track = SimpleNamespace(fallback=True, n12_policy_enabled=True, tolerant_enabled=True,
                            request_keyframe=lambda: None)
    sender = Sender()
    connect_passthrough_feedback(sender, track)
    await sender._next_encoded_frame(None, track)
    assert resets == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize('sps,profile,asymmetry', [(b'\x4d\x40\x1f', '4d4028', '0'),
    (b'\x64\x00\x1f', '640028', '0'), (b'\x4d\x00\x28', '4d001f', '1')])
async def test_webrtc_n12_starts_passthrough_for_compatible_sps(monkeypatch, caplog, sps, profile, asymmetry):
    import av
    import psutil
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import perf_diagnostics, video_quality
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from test_h264_main import main_codec
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    import consoleagent.webrtc as webrtc
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (90, webrtc.time.monotonic()))
    monkeypatch.setattr(video_quality, 'sample_gpu', lambda: {'nvenc_pct': 90})
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = WebRtcHub(audio=False)
    buffer = EncodedH264Buffer()
    buffer._parameters[7] = b'\x00\x00\x00\x01\x67' + sps
    receiver = SimpleNamespace(encoded=buffer, _session=SimpleNamespace(codec='h264'))
    frame = av.VideoFrame(1280, 720, 'yuv420p')
    link = SimpleNamespace(running=True, video_fps=30, video_max_width=1280,
                           video_frame=lambda: frame, receiver=receiver,
                           n12_auto_video=N12Config(enabled=True))
    link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
    try:
        peer.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await peer.createOffer()).sdp)
        codec = main_codec()
        codec.parameters['profile-level-id'] = profile
        codec.parameters['level-asymmetry-allowed'] = asymmetry
        offer.media[0].rtp.codecs = [codec]
        offer.media[0].fmt = [110]
        with caplog.at_level('INFO', logger='consoleagent.webrtc'):
            answer, _ = await hub.answer('c1', 's1', {'type': 'offer', 'sdp': str(offer), 'max_kbps': 10000}, link)
        if asymmetry == '1':
            result_codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            assert result_codec.parameters['profile-level-id'] == '4d0028'
            assert 'perfil_fonte=4d0028 nivel_fonte=40' in caplog.text
            assert "'profile-level-id': '4d001f'" in caplog.text
        entry = hub.peers['c1']
        assert entry['video'].fallback is False
        assert entry['n12_slot'] is None
        assert entry['n12_metrics']['rede_desconhecida'] == 1
    finally:
        await hub.close('c1')
        for entry in hub._closing.get('c1', ()):
            await entry['closing_task']
        await peer.close()


def test_source_profile_is_derived_from_sps():
    from consoleagent.n12_policy import source_profile_name
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    buffer = EncodedH264Buffer()
    assert source_profile_name(buffer) is None
    buffer._parameters[7] = b'\x00\x00\x00\x01\x67\x4d\x40\x1f'
    assert source_profile_name(buffer) == 'main'
    buffer._parameters[7] = b'\x00\x00\x00\x01\x67\x64\x00\x1f'
    assert source_profile_name(buffer) == 'high'


@pytest.mark.asyncio
@pytest.mark.parametrize('compatible', [False, None])
async def test_initial_fallback_never_recovers_without_compatible_sps(monkeypatch, compatible):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    clock = [0.0]
    class Track:
        readyState = 'live'
        fallback = True
        recoverable = True
        n12_recovery_ready = False
        last_change = 0.0
        n8_remb_enabled = False
        _state_lock = threading.RLock()
        bandwidth_samples = deque([(0.0, 1000, 2000)])
        n12_loss = (0.0, 0)
    track = Track()
    sender = SimpleNamespace(_RTCRtpSender__rtt=.05)
    context = {'mode': 'software', 'config': N12Config(enabled=True), 'fps': 30,
               'compatible': compatible, 'metrics': Counter()}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def gpu(fn, *args):
        return {'nvenc_pct': 10}
    async def tick(seconds):
        clock[0] += seconds
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 1000, 2000))
        track.n12_loss = (clock[0], 0)
        assert not track.n12_recovery_ready
        if clock[0] > 90:
            track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', gpu)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', tick)
    await webrtc.n12_control(track, sender, context)
    assert track.fallback is True


@pytest.mark.asyncio
async def test_close_releases_recycled_encoder_slot(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from consoleagent.webrtc import WebRtcHub
    from consoleagent.n12_slots import NvencSlots
    from consoleagent.video_encoder import HardwareH264
    import consoleagent.n12_slots as registry
    slots = NvencSlots()
    monkeypatch.setattr(registry, 'NVENC_SLOTS', slots)
    initial = slots.try_acquire(30)
    encoder = HardwareH264(6000, None, 'nvenc')
    encoder.n12_enabled = True
    encoder.n12_preallocated_slot = initial
    monkeypatch.setattr(encoder, '_open_hardware', lambda frame, bitrate: object())
    encoder.codec = encoder._open(None, 1000000)
    assert slots.used() == 1
    encoder.reset()  # NVENC -> passthrough.
    assert slots.used() == 0
    encoder.codec = encoder._open(None, 1000000)  # passthrough -> NVENC.
    assert slots.used() == 1
    async def close():
        pass
    hub = WebRtcHub()
    entry = {'session_id': 's1', 'pc': SimpleNamespace(close=close),
             'video': None, 'audio': None, 'n12_slot': initial, 'n12_encoders': [encoder]}
    hub.peers['c1'] = entry
    await hub.close('c1')
    await entry['closing_task']
    await asyncio.sleep(0)
    assert slots.used() == 0
    assert encoder._nvenc_slot is None


@pytest.mark.asyncio
async def test_answer_failure_releases_preallocated_slot(monkeypatch):
    from collections import Counter
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    from consoleagent.config import N12Config
    from consoleagent.n12_slots import NvencSlots
    slots = NvencSlots()
    slot = slots.try_acquire(30)
    async def sample():
        return 10, {'nvenc_pct': 10}, 0
    async def admission(*args, **kwargs):
        return {'slot': slot, 'metrics': Counter()}
    async def failure(*args, **kwargs):
        raise RuntimeError('falha sintética')
    monkeypatch.setattr(webrtc, 'n12_host_sample', sample)
    monkeypatch.setattr(webrtc, 'n12_admission', admission)
    hub = webrtc.WebRtcHub()
    monkeypatch.setattr(hub, '_answer', failure)
    offer = {'sdp': ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
                     'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n'
                     'a=fmtp:96 packetization-mode=1;profile-level-id=42e01f\r\n'), 'type': 'offer'}
    with pytest.raises(RuntimeError, match='falha sintética'):
        await hub.answer('c1', 's1', offer, SimpleNamespace(n12_auto_video=N12Config(enabled=True)))
    assert slots.used() == 0


@pytest.mark.asyncio
async def test_host_sampling_occurs_before_negotiation_lock(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    import consoleagent.webrtc as webrtc
    hub = webrtc.WebRtcHub()
    lock = asyncio.Lock()
    await lock.acquire()
    hub._negotiating['c1'] = lock
    sampled = asyncio.Event()
    async def sample():
        sampled.set()
        return 10, {'nvenc_pct': 10}, 0
    monkeypatch.setattr(webrtc, 'n12_host_sample', sample)
    offer = {'sdp': ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
                     'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n'
                     'a=fmtp:96 packetization-mode=1;profile-level-id=42e01f\r\n'), 'type': 'offer'}
    task = asyncio.create_task(hub.answer('c1', 's1', offer, SimpleNamespace(n12_auto_video=N12Config(enabled=True))))
    try:
        await asyncio.wait_for(sampled.wait(), 1)
        assert not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        lock.release()


def test_legacy_quality_is_unchanged_with_n12_flag_off(monkeypatch):
    from consoleagent.config import AgentConfig
    from consoleagent.video_quality import resolve_console_flag, QualityExperiment
    cfg = AgentConfig(api_url='https://example.com', agent_token='x', api_to_agent_token='y')
    cfg.consoles['c1'] = {'n12_auto_video': {'enabled': False},
                          'video_quality_experiment': {'enabled': True, 'mode': 'encode'}}
    n12 = resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video')
    legacy = resolve_console_flag(cfg, 'c1', {}, 'video_quality_experiment')
    assert not n12.enabled
    assert legacy == QualityExperiment(enabled=True, mode='encode')


@pytest.mark.asyncio
async def test_stale_host_sample_does_not_admit_unknown_sps(monkeypatch):
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.n12_slots import NvencSlots
    monkeypatch.setattr(registry, 'NVENC_SLOTS', NvencSlots())
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: 10))
    with pytest.raises(webrtc.N12HostCapacity):
        await webrtc.n12_admission({'sdp': ''}, SimpleNamespace(receiver=None), N12Config(enabled=True),
                                   host_sample=(10, {'nvenc_pct': 10}, 4))

def test_relay_cap_policy_is_opt_in_and_never_overrides_direct_clients():
    from dataclasses import replace
    from consoleagent.config import N12Config
    from consoleagent.n12_policy import relay_decision
    config = N12Config.from_local({'enabled': True, 'n12_relay_cap': True})
    assert config.relay_cap_kbps == 4500
    assert not N12Config().n12_relay_cap
    assert relay_decision('turn', config) == 4500
    for route in ('direto', None):
        assert relay_decision(route, config) is None
    assert relay_decision('turn', replace(config, n12_relay_cap=False)) is None


def test_relay_cap_config_validation():
    import pytest
    from consoleagent.config import N12Config, ConfigError
    for raw in ({'n12_relay_cap': 1}, {'relay_cap_kbps': 0}, {'relay_cap_kbps': 50000}):
        with pytest.raises(ConfigError):
            N12Config.from_local(raw)

@pytest.mark.asyncio
@pytest.mark.parametrize('estimador_enabled', [False, True])
@pytest.mark.parametrize('relay,enabled,expected,gpu_pct,used', [(True, True, True, 10, 0), (False, True, False, 10, 0), (True, False, False, 10, 0), (True, True, False, 90, 0), (True, True, False, 10, 4)])
async def test_n12_selected_relay_transitions_without_affecting_direct(monkeypatch, relay, enabled, expected, gpu_pct, used, estimador_enabled):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [10.0]
    class Track:
        readyState = 'live'
        fallback = False
        recoverable = True
        n12_recovery_ready = False
        last_change = None
        n8_remb_enabled = False
        _state_lock = threading.RLock()
        bandwidth_samples = deque()
        def use_fallback(self, reason):
            self.fallback = True
            self.last_change = clock[0]
            self.cause = reason
    track = Track()
    pair = SimpleNamespace(local_candidate=SimpleNamespace(type='host'), remote_candidate=SimpleNamespace(type='relay' if relay else 'host'))
    ice = SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))
    sender = SimpleNamespace(transport=SimpleNamespace(transport=ice), _RTCRtpSender__rtt=0.05)
    encoder = SimpleNamespace(max_bitrate=8_000_000, session_ceiling=8_000_000, target_bitrate=6_000_000)
    context = {'config': N12Config(enabled=True, n12_relay_cap=enabled, n12_estimador_teto=estimador_enabled), 'fps': 30, 'compatible': True,
               'metrics': Counter(), 'encoders': [encoder]}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    slots = registry.NvencSlots()
    held = [slots.try_acquire(30) for _ in range(used)]
    monkeypatch.setattr(registry, 'NVENC_SLOTS', slots)
    async def fake_thread(fn, *args): return {'nvenc_pct': gpu_pct}
    async def fake_sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 21: track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', fake_thread)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', fake_sleep)
    await webrtc.n12_control(track, sender, context)
    assert track.fallback is expected
    assert encoder.max_bitrate == (4_500_000 if relay and enabled else 8_000_000)
    assert encoder.session_ceiling == (4_500_000 if relay and enabled else 8_000_000)
    assert context['metrics']['relay_teto'] == int(expected)


def test_relay_ceiling_restores_direct_session_limit():
    from types import SimpleNamespace
    from consoleagent.webrtc import n12_relay_ceiling
    encoder = SimpleNamespace(max_bitrate=6_000_000, session_ceiling=8_000_000, target_bitrate=5_000_000)
    n12_relay_ceiling(encoder, 4500)
    assert (encoder.max_bitrate, encoder.session_ceiling, encoder.target_bitrate) == (4_500_000, 4_500_000, 4_500_000)
    n12_relay_ceiling(encoder, None)
    assert (encoder.max_bitrate, encoder.session_ceiling) == (6_000_000, 8_000_000)

@pytest.mark.asyncio
async def test_n12_direct_to_relay_switch_keeps_track_alive(monkeypatch):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [10.0]
    class Track:
        readyState = 'live'
        fallback = False
        recoverable = True
        n12_recovery_ready = False
        last_change = None
        n8_remb_enabled = False
        _state_lock = threading.RLock()
        bandwidth_samples = deque()
        def use_fallback(self, reason):
            self.fallback, self.last_change = True, clock[0]
    track = Track()
    candidate = SimpleNamespace(type='host')
    pair = SimpleNamespace(local_candidate=SimpleNamespace(type='host'), remote_candidate=candidate)
    ice = SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))
    sender = SimpleNamespace(transport=SimpleNamespace(transport=ice), _RTCRtpSender__rtt=0.05)
    encoder = SimpleNamespace(max_bitrate=8_000_000, session_ceiling=8_000_000, target_bitrate=6_000_000)
    context = {'config': N12Config(enabled=True, n12_relay_cap=True), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': [encoder]}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def fake_thread(fn, *args): return {'nvenc_pct': 10}
    async def fake_sleep(seconds):
        clock[0] += seconds
        if clock[0] == 11:
            assert not track.fallback and track.readyState == 'live'
            candidate.type = 'relay'
        elif clock[0] < 22:
            assert not track.fallback and track.readyState == 'live'
        elif clock[0] == 22:
            assert track.fallback and track.readyState == 'live'
            assert encoder.max_bitrate == 4_500_000
            candidate.type = 'host'
        else:
            assert encoder.max_bitrate == 8_000_000
            assert encoder.session_ceiling == 8_000_000
            track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', fake_thread)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', fake_sleep)
    await webrtc.n12_control(track, sender, context)
    assert context['metrics']['relay_teto'] == 1

@pytest.mark.asyncio
async def test_relay_observes_sustained_period_and_cooldown(monkeypatch):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [100.0]
    class Track:
        readyState = 'live'; fallback = True; recoverable = True; n12_recovery_ready = False
        last_change = 100.0; n8_remb_enabled = False
        _state_lock = threading.RLock(); bandwidth_samples = deque()
        def use_fallback(self, reason): self.fallback = True; self.last_change = clock[0]
    track = Track()
    candidate = SimpleNamespace(type='host')
    pair = SimpleNamespace(local_candidate=SimpleNamespace(type='host'), remote_candidate=candidate)
    sender = SimpleNamespace(transport=SimpleNamespace(transport=SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))), _RTCRtpSender__rtt=0.05)
    context = {'config': N12Config(enabled=True, n12_relay_cap=True), 'fps': 30, 'compatible': True, 'metrics': Counter(), 'encoders': []}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def fake_thread(fn, *args): return {'nvenc_pct': 10}
    async def fake_sleep(seconds):
        clock[0] += seconds
        if clock[0] == 101:
            track.fallback = False; track.last_change = 101.0; candidate.type = 'relay'
        if clock[0] < 161:
            assert not track.fallback or clock[0] == 100
        if clock[0] == 162:
            assert track.fallback
            track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', fake_thread)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', fake_sleep)
    await webrtc.n12_control(track, sender, context)
    assert context['metrics']['relay_teto'] == 1

@pytest.mark.asyncio
async def test_late_encoder_factory_receives_selected_relay_ceiling(monkeypatch):
    import av
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    from consoleagent.config import N12Config
    from consoleagent import perf_diagnostics
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from test_h264_main import main_codec
    captured = {}
    original_admission, original_observe = webrtc.n12_admission, webrtc.observe_sender
    async def admission(*args, **kwargs):
        context = await original_admission(*args, **kwargs)
        context['relay_cap_kbps'] = 4500
        return context
    def observe(sender, metrics, factory):
        captured['factory'] = factory
        return original_observe(sender, metrics, factory)
    async def noop(*args): pass
    monkeypatch.setattr(webrtc, 'n12_admission', admission)
    monkeypatch.setattr(webrtc, 'observe_sender', observe)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    peer, hub = RTCPeerConnection(RTCConfiguration(iceServers=[])), webrtc.WebRtcHub(audio=False)
    buffer = EncodedH264Buffer()
    buffer._parameters[7] = b'\x00\x00\x00\x01\x67\x4d\x40\x1f'
    frame = av.VideoFrame(1280, 720, 'yuv420p')
    link = SimpleNamespace(running=True, video_fps=30, video_max_width=1280, video_frame=lambda: frame,
        receiver=SimpleNamespace(encoded=buffer, _session=SimpleNamespace(codec='h264')),
        n12_auto_video=N12Config(enabled=True, n12_relay_cap=True))
    link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
    try:
        peer.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await peer.createOffer()).sdp)
        codec = main_codec(); offer.media[0].rtp.codecs = [codec]; offer.media[0].fmt = [110]
        await hub.answer('c1', 's1', {'type': 'offer', 'sdp': str(offer), 'max_kbps': 10000}, link)
        encoder = captured['factory'](codec)
        assert encoder.max_bitrate <= 4_500_000
        assert encoder.target_bitrate <= 4_500_000
    finally:
        await hub.close('c1')
        for entry in hub._closing.get('c1', ()): await entry['closing_task']
        await peer.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,remb,gpu_pct,used,expected', [
    (True, 1_000_000, 10, 0, True),
    (False, 1_000_000, 10, 0, False),
    pytest.param(True, 9_000_000, 10, 0, False, id='pc-direto-banda-boa'),
    pytest.param(False, 9_000_000, 10, 0, False, id='pc-direto-flag-desligada'),
    pytest.param(True, 12_000_000, 10, 0, False, id='iphone-safari-direto-banda-boa'),
    pytest.param(False, 12_000_000, 10, 0, False, id='iphone-safari-flag-desligada'),
    (True, 1_000_000, 90, 0, False),
    (True, 1_000_000, 10, 4, False),
])
async def test_estimador_baixo_reuses_n12_limits_and_session_ceiling(monkeypatch, enabled, remb, gpu_pct, used, expected):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [100.0]
    class Track:
        readyState = 'live'; fallback = False; recoverable = True
        n12_recovery_ready = False; last_change = None; n8_remb_enabled = False
        _state_lock = threading.RLock(); bandwidth_samples = deque()
        def use_fallback(self, reason):
            self.fallback = True; self.last_change = clock[0]; self.cause = reason
    track = Track()
    sender = SimpleNamespace(_RTCRtpSender__rtt=None)
    encoder = SimpleNamespace(max_bitrate=8_000_000, session_ceiling=8_000_000, target_bitrate=6_000_000)
    context = {'config': N12Config(enabled=True, n12_estimador_teto=enabled), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': [encoder]}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    slots = registry.NvencSlots()
    held = [slots.try_acquire(30) for _ in range(used)]
    monkeypatch.setattr(registry, 'NVENC_SLOTS', slots)
    async def fake_thread(fn, *args): return {'nvenc_pct': gpu_pct}
    async def fake_sleep(seconds):
        clock[0] += seconds
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 8_400_000, remb))
        track.n12_remb = (clock[0], remb)
        if clock[0] <= 130: assert not track.fallback
        if clock[0] >= 131: track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', fake_thread)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', fake_sleep)
    await webrtc.n12_control(track, sender, context)
    assert track.fallback is expected
    assert context['metrics']['estimador_baixo'] == int(expected)
    assert encoder.session_ceiling == (4_500_000 if expected else 8_000_000)


def test_estimador_flag_validation():
    from consoleagent.config import N12Config, ConfigError
    assert not N12Config().n12_estimador_teto
    with pytest.raises(ConfigError):
        N12Config.from_local({'n12_estimador_teto': 1})

@pytest.mark.asyncio
async def test_estimador_respects_cooldown_after_return_to_passthrough(monkeypatch):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [100.0]
    class Track:
        readyState = 'live'; fallback = True; recoverable = True
        n12_recovery_ready = False; last_change = 100.0; n8_remb_enabled = False
        _state_lock = threading.RLock(); bandwidth_samples = deque()
        def use_fallback(self, reason): self.fallback = True; self.last_change = clock[0]
    track = Track()
    sender = SimpleNamespace(_RTCRtpSender__rtt=None)
    context = {'config': N12Config(enabled=True, n12_estimador_teto=True), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': []}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def fake_thread(fn, *args): return {'nvenc_pct': 10}
    async def fake_sleep(seconds):
        clock[0] += seconds
        if clock[0] == 101:
            track.fallback = False; track.last_change = 101.0
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 8_400_000, 1_000_000))
        track.n12_remb = (clock[0], 1_000_000)
        if clock[0] <= 161: assert not track.fallback
        if clock[0] == 162: track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', fake_thread)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', fake_sleep)
    await webrtc.n12_control(track, sender, context)
    assert track.fallback
    assert context['metrics']['estimador_baixo'] == 1

@pytest.mark.asyncio
async def test_estimador_recebe_remb_durante_fallback_sem_tolerancia():
    from types import SimpleNamespace
    from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_APP, pack_remb_fci
    from consoleagent.webrtc import connect_passthrough_feedback
    rates = []
    async def original(packet): pass
    sender = SimpleNamespace(_ssrc=7, _handle_rtcp_packet=original, _send_keyframe=lambda: None)
    track = SimpleNamespace(fallback=True, tolerant_enabled=False, n12_policy_enabled=True,
                            apply_bandwidth=rates.append, request_keyframe=lambda: None)
    connect_passthrough_feedback(sender, track)
    await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=1, media_ssrc=7,
                                                    fci=pack_remb_fci(9_000_000, [7])))
    assert track.n12_remb[1] == 9_000_000
    assert rates == [9_000_000]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['ausente', 'zero', 'velho', 'ruido'])
async def test_estimador_nao_dispara_sem_sinal_sustentado(monkeypatch, kind):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [100.0]
    class Track:
        readyState = 'live'; fallback = False; recoverable = True
        n12_recovery_ready = False; last_change = None; n8_remb_enabled = False
        _state_lock = threading.RLock(); bandwidth_samples = deque()
        def use_fallback(self, reason): self.fallback = True; self.last_change = clock[0]
    track = Track()
    context = {'config': N12Config(enabled=True, n12_estimador_teto=True), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': []}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def gpu(fn, *args): return {'nvenc_pct': 10}
    async def sleep(seconds):
        clock[0] += seconds
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 8_400_000, 1_000_000))
        if kind == 'zero':
            track.n12_remb = (clock[0], 0)
            track.bandwidth_samples[-1] = (clock[0], 8_400_000, 0)
            track.n12_loss = (clock[0], 0)
        elif kind == 'velho': track.n12_remb = (clock[0] - 10, 1_000_000)
        elif kind == 'ruido': track.n12_remb = (clock[0], 1_000_000 if clock[0] == 115 else 9_000_000)
        if clock[0] == 150: track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', gpu)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', sleep)
    await webrtc.n12_control(track, SimpleNamespace(_RTCRtpSender__rtt=0.01 if kind == 'zero' else None), context)
    assert not track.fallback
    assert context['metrics']['estimador_baixo'] == 0

@pytest.mark.asyncio
async def test_estimador_mantem_nvenc_em_remb_bom_por_varios_minutos(monkeypatch):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [100.0]
    changes = []
    class Track:
        readyState = 'live'; fallback = False; recoverable = True
        n12_recovery_ready = False; last_change = None; n8_remb_enabled = False
        _state_lock = threading.RLock(); bandwidth_samples = deque()
        def use_fallback(self, reason):
            self.fallback = True; self.last_change = clock[0]
            changes.append(('nvenc', clock[0], reason))
    track = Track()
    encoder = SimpleNamespace(max_bitrate=8_000_000, session_ceiling=8_000_000, target_bitrate=6_000_000)
    context = {'config': N12Config(enabled=True, n12_estimador_teto=True), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': [encoder]}
    sender = SimpleNamespace(_RTCRtpSender__rtt=0.01)
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def gpu(fn, *args): return {'nvenc_pct': 10}
    async def sleep(seconds):
        clock[0] += seconds
        if track.n12_recovery_ready and track.fallback:
            track.fallback = False; track.last_change = clock[0]
            changes.append(('repasse', clock[0], None))
        good = bool(changes) and len(changes) == 1
        remb = 10_000_000 if good else 1_000_000
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 8_400_000, remb))
        track.n12_remb = (clock[0], remb)
        track.n12_loss = (clock[0], 0)
        if changes:
            assert track.fallback and not track.n12_recovery_ready
        if clock[0] > 500:
            track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', gpu)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', sleep)
    await webrtc.n12_control(track, sender, context)
    assert [change[0] for change in changes] == ['nvenc']
    assert changes[0][2] == 'n12_rede'
    assert encoder.session_ceiling == 4_500_000
    assert context['metrics']['estimador_baixo'] == 1

@pytest.mark.asyncio
async def test_estimador_30s_e_mantem_nvenc_apesar_de_remb_recuperado(monkeypatch):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    from consoleagent.config import N12Config
    clock = [100.0]
    events = []
    class Track:
        readyState = 'live'; fallback = False; recoverable = True
        n12_recovery_ready = False; last_change = None; n8_remb_enabled = False
        _state_lock = threading.RLock(); bandwidth_samples = deque()
        def use_fallback(self, reason):
            self.fallback = True; self.last_change = clock[0]
            events.append((clock[0], reason))
    track = Track()
    enc = SimpleNamespace(max_bitrate=8_000_000, session_ceiling=8_000_000, target_bitrate=6_000_000)
    context = {'config': N12Config(enabled=True, n12_estimador_teto=True), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': [enc]}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    async def gpu(fn, *args): return {'nvenc_pct': 10}
    async def sleep(seconds):
        clock[0] += seconds
        remb = 10_000_000 if track.fallback else 1_000_000
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 8_400_000, remb))
        track.n12_remb = (clock[0], remb)
        track.n12_loss = (clock[0], 0)
        if clock[0] < 130: assert not track.fallback
        if track.fallback:
            assert not track.n12_recovery_ready
            assert enc.session_ceiling == 4_500_000
        if clock[0] == 500: track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', gpu)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', sleep)
    await webrtc.n12_control(track, SimpleNamespace(_RTCRtpSender__rtt=0.01), context)
    assert events == [(130.0, 'n12_rede')]
    assert context['metrics']['estimador_baixo'] == 1

@pytest.mark.parametrize('name,valid,invalid', [
    ('estimador_inicio_seconds', (0, 3600, 5.5), (-1, 3601, True, float('nan'), '10', None)),
    ('estimador_sustentado_seconds', (10, 3600, 15.5), (0, 9.9, 3601, False, float('inf'), '20', None)),
])
def test_estimador_tempos_configuracao(name, valid, invalid):
    from consoleagent.config import ConfigError, N12Config
    for value in valid:
        assert getattr(N12Config.from_local({name: value}), name) == value
    for value in invalid:
        with pytest.raises(ConfigError):
            N12Config.from_local({name: value})


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,start,sustained,bad_seconds,relay,expected_at,reason', [
    (True, 10, 20, 10, False, 130, 'estimador_baixo'),
    (True, 5, 15, 10, False, 120, 'estimador_baixo'),
    (True, 5, 15, 25, False, 130, 'estimador_baixo'),
    (False, 5, 15, 10, False, 111, 'rede_ruim'),
    (True, 10, 20, 10, True, 110, 'relay_teto'),
    (True, 10, 20, 10, 'late', 130, 'estimador_baixo'),
])
async def test_estimador_tempos_bitrate_e_relay(monkeypatch, enabled, start, sustained, bad_seconds, relay, expected_at, reason):
    import threading
    from collections import Counter, deque
    from types import SimpleNamespace
    import consoleagent.webrtc as webrtc
    import consoleagent.n12_slots as registry
    import consoleagent.media_telemetry as telemetry
    from consoleagent.config import N12Config
    clock = [100.0]
    events = []
    class Track:
        readyState = 'live'; fallback = False; recoverable = True
        n12_recovery_ready = False; last_change = None; n8_remb_enabled = False
        _state_lock = threading.RLock(); bandwidth_samples = deque()
        def use_fallback(self, cause):
            self.fallback = True; self.last_change = clock[0]; events.append(clock[0])
    track = Track()
    encoder = SimpleNamespace(max_bitrate=8_000_000, session_ceiling=8_000_000, target_bitrate=6_000_000)
    config = N12Config.from_local({'enabled': True, 'n12_estimador_teto': enabled,
        'estimador_inicio_seconds': start, 'estimador_sustentado_seconds': sustained,
        'bad_seconds': bad_seconds, 'n12_relay_cap': bool(relay)})
    context = {'config': config, 'fps': 30, 'compatible': True, 'metrics': Counter(), 'encoders': [encoder]}
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    monkeypatch.setattr(telemetry, 'ice_route', lambda transport: 'turn' if relay is True or (relay == 'late' and 131 <= clock[0] < 135) else 'direct')
    async def gpu(fn, *args): return {'nvenc_pct': 10}
    async def sleep(seconds):
        clock[0] += seconds
        track.bandwidth_samples.clear()
        track.bandwidth_samples.append((clock[0], 8_400_000, 1_000_000))
        track.n12_remb = (clock[0], 1_000_000)
        track.n12_loss = (clock[0], 0)
        if clock[0] <= expected_at: assert not track.fallback
        if clock[0] == expected_at + (8 if relay == 'late' else 2): track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', gpu)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', sleep)
    sender = SimpleNamespace(_RTCRtpSender__rtt=0.01, transport=SimpleNamespace(transport=object()))
    await webrtc.n12_control(track, sender, context)
    assert events == [expected_at]
    assert context['metrics'][reason] == 1
    if relay:
        assert encoder.session_ceiling == 4_500_000
    if relay == 'late':
        assert context['relay_cap_kbps'] == 4500
        assert not track.n12_recovery_ready


@pytest.mark.parametrize('field,value', [
    ('estimador_inicio_seconds', None),
    ('estimador_sustentado_seconds', '20'),
    ('bad_seconds', 9),
])
def test_n12_config_invalida_resolucao_preserva_sessao(field, value, caplog):
    from consoleagent.config import AgentConfig, N12Config
    from consoleagent.video_quality import resolve_console_flag
    cfg = AgentConfig(api_url='https://example.com', agent_token='x', api_to_agent_token='y',
                      consoles={'c1': {'n12_auto_video': {'enabled': True, field: value}}})
    result = resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video')
    assert result == N12Config(enabled=False)
    assert not result.enabled
    assert 'n12_auto_video invalido' in caplog.text


def test_n12_config_invalida_nao_impede_criar_runtime():
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app
    cfg = AgentConfig(api_url='http://127.0.0.1:8000', agent_token='x', api_to_agent_token='token',
                      consoles={'c1': {'n12_auto_video': {'enabled': True, 'estimador_inicio_seconds': None}}})
    app = create_app(cfg)
    response = TestClient(app).post('/v1/consoles/c1/connect', json={'poll_only': True},
                                    headers={'Authorization': 'Bearer token'})
    assert response.status_code == 200
    assert response.json()['state'] == 'stopped'
    assert app.state.runtimes['c1'].link.n12_auto_video is None


@pytest.mark.parametrize('local,expected', [
    (None, True),
    ({}, True),
    ({'n12_auto_video': {'enabled': False}}, False),
    ({'n12_auto_video': {'enabled': True, 'bad_seconds': 1}}, False),
])
def test_n12_padrao_aplicado_ao_runtime_ps5(local, expected, monkeypatch):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app
    import consoleagent.server as server
    import consoleagent.webrtc as webrtc
    monitor_starts = []
    monkeypatch.setattr(webrtc, 'start_n12_cpu_monitor', lambda: monitor_starts.append(True))
    monkeypatch.setattr(server, 'target_from', lambda *args: None)
    cfg = AgentConfig(api_url='http://127.0.0.1:8000', agent_token='x', api_to_agent_token='token',
                      consoles={} if local is None else {'c1': local}, ps5_psn_native_enabled=True)
    app = create_app(cfg)
    body = {'poll_only': True, 'method': 'remote_play_native',
            'target': {'route': 'internet_psn', 'platform_code': 'PS5',
                       'ps5_association': {'test': True}, 'psn_account_id': 'test'}}
    response = TestClient(app).post('/v1/consoles/c1/connect', json=body,
                                    headers={'Authorization': 'Bearer token'})
    assert bool(monitor_starts) is expected
    assert response.status_code == 200
    n12 = app.state.runtimes['c1'].link.n12_auto_video
    assert (n12 is not None and n12.enabled) is expected
    if n12 is not None:
        assert not n12.n12_estimador_teto and not n12.n12_relay_cap


@pytest.mark.asyncio
@pytest.mark.parametrize('config', [None, {}, {'cpu_limit': 65}, {'enabled': False}])
async def test_oferta_vp8_usa_legado_quando_n12_padrao_ou_desligado(monkeypatch, config):
    from types import SimpleNamespace
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from consoleagent.config import N12Config
    from consoleagent.webrtc import WebRtcHub
    async def noop(*args): pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    link = SimpleNamespace(running=True, video_fps=30, video_frame=lambda: None,
                           n12_auto_video=N12Config.from_local(config))
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = WebRtcHub(ice_servers=[], audio=False)
    try:
        peer.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await peer.createOffer()).sdp)
        offer.media[0].rtp.codecs = [codec for codec in offer.media[0].rtp.codecs
                                     if codec.mimeType.lower() == 'video/vp8']
        offer.media[0].fmt = [codec.payloadType for codec in offer.media[0].rtp.codecs]
        answer, _ = await hub.answer('c1', 's1', {'type': 'offer', 'sdp': str(offer)}, link)
        assert SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0].mimeType.lower() == 'video/vp8'
        assert 'n12_slot' not in hub.peers['c1']
    finally:
        await hub.close('c1')
        for entry in hub._closing.get('c1', ()): await entry['closing_task']
        await peer.close()


@pytest.mark.parametrize('fps', [30, 60])
def test_admissao_primeira_sessao_com_capacidade(fps):
    from consoleagent.config import N12Config
    from consoleagent.n12_policy import initial_admission
    from consoleagent.n12_slots import NvencSlots
    state, _, slot = initial_admission(compatible=None, fps=fps, cpu_percent=20, nvenc_percent=10,
                                      slots=NvencSlots(), config=N12Config(), now=1)
    assert state.mode == 'nvenc' and slot is not None
    slot.release()


def test_padrao_ligado_nao_altera_runtime_com_sessao_ativa(monkeypatch):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    import consoleagent.server as server
    monkeypatch.setattr(server, 'target_from', lambda *args: None)
    cfg = AgentConfig(api_url='http://127.0.0.1:8000', agent_token='x', api_to_agent_token='token',
                      consoles={'c1': {'n12_auto_video': {'enabled': False}}}, ps5_psn_native_enabled=True)
    app = server.create_app(cfg)
    body = {'poll_only': True, 'method': 'remote_play_native',
            'target': {'route': 'internet_psn', 'platform_code': 'PS5',
                       'ps5_association': {'test': True}, 'psn_account_id': 'test'}}
    client = TestClient(app)
    headers = {'Authorization': 'Bearer token'}
    assert client.post('/v1/consoles/c1/connect', json=body, headers=headers).status_code == 200
    runtime = app.state.runtimes['c1']
    link = runtime.link
    assert link.n12_auto_video is None
    runtime.session_id = 'sessao-ativa'
    cfg.consoles['c1'].pop('n12_auto_video')
    assert client.post('/v1/consoles/c1/connect', json=body, headers=headers).status_code == 200
    assert app.state.runtimes['c1'] is runtime and runtime.link is link
    assert runtime.session_id == 'sessao-ativa' and link.n12_auto_video is None


@pytest.mark.asyncio
@pytest.mark.parametrize('profiles', [('640c1f',), ('f4001f',), ('zzzzzz',)])
async def test_n12_recusa_apenas_perfis_h264_nao_suportados_sem_tocar_peer(monkeypatch, profiles):
    from aiortc import RTCConfiguration, RTCPeerConnection
    from consoleagent.config import N12Config
    from consoleagent.webrtc import WebRtcHub, N12CodecUnavailable
    from test_f14_mobile import offer_for
    from types import SimpleNamespace
    async def noop(*args): pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = WebRtcHub(audio=False)
    previous = {'session_id': 'old'}
    hub.peers['c1'] = previous
    try:
        sdp = await offer_for(peer, profiles)
        with pytest.raises(N12CodecUnavailable):
            await hub.answer('c1', 'new', {'type': 'offer', 'sdp': sdp},
                             SimpleNamespace(n12_auto_video=N12Config.from_local({'enabled': True})))
        assert hub.peers['c1'] is previous
    finally:
        await peer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('client,profiles,expected,mode', [
    ('pc', ('42001f', '42e01f', '4d001f', 'f4001f', '64001f'), '4d0028', 'passthrough'),
    ('iphone', ('640c1f', '42e01f'), '42e01f', 'fallback'),
    ('android', ('42001f',), '42001f', 'fallback'),
    ('firefox', ('42e01f',), '42e01f', 'fallback'),
])
async def test_n12_perfis_observados_clientes(monkeypatch, client, profiles, expected, mode):
    import av
    from types import SimpleNamespace
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from consoleagent import perf_diagnostics, webrtc
    from consoleagent.config import N12Config
    import consoleagent.n12_slots as registry
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from test_f14_mobile import offer_for
    async def noop(*args): pass
    async def host(): return 20, {'nvenc_pct': 10}, webrtc.time.monotonic()
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    monkeypatch.setattr(webrtc, 'n12_host_sample', host)
    monkeypatch.setattr(registry, 'NVENC_SLOTS', registry.NvencSlots())
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = webrtc.WebRtcHub(audio=False)
    buffer = EncodedH264Buffer()
    buffer._parameters[7] = b'\x00\x00\x00\x01\x67\x4d\x00\x28'
    receiver = SimpleNamespace(encoded=buffer, _session=SimpleNamespace(codec='h264'))
    frame = av.VideoFrame(1280, 720, 'yuv420p')
    link = SimpleNamespace(running=True, video_fps=30, video_max_width=1280,
                           video_frame=lambda: frame, receiver=receiver, n12_auto_video=N12Config())
    link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
    try:
        sdp = await offer_for(peer, profiles)
        answer, _ = await hub.answer('c1', 's1', {'type': 'offer', 'sdp': sdp, 'max_kbps': 10000}, link)
        codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
        entry = hub.peers['c1']
        assert codec.parameters['profile-level-id'] == expected
        assert entry['video'].fallback is (mode == 'fallback')
        if mode == 'fallback':
            assert entry['n12_metrics']['perfil_incompativel'] == 1
            assert entry['n12_slot'] is not None
    finally:
        await hub.close('c1')
        for entry in hub._closing.get('c1', ()): await entry['closing_task']
        await peer.close()


def test_n12_oferta_descarta_perfil_invalido_e_packetization_incompativel():
    from consoleagent.n12_policy import offer_has_supported_h264
    header = ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
              'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n')
    assert not offer_has_supported_h264(header + 'a=fmtp:96 packetization-mode=0;profile-level-id=42e01f\r\n')
    assert not offer_has_supported_h264(header + 'a=fmtp:96 packetization-mode=1;profile-level-id=640c1f\r\n')
    assert offer_has_supported_h264(header + 'a=fmtp:96 packetization-mode=1;profile-level-id=42001f\r\n')


@pytest.mark.asyncio
@pytest.mark.parametrize('profile,mode', [('640c1f', '1'), ('42e01f', '0')])
@pytest.mark.parametrize('explicit', [False, True])
async def test_n12_oferta_vp8_e_h264_nao_suportado(monkeypatch, profile, mode, explicit):
    from types import SimpleNamespace
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from consoleagent.config import N12Config
    from consoleagent.webrtc import WebRtcHub, N12CodecUnavailable
    from test_h264_main import main_codec
    async def noop(*args): pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = WebRtcHub(ice_servers=[], audio=False)
    config = N12Config.from_local({'enabled': True} if explicit else None)
    link = SimpleNamespace(running=True, video_fps=30, video_frame=lambda: None, n12_auto_video=config)
    try:
        peer.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await peer.createOffer()).sdp)
        vp8 = next(c for c in offer.media[0].rtp.codecs if c.mimeType.lower() == 'video/vp8')
        h264 = main_codec(profile, mode=mode)
        offer.media[0].rtp.codecs = [vp8, h264]
        offer.media[0].fmt = [vp8.payloadType, h264.payloadType]
        payload = {'type': 'offer', 'sdp': str(offer)}
        if explicit:
            previous = {'session_id': 'old'}
            hub.peers['c1'] = previous
            with pytest.raises(N12CodecUnavailable):
                await hub.answer('c1', 'new', payload, link)
            assert hub.peers['c1'] is previous
            del hub.peers['c1']
        else:
            answer, _ = await hub.answer('c1', 'new', payload, link)
            assert SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0].mimeType.lower() == 'video/vp8'
            assert 'n12_slot' not in hub.peers['c1']
    finally:
        await hub.close('c1')
        for entry in hub._closing.get('c1', ()): await entry['closing_task']
        await peer.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('family,enabled,bypass', [
    ('android', True, True), ('android', False, False),
    ('ios', True, False), ('desktop', True, False), (None, True, False),
])
async def test_android_n12_override_is_per_offer(monkeypatch, family, enabled, bypass, caplog):
    from types import SimpleNamespace
    from consoleagent.config import N12Config
    import consoleagent.webrtc as webrtc
    hub = webrtc.WebRtcHub(android_disable_n12_auto_video=enabled)
    link = SimpleNamespace(n12_auto_video=N12Config.from_local({'enabled': True}))
    async def legacy(*args, **kwargs):
        assert 'n12_context' not in kwargs
        return {}, 'peer'
    monkeypatch.setattr(hub, '_answer', legacy)
    offer = {'type': 'offer', 'sdp': '', 'device_family': family}
    if bypass:
        with caplog.at_level('INFO'):
            assert await hub.answer('c1', 's1', offer, link) == ({}, 'peer')
        assert 'motivo=cliente_android' in caplog.text
        assert link.n12_auto_video.enabled
        with pytest.raises(webrtc.N12CodecUnavailable):
            await hub.answer('c1', 's2', {**offer, 'device_family': 'ios'}, link)
    else:
        with pytest.raises(webrtc.N12CodecUnavailable):
            await hub.answer('c1', 's1', offer, link)
