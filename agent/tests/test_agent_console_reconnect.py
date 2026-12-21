"""Reconexão autônoma durante sessão, sem hardware ou log de produção."""
import threading
import time

from test_job_isolation import runtime, target


def test_webrtc_video_resumes_with_new_receiver_without_stale_frame():
    """Cliente WebRTC real recebe preto na queda e a imagem do receiver novo na volta."""
    import asyncio
    from types import SimpleNamespace
    import pytest
    av = pytest.importorskip('av')
    np = pytest.importorskip('numpy')
    rtc = pytest.importorskip('aiortc')
    from consoleagent.webrtc import _require, make_link_video_track

    _require()  # Como o agente, antes do primeiro peer: sem a adaptação DTLS 1.2 (card #341) não conecta.

    def frame(color):
        pixels = np.zeros((180, 320, 3), dtype=np.uint8)
        pixels[:, :] = color
        return av.VideoFrame.from_ndarray(pixels, format='rgb24')

    class Link:
        running = True
        receiver = SimpleNamespace(latest_video=frame((255, 0, 0)))
        def video_frame(self):
            return self.receiver.latest_video

    async def run():
        link = Link()
        config = rtc.RTCConfiguration(iceServers=[])
        sender, browser = rtc.RTCPeerConnection(config), rtc.RTCPeerConnection(config)
        got = asyncio.get_running_loop().create_future()
        browser.on('track', lambda track: got.set_result(track))
        sender.addTrack(make_link_video_track(link))
        try:
            await sender.setLocalDescription(await sender.createOffer())
            await browser.setRemoteDescription(sender.localDescription)
            await browser.setLocalDescription(await browser.createAnswer())
            await sender.setRemoteDescription(browser.localDescription)
            track = await asyncio.wait_for(got, 5)
            async def see(channel=None):
                for _ in range(40):
                    pixels = (await asyncio.wait_for(track.recv(), 5)).to_ndarray(format='rgb24')
                    means = pixels.mean(axis=(0, 1))
                    if (means.max() < 20 if channel is None else means[channel] > 180):
                        return
                pytest.fail('O cliente não recebeu a imagem esperada após a troca de receiver')
            await see(0)
            link.running = False
            await see()
            link.receiver = SimpleNamespace(latest_video=frame((0, 0, 255)))
            link.running = True
            await see(2)
        finally:
            await sender.close()
            await browser.close()
    asyncio.run(run())


def wait_until(predicate, timeout=3):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(.01)
    assert predicate()


def test_drop_reconnects_without_new_request_and_releases_pad(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', .01, raising=False)
    rt.start_job(target(), 'prepare', {'slug': 'a'})
    assert rt.start_session('s1')[0]
    pad = rt.pad
    closed = []
    monkeypatch.setattr(pad, 'close', lambda: closed.append(True))
    count = link.starts
    link.stop()
    try:
        wait_until(lambda: link.starts > count and rt.streaming)
        assert closed
        assert rt.job.kind == 'connect' and rt.session_id == 's1'
    finally:
        rt.revoke('s1')


def test_final_stop_rejects_delayed_start_without_reconnecting(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'connect')
    assert rt.start_session('s1')[0]
    rt.retire_session('s1')
    rt.revoke('s1')
    starts = link.starts
    assert not rt.start_session('s1')[0]
    assert not rt.start_stream(target(), 's1')[0]
    assert rt.session_retired('s1')
    assert link.starts == starts


def test_local_safety_ceiling_stops_new_attempts(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'connect')
    assert rt.start_session('s1')[0]
    try:
        link.stop()
        rt._down_since = time.monotonic() - rt.RECONNECT_LIMIT - 1
        starts = link.starts
        assert rt.start_job(target(), 'connect').state == 'failed'
        assert link.starts == starts
    finally:
        rt.revoke('s1')


def test_rejoining_same_session_preserves_outage_ids(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    rt.start_job(target(), 'connect')
    assert rt.start_session('s1')[0]
    try:
        link.stop()
        first = rt.stream_status()['outages'][0]['sequence']
        rt.start_job(target(), 'connect')
        assert rt.stream_status()['outages'][0]['ended_seconds_ago'] is not None
        rt.revoke('s1')
        assert rt.start_session('s1')[0]
        assert rt.stream_status()['outages'][0]['sequence'] == first
        link.stop()
        assert rt.stream_status()['outages'][-1]['sequence'] != first
    finally:
        rt.revoke('s1')


def test_stop_cancels_pending_stream_start_before_session_binding(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'connect')
    link.stop()
    entered, release = threading.Event(), threading.Event()
    original = link.start
    def start(t, sleep):
        entered.set()
        assert release.wait(3)
        return original(t, sleep)
    monkeypatch.setattr(link, 'start', start)
    assert not rt.start_stream(target(), 's1')[0]
    job = rt.job
    try:
        assert entered.wait(1)
        rt.retire_session('s1')
        rt.revoke('s1')
    finally:
        release.set()
        job.thread.join(2)
    assert job.cancelled.is_set() and not rt.streaming


def test_revoke_cancels_reconnection_and_no_duplicate_job(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', .01, raising=False)
    rt.start_job(target(), 'connect')
    assert rt.start_session('s1')[0]
    entered, release = threading.Event(), threading.Event()
    original = link.start
    starts = []
    def start(t, sleep):
        starts.append(t)
        entered.set()
        assert release.wait(3)
        return original(t, sleep)
    monkeypatch.setattr(link, 'start', start)
    link.stop()
    try:
        assert entered.wait(2)
        job = rt.job
        assert rt.start_job(target(), 'connect', wait=0) is job
        rt.input('s1', {'name': 'cross', 'pressed': True})
        assert rt.pad is None
        rt.revoke('s1')
        release.set()
        job.thread.join(2)
        assert job.cancelled.is_set() and not rt.streaming
        assert rt.session_id is None and len(starts) == 1
    finally:
        release.set()
        rt.revoke('s1')


def test_status_dates_outage_at_last_video_and_retains_it_across_retry(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'connect')
    assert rt.start_session('s1')[0]
    try:
        monkeypatch.setattr(link, 'last_video_at', time.monotonic() - 7, raising=False)
        link.stop()
        state = rt.stream_status()
        assert state['session_active'] and not state['streaming']
        assert 7 <= state['seconds_without_video'] < 8
    finally:
        rt.revoke('s1')
