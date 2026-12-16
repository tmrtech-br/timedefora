"""Opt-out da consulta GPU: negociação offline, sem driver ou subprocesso real."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import Mock

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection
from aiortc.sdp import SessionDescription

from consoleagent.video_quality import QualityExperiment
from test_h264_main import main_codec, no_network


@pytest.mark.parametrize('raw', [None, {}, {'host_sampling': True}])
def test_default_keeps_host_sampling(raw, caplog):
    assert QualityExperiment.from_local(raw).host_sampling is True
    assert not caplog.records


@pytest.mark.parametrize('value', [None, 0, 1, 'false', [], {}, 0.0])
def test_invalid_is_ignored_without_changing_other_options(value, caplog):
    raw = dict(enabled=True, host_sampling=value, max_kbps=10000)
    q = QualityExperiment.from_local(raw)
    assert q.host_sampling is True and q.enabled is True and q.max_kbps == 10000
    assert raw['host_sampling'] is value
    assert [r.message for r in caplog.records] == ['host_sampling']


def test_host_sampling_is_keyword_only_and_preserves_positional_signature():
    import inspect
    assert inspect.signature(QualityExperiment).parameters['host_sampling'].kind is inspect.Parameter.KEYWORD_ONLY


@pytest.mark.asyncio
@pytest.mark.parametrize('raw,expected', [({}, True), ({'host_sampling': True}, True),
    ({'host_sampling': False}, False), ({'host_sampling': 'false'}, True)])
async def test_hub_gates_task_and_gpu_subprocess(monkeypatch, tmp_path, caplog, raw, expected):
    import subprocess
    from consoleagent import perf_diagnostics
    from consoleagent.webrtc import WebRtcHub
    from consoleagent.perf_diagnostics import PerformanceDiagnostics
    async def noop(*a): pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    perf = PerformanceDiagnostics(tmp_path, 'ps5')
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: perf)
    sampled = asyncio.Event()
    loop = asyncio.get_running_loop()
    def fake_run(command, **kw):
        assert expected, 'opt-out chamou subprocesso'
        assert command[0] == 'nvidia-smi'
        loop.call_soon_threadsafe(sampled.set)
        return NS(returncode=0, stdout='12, 8, 1024\n')
    run = Mock(side_effect=fake_run)
    monkeypatch.setattr(subprocess, 'run', run)
    q = QualityExperiment.from_local(dict(enabled=True, **raw))
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = WebRtcHub(audio=False, prefer_h264=True)
    link = NS(running=True, video_fps=30, video_max_width=1920,
              video_frame=lambda: av.VideoFrame(1920, 1080, 'yuv420p'),
              video_quality_experiment=q)
    try:
        peer.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await peer.createOffer()).sdp)
        offer.media[0].rtp.codecs = [main_codec()]
        offer.media[0].fmt = [110]
        with caplog.at_level('INFO'):
            await hub.answer('offline', 'offline', dict(type='offer', sdp=str(offer)), link)
        entry = hub.peers['offline']
        assert entry['performance'] is perf
        if expected:
            assert isinstance(entry['quality_host_task'], asyncio.Task)
            await asyncio.wait_for(sampled.wait(), 2)
            assert run.call_count == 1
        else:
            assert 'quality_host_task' not in entry
            await asyncio.sleep(0)
            run.assert_not_called()
        assert caplog.text.count('quality_host_sampling aplicado=false') == (0 if expected else 1)
    finally:
        await hub.close('offline')
        for entry in hub._closing.get('offline', ()):
            await entry['closing_task']
        await peer.close()
