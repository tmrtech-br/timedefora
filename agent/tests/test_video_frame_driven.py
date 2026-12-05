"""MEL-0082: a trilha de vídeo envia o quadro quando ele chega do console (opcional)."""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS

import av
import pytest

from consoleagent.config import AgentConfig, ConfigError, load
from consoleagent.links import _make_receiver
from consoleagent.webrtc import WebRtcHub, make_link_video_track


class Base:
    pass


def _frame(value):
    frame = av.VideoFrame(64, 36, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([value]) * plane.buffer_size)
    return frame


def _setup(**kwargs):
    receiver = _make_receiver(Base)
    link = NS(receiver=receiver, running=True, video_fps=30, video_frame=lambda: receiver.latest_video)
    return receiver, make_link_video_track(link, 64, **kwargs)


def _later(delay, receiver, frame):
    timer = threading.Timer(delay, receiver.handle_video, (frame,))
    timer.start()
    return timer


def test_default_is_off():
    assert AgentConfig('', '', '').video_frame_driven_enabled is False
    assert WebRtcHub().video_frame_driven_enabled is False


@pytest.mark.parametrize('value', ['"true"', '1', 'null'])
def test_config_requires_boolean(tmp_path, value):
    path = tmp_path / 'config.json'
    path.write_text('{"api_url": "x", "agent_token": "t", "api_to_agent_token": "u", '
                    f'"video_frame_driven_enabled": {value}}}', encoding='utf-8')
    with pytest.raises(ConfigError, match='video_frame_driven_enabled'):
        load(path)


def test_receiver_notifies_listeners_until_removed():
    receiver = _make_receiver(Base)
    calls = []
    listener = lambda: calls.append(receiver.latest_video)
    first = _frame(10)
    receiver.add_video_listener(listener)
    receiver.handle_video(first)
    receiver.remove_video_listener(listener)
    receiver.remove_video_listener(listener)       # remover de novo não falha
    receiver.handle_video(_frame(20))
    assert calls == [first]


def test_closed_loop_listener_does_not_break_receiver():
    receiver = _make_receiver(Base)

    def closed():
        raise RuntimeError('Event loop is closed')

    receiver.add_video_listener(closed)
    receiver.handle_video(_frame(10))
    assert receiver.video_frames == 1


@pytest.mark.asyncio
async def test_track_waits_for_each_new_frame():
    receiver, track = _setup(frame_driven=True)
    sent, timers = [], []
    try:
        for index, value in enumerate((20, 60, 100)):
            # Chegada irregular, depois do instante em que um relógio fixo de 30 FPS amostraria.
            timers.append(_later(.045 if index else .02, receiver, _frame(value)))
            frame = await track.recv()
            sent.append((bytes(frame.planes[0])[0], frame.pts))
    finally:
        track.stop()
        for timer in timers:
            timer.join()
    assert [value for value, _ in sent] == [20, 60, 100]
    assert sent[0][1] < sent[1][1] < sent[2][1]
    assert all(pts % 3000 == 0 for _, pts in sent)      # H.264 usa base 1/30


@pytest.mark.asyncio
async def test_track_sends_pending_frame_without_waiting_for_clock():
    receiver, track = _setup(frame_driven=True)
    try:
        receiver.handle_video(_frame(20))
        await track.recv()
        receiver.handle_video(_frame(60))
        started = time.monotonic()
        frame = await track.recv()
        assert time.monotonic() - started < .025
        assert bytes(frame.planes[0])[0] == 60
    finally:
        track.stop()


@pytest.mark.asyncio
async def test_track_keeps_stream_alive_when_image_stops():
    receiver, track = _setup(frame_driven=True)
    try:
        receiver.handle_video(_frame(20))
        first_pts = (await track.recv()).pts
        started = time.monotonic()
        second = await asyncio.wait_for(track.recv(), 1.0)
        assert .05 <= time.monotonic() - started < .5
        assert bytes(second.planes[0])[0] == 20 and second.pts > first_pts
    finally:
        track.stop()


@pytest.mark.asyncio
async def test_link_without_receiver_keeps_fixed_clock():
    link = NS(running=True, video_fps=30, video_frame=lambda: _frame(20))
    track = make_link_video_track(link, 64, frame_driven=True)
    try:
        first_pts = (await track.recv()).pts
        second_pts = (await track.recv()).pts
        assert second_pts - first_pts >= 3000 and (second_pts - first_pts) % 3000 == 0
    finally:
        track.stop()


@pytest.mark.asyncio
async def test_disabled_keeps_fixed_clock():
    receiver, track = _setup()
    try:
        receiver.handle_video(_frame(20))
        first_pts = (await track.recv()).pts
        second_pts = (await track.recv()).pts
        assert second_pts - first_pts >= 3000 and (second_pts - first_pts) % 3000 == 0
    finally:
        track.stop()


@pytest.mark.asyncio
async def test_burst_never_repeats_pts_in_h264_timebase():
    receiver, track = _setup(frame_driven=True)
    pts = []
    try:
        for value in range(20, 80, 10):
            receiver.handle_video(_frame(value))
            pts.append((await track.recv()).pts)
    finally:
        track.stop()
    ticks = [value // 3000 for value in pts]
    assert ticks == sorted(set(ticks))


@pytest.mark.asyncio
async def test_frame_published_between_wake_and_read_is_not_sent_twice():
    receiver = _make_receiver(Base)
    newer = _frame(60)
    reads = []

    def read():
        if not reads:
            receiver.handle_video(newer)           # chega depois do aviso, antes da leitura
        reads.append(1)
        return receiver.latest_video

    link = NS(receiver=receiver, running=True, video_fps=30, video_frame=read)
    track = make_link_video_track(link, 64, frame_driven=True)
    try:
        receiver.handle_video(_frame(20))
        assert await track.recv() is newer
        started = time.monotonic()
        await track.recv()
        assert time.monotonic() - started >= .05  # nada novo: espera o prazo, não repete na hora
    finally:
        track.stop()


@pytest.mark.asyncio
async def test_waiting_does_not_hold_an_executor_thread():
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)
    receiver, track = _setup(frame_driven=True)
    try:
        pending = asyncio.create_task(track.recv())
        await asyncio.sleep(.01)
        await asyncio.wait_for(loop.run_in_executor(None, lambda: None), .03)
        receiver.handle_video(_frame(20))
        await pending
    finally:
        track.stop()
    assert not receiver._video_listeners


@pytest.mark.asyncio
async def test_rate_limited_track_keeps_fixed_clock():
    receiver, track = _setup(frame_driven=True)
    track.frame_rate = 15                          # limite imposto pelo codec negociado
    try:
        receiver.handle_video(_frame(20))
        first_pts = (await track.recv()).pts
        receiver.handle_video(_frame(60))
        assert (await track.recv()).pts - first_pts >= 6000
    finally:
        track.stop()
