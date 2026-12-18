from dataclasses import replace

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


def test_n12_console_config_is_off_by_default_and_validated():
    import pytest
    from consoleagent.config import AgentConfig, ConfigError, N12Config
    from consoleagent.video_quality import resolve_console_flag
    cfg = AgentConfig(api_url='https://example.com', agent_token='x', api_to_agent_token='y')
    assert not resolve_console_flag(cfg, 'c1', {}, 'n12_auto_video').enabled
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
    link = SimpleNamespace(n12_auto_video=N12Config(enabled=True))
    with pytest.raises(N12CodecUnavailable) as error:
        await hub.answer('c1', 'new', offer, link)
    assert error.value.code == 'n12_codec_incompativel'
    assert hub.peers['c1'] is previous and not called
    link.n12_auto_video = N12Config()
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
    slots = NvencSlots()
    monkeypatch.setattr(registry, 'NVENC_SLOTS', slots)
    reservations = [slots.try_acquire(30) for _ in range(4)]
    monkeypatch.setattr(psutil, 'cpu_percent', lambda interval: 80)
    monkeypatch.setattr(quality, 'sample_gpu', lambda: {'nvenc_pct': 60})
    config = N12Config(enabled=True)
    with pytest.raises(N12HostCapacity) as error:
        await n12_admission({'sdp': ''}, SimpleNamespace(receiver=None), config)
    assert error.value.code == 'n12_capacidade_host'
    monkeypatch.setattr(psutil, 'cpu_percent', lambda interval: 40)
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
    async def refuse(*args):
        raise webrtc.N12HostCapacity('sem capacidade')
    monkeypatch.setattr(webrtc, 'n12_admission', refuse)
    offer = {'sdp': ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
                     'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n'), 'type': 'offer'}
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
