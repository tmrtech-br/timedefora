"""F0: telemetria apenas (vídeo, origem, controles, oferta). Nenhum comportamento muda com a flag desligada."""
import json
import logging
from types import SimpleNamespace

import pytest

from consoleagent import media_telemetry as mt
from consoleagent.config import AgentConfig, ConfigError
from consoleagent.video_quality import DirectFloor


# ---------- F0.1 ----------
class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def make_floor(**kw):
    clock = Clock()
    floor = DirectFloor(4_000_000, now=clock, **kw)
    return floor, clock


def test_floor_zero_reasons_and_unchanged_values():
    floor, clock = make_floor(fast=True)
    seen = []
    floor.on_zero = seen.append
    assert floor.value('turn', .005) == 0
    assert floor.value('direto', .005) == 0          # sem RR
    floor.report(0)
    assert floor.value('direto', None) == 0           # sem RTT
    assert floor.value('direto', .030) == 0           # RTT alto
    clock.now += 20
    floor.report(1)
    assert floor.value('direto', .005) == 0           # perda
    floor.report(0)
    clock.now += 1
    floor.report(0)
    assert floor.value('direto', .005) == 0           # recuperando (dano recente)
    clock.now += 20
    floor.report(0)
    assert floor.value('direto', .005) == 4_000_000   # saudável: valor idêntico ao legado
    assert seen == ['route', 'no_rr', 'no_rtt', 'rtt_high', 'loss', 'recovering']


def test_floor_zero_counts_transitions_not_evaluations():
    floor, _ = make_floor()
    seen = []
    floor.on_zero = seen.append
    for _ in range(50):
        floor.value('turn', .005)
    assert seen == ['route']


def test_floor_rtt_rise_reason():
    floor, clock = make_floor(fast=True)
    seen = []
    floor.on_zero = seen.append
    floor.report(0)
    floor.value('direto', .002)
    clock.now += 20
    floor.report(0)
    assert floor.value('direto', .015) == 0
    assert seen[-1] == 'rtt_rise'


def test_diagnostics_series_remb_raw_filtered_and_reconfig():
    d = mt.VideoDiagnostics()
    d.snapshot()
    d.rtp_sent(1000)
    d.remb(8_000_000)
    d.remb_filtered(6_000_000)
    d.target_filtered(6_000_000)
    d.series_tick()
    d.reconfig('rate_down_urgent', 6_000_000, 2_000_000)
    d.reconfig('bogus')
    d.floor_zero('rtt_high')
    row = d.snapshot()
    sample = row['series_1hz'][0]
    assert sample['remb_raw_bps'] == 8_000_000 and sample['remb_filtered_bps'] == 6_000_000
    assert sample['target_bps'] == 6_000_000 and sample['effective_bps'] == 8000
    assert sample['bytes_20ms_max'] == 1000
    event = row['remb_events'][0]
    assert event['bps'] == 8_000_000 and event['bps_filtered'] == 6_000_000
    assert row['reconfig_rate_down_urgent'] == 1 and row['reconfig_other'] == 1
    assert row['reconfig_events'][0]['applied_bps'] == 2_000_000
    assert row['floor_zero_rtt_high'] == 1 and row['floor_zero_last'] == 'rtt_high'
    assert 'series_1hz' not in d.snapshot()           # janela seguinte começa limpa


def test_observed_encoder_forwards_reconfig_causes():
    d = mt.VideoDiagnostics()
    encoder = SimpleNamespace(rate_events=[(1, 'rate_up', 2_000_000, 2_500_000)], rate_event_seq=1)
    observed = mt.ObservedEncoder(SimpleNamespace(rate_events=[], rate_event_seq=0), SimpleNamespace(diagnostics=d, performance=None))
    observed.encoder = encoder
    observed._report_reconfig_causes({'resolution': 2})
    row = d.snapshot()
    assert row['reconfig_resolution'] == 2 and row['reconfig_rate_up'] == 1
    observed._report_reconfig_causes({})
    assert 'reconfig_rate_up' not in d.snapshot()    # evento não é repetido


# ---------- F0.2 ----------
def test_source_per_second_sizes_and_resolution_changes():
    d = mt.VideoDiagnostics()
    d.snapshot()
    d.received(30000)
    d.source_keyframe(30000)
    d.received(2000)
    d.received(4000)
    d.source_origin(width=1280, height=720, reorder=2)
    d.source_origin(width=1920, height=1080)
    row = d.snapshot()
    seconds = row['source_per_second']
    assert sum(x['bytes'] for x in seconds) == 36000
    assert sum(x['key_bytes'] for x in seconds) == 30000
    assert max(x['max_au_bytes'] for x in seconds) == 30000
    assert row['source_keyframe_mean_bytes'] == 30000
    assert row['source_p_mean_bytes'] == 3000
    assert row['source_resolution_changes'] == 1 and row['source_reorder'] == 2


def test_launch_spec_logs_requested_bitrate(caplog):
    from pyremoteplay import stream_packets
    with caplog.at_level(logging.INFO, logger='pyremoteplay.stream_packets'):
        try:
            stream_packets.get_launch_spec(b'\0' * 16, 'PS5', '720p', 'high', 'default', 'h264', False, 20, 1454)
        except Exception:
            pass
    text = ' '.join(r.getMessage() for r in caplog.records)
    assert 'event=ps5.pedido bwKbpsSent=' in text and 'maxFps=' in text


# ---------- F0.3 ----------
def _controller(clock):
    from pyremoteplay.controller import Controller
    sent = []
    session = SimpleNamespace(is_ready=True, is_stopped=False,
                              stream=SimpleNamespace(send_feedback=lambda *a, **k: sent.append(1)))
    return Controller(session), sent


def test_controller_flags_keepalive_resend(monkeypatch):
    import pyremoteplay.controller as module
    now = [10.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: now[0])
    controller, sent = _controller(now)
    flags = []
    controller.on_state_sent = lambda t: flags.append(controller.last_state_was_keepalive)
    controller.stick('right', point=(.5, 0.0))
    controller.update_sticks()
    now[0] += .25
    controller.update_sticks()
    controller.stick('right', point=(.1, 0.0))
    controller.update_sticks()
    assert flags == [False, True, False]


def test_direct_pad_splits_keepalive_from_real_rate():
    from consoleagent.links import DirectPad
    controller = SimpleNamespace(on_state_sent=None, last_state_was_keepalive=False)
    pad = DirectPad(controller)
    for i, keep in enumerate((False, True, False, True)):
        controller.last_state_was_keepalive = keep
        controller.on_state_sent(float(i))
    assert len(pad.send_timing.samples) == 1 and len(pad.keepalive_timing.samples) == 1
    assert pad.keepalive_timing.metric == 'console_keepalive_interval'


def test_control_trace_flag_validated_and_default_off():
    assert AgentConfig.__dataclass_fields__['control_trace_enabled'].default is False


@pytest.mark.parametrize('flag', [True, False])
def test_create_app_flag_enables_control_trace(monkeypatch, flag):
    """create_app grava os.environ (global do processo) quando a flag está ligada; desligada não toca."""
    import os
    from consoleagent import server
    monkeypatch.delenv('CONTROL_TRACE_ENABLED', raising=False)
    cfg = AgentConfig(api_url='http://x', agent_token='t', api_to_agent_token='u', control_trace_enabled=flag)
    try:
        server.create_app(cfg)
        assert os.environ.get('CONTROL_TRACE_ENABLED') == ('true' if flag else None)
    finally:
        os.environ.pop('CONTROL_TRACE_ENABLED', None)


def test_fmtp_values_reject_dotted_quads():
    sdp = OFFER.replace('profile-level-id=42e01f', 'profile-level-id=42e01f;x-addr=1.2.3.4')
    assert all('x-addr' not in r for r in mt.offer_codec_summary(sdp))


# ---------- F0.4 ----------
OFFER = """v=0\r
o=- 4611731400430051336 2 IN IP4 203.0.113.9\r
s=-\r
t=0 0\r
m=video 9 UDP/TLS/RTP/SAVPF 96 97 98\r
c=IN IP4 203.0.113.9\r
a=ice-ufrag:SECRETUFRAG\r
a=ice-pwd:SECRETPWDSECRETPWDSECRETPWD\r
a=fingerprint:sha-256 AA:BB:CC\r
a=mid:0\r
a=sendrecv\r
a=rtcp-mux\r
a=rtpmap:96 H264/90000\r
a=fmtp:96 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f\r
a=rtpmap:97 H264/90000\r
a=fmtp:97 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=640c1f\r
a=rtpmap:98 VP8/90000\r
"""


def test_offer_codec_summary_has_full_fmtp_without_personal_data(caplog):
    rows = mt.offer_codec_summary(OFFER)
    assert {r['profile-level-id'] for r in rows} == {'42e01f', '640c1f'}
    assert all(r['packetization-mode'] == '1' and r['level-asymmetry-allowed'] == '1' for r in rows)
    with caplog.at_level(logging.INFO, logger='consoleagent.media_telemetry'):
        mt.log_offer_codecs('oferta', OFFER, 'ios')
    line = caplog.records[-1].getMessage()
    assert 'event=webrtc.codecs direcao=oferta device_family=ios' in line
    for secret in ('203.0.113.9', 'SECRETUFRAG', 'SECRETPWD', 'AA:BB'):
        assert secret not in line
    json.loads(line.split('h264=', 1)[1])


def test_offer_logging_never_raises_on_bad_sdp():
    mt.log_offer_codecs('oferta', 'lixo', 'x')
