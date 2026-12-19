"""N8: negociação offline, isolamento por console e teto seguro sem hardware."""
import asyncio
from types import SimpleNamespace as NS

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection
from aiortc.sdp import SessionDescription

from consoleagent.video_quality import QualityExperiment, resolve_console_flag
from remoteplay.psn.media import stream_options


@pytest.mark.parametrize('wide', [False, True])
def test_source_lab_10mbps_and_legacy_unchanged(wide):
    assert stream_options(None, None, None, platform='PS5', ps5_1080p=wide, ps5_720p_high=True, n8_lab=True) == {
        'resolution': '1080p' if wide else '720p', 'fps': 30, 'quality': 'high'}
    assert stream_options(None, None, None, platform='PS5', ps5_1080p=wide)['quality'] == (
        'very_high' if wide else 'medium')
    assert stream_options(None, None, None, platform='PS4', n8_lab=True)['quality'] == 'medium'
    assert stream_options(None, None, None, platform='PS5', n8_lab=True)['quality'] == 'medium'


def test_lab_flag_uuid_precedes_name_and_is_strict():
    cfg = NS(consoles={'uuid': {'n8_passthrough_lab_enabled': False},
                       'PS5-test': {'n8_passthrough_lab_enabled': True}})
    body = {'target': {'console_name': 'PS5-test', 'console_name_unique': True}}
    assert not resolve_console_flag(cfg, 'uuid', body, 'n8_passthrough_lab_enabled')
    assert resolve_console_flag(cfg, 'other', body, 'n8_passthrough_lab_enabled')
    assert not resolve_console_flag(cfg, 'other', {}, 'n8_passthrough_lab_enabled')
    cfg.consoles['uuid']['n8_passthrough_lab_enabled'] = 'true'
    assert not resolve_console_flag(cfg, 'uuid', body, 'n8_passthrough_lab_enabled')


@pytest.mark.parametrize('lab', [False, True])
@pytest.mark.parametrize('n12', [False, True])
def test_connect_resolves_lab_and_overrides_only_selected_link(monkeypatch, lab, n12):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent import server
    class Runtime:
        def __init__(self, cfg, deps):
            self.link, self.job = deps.link, None
        def start_job(self, *args):
            return NS(state='ok', message='offline', step='done', data={})
    cfg = AgentConfig('unused','synthetic','synthetic',ps5_psn_native_enabled=True,
                      ps5_psn_1080p_enabled=True,ps5_psn_fps60_enabled=True,
                      consoles={'uuid':{'n8_passthrough_lab_enabled':lab,
                        'n12_auto_video': {'enabled': n12},
                        'video_quality_experiment':{'enabled':True,'source_resolution':'inherit'}},
                        'other': {'n8_passthrough_lab_enabled': False,
                        'n12_auto_video': {'enabled': False},
                        'video_quality_experiment': {'enabled': True, 'source_resolution': 'inherit'}}})
    monkeypatch.setattr(server,'ConsoleRuntime',Runtime)
    monkeypatch.setattr(server,'target_from',lambda *args:NS())
    app = server.create_app(cfg)
    with TestClient(app) as client:
        response = client.post('/v1/consoles/uuid/connect', json={
            'method':'remote_play_native','target':{'route':'internet_psn','platform_code':'PS5',
            'ps5_association':{'contract':'synthetic'},'psn_account_id':'synthetic'}},
            headers={'Authorization':'Bearer synthetic'})
        assert response.status_code == 200 and response.json()['ok']
        response = client.post('/v1/consoles/other/connect', json={
            'method':'remote_play_native','target':{'route':'internet_psn','platform_code':'PS5',
            'ps5_association':{'contract':'synthetic'},'psn_account_id':'synthetic'}},
            headers={'Authorization':'Bearer synthetic'})
        assert response.status_code == 200 and response.json()['ok']
    link = app.state.runtimes['uuid'].link
    other = app.state.runtimes['other'].link
    assert link.n8_passthrough_lab_enabled is lab
    assert (link.n12_auto_video is not None) is n12
    assert link._ps5_1080p is (not (lab or n12))
    assert link._ps5_fps60 is (not lab)
    assert link._ps5_720p_high is (lab or n12)
    assert other.n12_auto_video is None and not other.n8_passthrough_lab_enabled
    assert other._ps5_1080p and other._ps5_fps60 and not other._ps5_720p_high
    configured = server.configured_ps5_video_quality(cfg,link.video_quality_experiment,n8_lab=lab)
    assert configured['console_request']['bitrate_kbps'] == (10000 if lab else 15000)


@pytest.mark.asyncio
async def test_native_source_request_preserves_conservative_refusal(monkeypatch):
    from contextlib import asynccontextmanager
    from remoteplay.psn.native import open_authorized_connection
    from remoteplay.psn.media import MediaNegotiationError
    from test_ps5_psn_1080p import Store
    calls = []
    @asynccontextmanager
    async def connection(*args, **kw):
        calls.append((kw['resolution'], kw['quality'], kw['fps']))
        if kw['quality'] == 'high':
            raise MediaNegotiationError('recusa sintetica')
        yield NS()
    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    receiver = NS(latest_video=None, n8_passthrough_lab_enabled=True)
    target = NS(platform='PS5', ps5_psn_authorized=True, psn_account_id='synthetic', psn_device_uid='ab'*32)
    async with open_authorized_connection(None, Store(), target, receiver, None, enabled=True,
                                          ps5_1080p=True, ps5_720p_high=True):
        pass
    assert calls == [('1080p','high',30),('720p','high',30),('720p','medium',30)]


@pytest.mark.parametrize('width', [1280, 1920])
@pytest.mark.parametrize('lab,cap,fallback', [(True,10000,False), (True,6000,True), (False,10000,True)])
def test_hub_source_guard_and_nvenc_fallback(monkeypatch, width, lab, cap, fallback):
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import perf_diagnostics
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from test_h264_main import main_codec
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False)
        frame = av.VideoFrame(width, width * 9 // 16, 'yuv420p')
        link = NS(running=True, video_fps=30, video_max_width=width, video_frame=lambda: frame,
                  n8_passthrough_lab_enabled=lab,
                  video_quality_experiment=QualityExperiment(enabled=True, mode='passthrough', max_kbps=10000))
        buffer = EncodedH264Buffer()
        link.encoded_video_track = lambda decoded: buffer.make_track(lambda: None, decoded)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            offer.media[0].rtp.codecs = [main_codec()]
            offer.media[0].fmt = [110]
            await hub.answer('offline', 'offline', dict(type='offer', sdp=str(offer), max_kbps=cap), link)
            assert hub.peers['offline']['video'].fallback is fallback
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


@pytest.mark.parametrize('lab,expected', [(False,6000000),(True,10000000)])
def test_nvenc_matched_720p_ceiling_stays_under_panel(monkeypatch, lab, expected):
    from consoleagent import video_encoder as ve
    from test_h264_main import main_codec
    q = QualityExperiment(enabled=True, max_kbps=10000)
    e = ve.QualityNVENC(10000, q, main_codec())
    e.n8_passthrough_lab_enabled = lab
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda *a: iter([]))
    list(e._encode_frame(NS(width=1280), False))
    assert e.max_bitrate == expected
    e.session_ceiling = 5000000
    list(e._encode_frame(NS(width=1280), False))
    assert e.max_bitrate == 5000000


def test_lab_transition_reason_logged_with_diagnostics_off(caplog):
    import logging
    from test_h264_repasse import track
    _, encoded = track()
    encoded.configure_tolerance(True)
    encoded.n8_lab_logging = True
    caplog.set_level(logging.INFO)
    encoded.use_fallback('banda_persistente')
    assert encoded.fallback
    assert any('causa=banda_persistente duracao_modo_s=' in r.message for r in caplog.records)


@pytest.mark.parametrize('target', ['invalid', ['invalid'], 42, True])
def test_lab_enabled_rejects_non_dict_target_without_exception(target):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app
    cfg = AgentConfig('unused', 'synthetic', 'synthetic', consoles={'uuid': {
        'n8_passthrough_lab_enabled': True, 'video_quality_experiment': {'enabled': True}}})
    with TestClient(create_app(cfg)) as client:
        response = client.post('/v1/consoles/uuid/connect', json={
            'method': 'remote_play_native', 'target': target},
            headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 422


@pytest.mark.parametrize('mode', ['encode', 'passthrough'])
def test_lab_on_mobile_capacity_keeps_safe_ceiling(monkeypatch, caplog, mode):
    from consoleagent import perf_diagnostics, video_encoder as ve
    from consoleagent.webrtc import WebRtcHub
    from test_f14_mobile import offer_for
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False)
        frame = av.VideoFrame(1280, 720, 'yuv420p')
        link = NS(running=True, video_fps=30, video_max_width=1280, video_frame=lambda: frame,
                  n8_passthrough_lab_enabled=True, video_quality_experiment=QualityExperiment(
                      enabled=True, mode=mode, max_kbps=10000, mobile_capacity_fallback=True))
        try:
            sdp = await offer_for(peer, ('42e01f',))
            with caplog.at_level('INFO'):
                answer, _ = await hub.answer('offline', 'offline', dict(type='offer', sdp=sdp,
                    device_family='ios', max_kbps=10000), link)
            entry = hub.peers['offline']
            codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            sender = next(t.sender for t in entry['pc'].getTransceivers() if t.kind == 'video')
            assert (await sender._next_encoded_frame(codec, entry['video'])).payloads
            encoder = sender._RTCRtpSender__encoder.encoder
            assert type(encoder) is ve.CapacityH264
            assert encoder.max_bitrate == 6000000
            assert not getattr(encoder, 'n8_passthrough_lab_enabled', False)
            assert 'event=h264.mobile_capacity' in caplog.text
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


@pytest.mark.parametrize('trigger,cause', [('sps','perfil_nivel'), ('remb','banda_persistente'),
                                         ('damage','dano'), ('timeout','prazo')])
def test_lab_logging_preserves_safety_fallbacks(monkeypatch, caplog, trigger, cause):
    from remoteplay.media import encoded_h264 as h264
    from test_h264_repasse import track, bandwidth, PPS, IDR
    caplog.set_level('INFO')
    clock = [100.]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    buffer, encoded = track()
    encoded.configure_tolerance(True)
    encoded.n8_lab_logging = True
    if trigger == 'sps':
        assert buffer.push(b'\x00\x00\x01\x67\x64\x00\x1f' + PPS + IDR)
    elif trigger in ('remb', 'damage'):
        for step in range(4 if trigger == 'remb' else 1):
            bandwidth(encoded, clock, 100. + step)
        if trigger == 'damage':
            encoded.report_damage('perda')
    else:
        async def sleep(_):
            clock[0] += 2.01
        monkeypatch.setattr(h264.asyncio, 'sleep', sleep)
    with caplog.at_level('INFO'):
        assert isinstance(asyncio.run(encoded.recv()), av.VideoFrame)
    assert encoded.fallback
    assert any(f'causa={cause} ' in r.message for r in caplog.records)


@pytest.mark.parametrize('lab', [False, True])
@pytest.mark.parametrize('retryable', [False, True])
def test_missing_receiver_does_not_reclassify_transport_error(monkeypatch, lab, retryable):
    from consoleagent import links
    from test_identity_c1 import target
    link = links.PsnLink()
    link.n8_passthrough_lab_enabled = lab
    monkeypatch.setattr(link, 'stop', lambda: None)
    monkeypatch.setattr(links, '_rp', lambda: (None, None, None))
    monkeypatch.setattr(links, '_make_receiver', lambda *a, **kw: None)
    monkeypatch.setattr(link, '_ensure_loop', lambda: None)
    error = RuntimeError('synthetic transport')
    error.retryable = retryable
    def result(**kwargs):
        raise error
    def schedule(coro, loop):
        coro.close()
        return NS(result=result)
    monkeypatch.setattr(links.asyncio, 'run_coroutine_threadsafe', schedule)
    with pytest.raises(links.LinkError) as caught:
        link.start(target(), sleep=lambda seconds: None)
    assert caught.value.retryable is retryable
    assert link.receiver is None


@pytest.mark.parametrize('has_runtime', [False, True])
def test_idle_quality_endpoint_resolves_lab_without_runtime_link(has_runtime):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app
    cfg = AgentConfig('unused', 'synthetic', 'synthetic', consoles={'uuid': {
        'n8_passthrough_lab_enabled': True, 'video_quality_experiment': {
            'enabled': True, 'source_resolution': '1080p', 'max_kbps': 10000}}})
    app = create_app(cfg)
    if has_runtime:
        app.state.runtimes['uuid'] = NS(link=None)
    with TestClient(app) as client:
        response = client.get('/v1/consoles/uuid/video-quality',
                              headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 200
    assert response.json()['active_session'] is False
    assert response.json()['configured']['console_request']['bitrate_kbps'] == 10000
