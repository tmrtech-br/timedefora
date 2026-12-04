"""MEL-0062: decoded delivery, isolated from consoles and services."""
import asyncio
import time
from types import SimpleNamespace as NS

import av
import pytest

from consoleagent.links import _make_receiver
from consoleagent.webrtc import make_link_video_track


def rig(fps=30):
    receiver = _make_receiver(object)
    link = NS(receiver=receiver, running=True, video_fps=fps)
    link.video_frame = lambda: link.receiver.latest_video if link.receiver else None
    return link, make_link_video_track(link)


def image():
    return av.VideoFrame(64, 64, 'yuv420p')


@pytest.mark.asyncio
async def test_receive_waits_for_arrival_instead_of_sampling_duplicate():
    link, track = rig()
    first, second = image(), image()
    link.receiver.handle_video(first)
    assert await track.recv() is first
    pending = asyncio.create_task(track.recv())
    await asyncio.sleep(.06)
    assert not pending.done(), 'recv sampled a duplicate before a new arrival'
    link.receiver.handle_video(second)
    assert await asyncio.wait_for(pending, .2) is second
    track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('fps', [30, 60])
async def test_each_arrival_has_source_timing_at_30_and_60_fps(fps):
    link, track = rig(fps)
    previous_pts = previous_arrival = None
    for _ in range(12):
        pending = asyncio.create_task(track.recv())
        await asyncio.sleep(1 / fps)
        frame = image()
        link.receiver.handle_video(frame)
        arrived = link.receiver.last_video_at
        assert await asyncio.wait_for(pending, .5) is frame
        if previous_pts is not None:
            assert abs((frame.pts - previous_pts) / 90000 - (arrived - previous_arrival)) < .001
        previous_pts, previous_arrival = frame.pts, arrived
    track.stop()


@pytest.mark.asyncio
async def test_burst_keeps_only_latest_and_does_not_replay_backlog():
    link, track = rig()
    for _ in range(100):
        latest = image()
        link.receiver.handle_video(latest)
    assert await track.recv() is latest
    pts = latest.pts
    pending = asyncio.create_task(track.recv())
    await asyncio.sleep(.05)
    assert not pending.done()
    newest = image()
    link.receiver.handle_video(newest)
    assert await asyncio.wait_for(pending, .5) is newest
    assert newest.pts > pts
    track.stop()


@pytest.mark.asyncio
async def test_negotiated_h264_limit_keeps_latest_arrival_at_30_fps():
    link, track = rig(60)
    track.frame_rate = 30  # redução já feita pelo hub quando o navegador só aceita H.264
    link.receiver.handle_video(image())
    await track.recv()
    started = time.monotonic()
    link.receiver.handle_video(image())
    pending = asyncio.create_task(track.recv())
    await asyncio.sleep(.01)
    assert not pending.done()
    latest = image()
    link.receiver.handle_video(latest)
    assert await asyncio.wait_for(pending, .5) is latest
    assert time.monotonic() - started >= .025
    track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('empty', [False, True])
async def test_frozen_or_missing_source_keeps_sending_without_busy_loop(empty):
    link, track = rig()
    frame = image()
    if not empty:
        link.receiver.handle_video(frame)
    first = await asyncio.wait_for(track.recv(), .5)
    first_pts = first.pts
    started = time.monotonic()
    second = await asyncio.wait_for(track.recv(), .5)
    assert time.monotonic() - started >= .08
    assert second.pts > first_pts
    if empty:
        assert not any(bytes(second.planes[0]))  # tela preta
    else:
        assert second is frame
    second_pts = second.pts
    recovered = image()
    link.receiver.handle_video(recovered)
    assert await asyncio.wait_for(track.recv(), .5) is recovered
    assert recovered.pts > second_pts
    track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('disconnected', [False, True])
async def test_receiver_replacement_during_wait_never_delivers_old_frame(disconnected):
    link, track = rig()
    old = link.receiver
    old.handle_video(image())
    first_pts = (await track.recv()).pts
    pending = asyncio.create_task(track.recv())
    await asyncio.sleep(.02)
    link.receiver = None if disconnected else _make_receiver(object)
    if not disconnected:
        latest = image()
        link.receiver.handle_video(latest)
    old.handle_video(image())  # desperta a espera antiga durante a reconexão
    result = await asyncio.wait_for(pending, .5)
    assert result is not old.latest_video
    if not disconnected:
        assert result is latest
    assert result.pts > first_pts
    if disconnected:
        black_pts = result.pts
        link.receiver = _make_receiver(object)
        recovered = image()
        link.receiver.handle_video(recovered)
        assert await asyncio.wait_for(track.recv(), .5) is recovered
        assert recovered.pts > black_pts
    track.stop()


@pytest.mark.asyncio
async def test_media_revocation_while_waiting_discards_frame_permanently():
    from aiortc.mediastreams import MediaStreamError
    from consoleagent.webrtc import guard_track
    link, track = rig()
    allowed = [True]
    guard_track(track, lambda: allowed[0])
    link.receiver.handle_video(image())
    await track.recv()
    pending = asyncio.create_task(track.recv())
    await asyncio.sleep(.02)
    allowed[0] = False
    link.receiver.handle_video(image())
    with pytest.raises(MediaStreamError):
        await asyncio.wait_for(pending, .5)
    allowed[0] = True
    with pytest.raises(MediaStreamError):
        await track.recv()


@pytest.mark.asyncio
async def test_window_capture_keeps_fixed_clock_without_arrival_signal():
    import numpy as np
    from consoleagent.webrtc import make_video_track
    track = make_video_track(lambda: np.zeros((64, 64, 3), dtype=np.uint8))
    pts = [(await track.recv()).pts for _ in range(4)]
    assert all(b - a >= 3000 and (b - a) % 3000 == 0 for a, b in zip(pts, pts[1:]))
    track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('fps', [30, 60])
async def test_video_and_receiver_audio_share_elapsed_time_without_drift(fps):
    from consoleagent.links import make_receiver_audio_track
    link, video = rig(fps)
    audio = make_receiver_audio_track(link)

    async def produce():
        for _ in range(fps // 2 + 2):
            link.receiver.handle_video(image())
            await asyncio.sleep(1 / fps)

    async def consume_audio():
        for _ in range(25):
            frame = await audio.recv()
        return frame.pts / frame.sample_rate, time.monotonic()

    async def consume_video():
        for _ in range(fps // 2):
            frame = await video.recv()
        return float(frame.pts * frame.time_base), time.monotonic()

    producer = asyncio.create_task(produce())
    (a_pts, a_time), (v_pts, v_time) = await asyncio.gather(consume_audio(), consume_video())
    assert abs((v_pts - a_pts) - (v_time - a_time)) < .05
    await producer
    audio.stop()
    video.stop()
