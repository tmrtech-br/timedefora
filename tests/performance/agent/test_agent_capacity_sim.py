"""Simulated PS5 ConsoleAgent & WebRTC capacity benchmark (Card #264 corrected methodology).

Key methodological guarantees:
1. Real-time monotonic pacing (`StrictFramePacer`) at 30/60 FPS with zero catch-up bursts and
   explicit effective-duration denominators (`frames / effective_duration_s <= target_fps`).
2. Single-consumer WebRTC pipeline per session:
   `GameplayFramePool -> StrictFramePacer -> BoundedFrameQueue -> QueuedGameplayVideoTrack
    -> aiortc RTCRtpSender (H.264 via consoleagent.video_encoder.encoder_for) -> local ICE loopback
    -> pc_recv RemoteStreamTrack active drain`.
   Uses `RTCConfiguration(iceServers=[])` so zero external STUN traffic leaves the host.
3. Distinct accounting for `frames_produced`, `frames_encoded`, `frames_sent`, `frames_received`,
   plus stage-specific drops (`pacer`, `queue`, `encoder`, `transport_or_rx`) and queue wait/depth.
4. Explicit separation between per-frame encode latency (`p50`/`p95`/`p99`/`max` vs `33.33ms` @ 30 FPS
   or `16.67ms` @ 60 FPS budget) and pipeline throughput (`produced/encoded/sent/received FPS`, `Mbps`).
5. Warm-up isolation, inter-level cleanup + GC + cooldown with RAM retention tracking, and repetitions.
6. Explicit `libx264` vs `h264_nvenc` verification: probes real NVENC and flags unavailable/fallback
   honestly (`BLOCKED` / `FALLBACK_TO_SOFTWARE`) without ever simulating NVENC success.
7. Respects fail-closed `tests/performance/helpers/safety.py` guards and never extrapolates results
   to physical PS5 hardware.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import gc
import json
import math
import os
import platform
import shutil
import statistics
import sys
import time
from collections import deque
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

import psutil

if TYPE_CHECKING:
    import av
    from aiortc import MediaStreamTrack as _BaseMediaStreamTrack
else:
    try:
        from aiortc import MediaStreamTrack as _BaseMediaStreamTrack
    except ImportError:
        _BaseMediaStreamTrack = object

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENT_DIR = REPO_ROOT / "agent"
PERF_DIR = REPO_ROOT / "tests" / "performance"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))
if str(PERF_DIR) not in sys.path:
    sys.path.insert(0, str(PERF_DIR))

from config.settings import PerfConfig  # noqa: E402
from helpers.agent_bench import (  # noqa: E402
    ABSOLUTE_MAX_AGENT_SESSIONS,
    ABSOLUTE_MAX_BITRATE_KBPS,
    ABSOLUTE_MAX_FPS,
    ABSOLUTE_MAX_REPEATS,
    ABSOLUTE_MIN_BITRATE_KBPS,
    DEFAULT_HEIGHT,
    DEFAULT_QUEUE_MAXSIZE,
    DEFAULT_WIDTH,
    PHYSICAL_PS5_DISCLAIMER,
    BoundedFrameQueue,
    GameplayFramePool,
    QueuedFrame,
    SessionCounters,
    StrictFramePacer,
    aggregate_level_repetitions,
    frame_budget_ms,
    hardware_arg_for_encoder,
    normalize_hardware,
    probe_nvenc_availability,
    statistical_confidence_summary,
    summarize_gpu_samples,
    summarize_session,
    validate_benchmark_report,
)
from helpers.charts import write_bar_line_svg  # noqa: E402
from helpers.metrics import percentile  # noqa: E402
from helpers.safety import (  # noqa: E402
    SafetyError,
    _is_production_directory,
    assert_perf_opt_in,
    sanitize_message,
)
from helpers.sys_monitor import sample_nvidia_smi  # noqa: E402


def _load_encoder_for():
    from consoleagent.video_encoder import encoder_for

    return encoder_for


@contextlib.contextmanager
def _high_resolution_timer():
    """Request 1ms OS timer granularity on Windows so 30/60 FPS sleeps do not quantize to 15.6ms."""
    if sys.platform != "win32":
        yield
        return
    winmm = None
    enabled = False
    try:
        winmm = ctypes.WinDLL("winmm")
        enabled = winmm.timeBeginPeriod(1) == 0
    except Exception:
        enabled = False
    try:
        yield
    finally:
        if enabled and winmm is not None:
            try:
                winmm.timeEndPeriod(1)
            except Exception:
                pass


class QueuedGameplayVideoTrack(_BaseMediaStreamTrack):
    """Single-consumer aiortc video track fed by a BoundedFrameQueue."""

    kind = "video"

    def __init__(self, frame_queue: BoundedFrameQueue) -> None:
        super().__init__()
        self._queue = frame_queue
        self.last_dequeued_meta: QueuedFrame | None = None

    async def recv(self) -> av.VideoFrame:
        from aiortc.mediastreams import MediaStreamError

        item = await self._queue.get_frame()
        if item is None:
            self.stop()
            raise MediaStreamError
        self.last_dequeued_meta = item
        return item.frame


class ObservedBenchEncoder:
    """Wraps consoleagent.video_encoder encoder to measure pure encode latency & real codec."""

    def __init__(
        self,
        inner: Any,
        *,
        counters: SessionCounters,
        hardware_requested: str,
        pts_phase_map: dict[int, str],
    ) -> None:
        self._inner = inner
        self._counters = counters
        self._hardware_requested = hardware_requested
        self._pts_phase_map = pts_phase_map

    def encode(self, frame: Any, force_keyframe: bool = False):
        pts = getattr(frame, "pts", None)
        phase = self._pts_phase_map.get(pts, "warmup")

        t0 = time.perf_counter()
        payloads, timestamp = self._inner.encode(frame, force_keyframe)
        dt_ms = (time.perf_counter() - t0) * 1000.0

        codec_obj = getattr(self._inner, "codec", None)
        codec_name = getattr(codec_obj, "name", "unknown")
        if codec_name and codec_name not in self._counters.codecs_seen:
            self._counters.codecs_seen.append(codec_name)

        if codec_obj is not None:
            fr = getattr(codec_obj, "framerate", None)
            if fr is not None:
                try:
                    self._counters.encoder_framerate_configured = round(float(fr), 2)
                except (TypeError, ValueError):
                    pass
            br = getattr(codec_obj, "bit_rate", None)
            if isinstance(br, (int, float)) and br > 0:
                self._counters.encoder_bitrate_configured_kbps = int(round(br / 1000.0))

        if self._hardware_requested == "nvenc":
            effective_hw = getattr(self._inner, "hardware", None)
            if codec_name != "h264_nvenc" or effective_hw != "nvenc":
                self._counters.nvenc_fallback_to_software = True

        if phase == "measure":
            if payloads:
                self._counters.frames_encoded += 1
                self._counters.bytes_encoded += sum(len(p) for p in payloads)
                self._counters.encode_latencies_ms.append(dt_ms)
            else:
                self._counters.frames_dropped_encoder += 1
        elif phase == "warmup" and payloads:
            self._counters.warmup_frames_encoded += 1

        return payloads, timestamp

    def reset(self) -> None:
        if hasattr(self._inner, "reset"):
            self._inner.reset()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _select_h264_codecs() -> list[Any]:
    from aiortc import RTCRtpSender

    caps = RTCRtpSender.getCapabilities("video")
    if caps is None:
        return []
    return [c for c in caps.codecs if c.mimeType.lower() == "video/h264"]


async def _wait_peer_connected(pc_send: Any, pc_recv: Any, timeout_s: float = 10.0) -> None:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        if pc_send.connectionState == "connected" and pc_recv.connectionState == "connected":
            return
        if pc_send.connectionState in ("failed", "closed") or pc_recv.connectionState in ("failed", "closed"):
            raise RuntimeError(
                f"Falha na conexão WebRTC loopback: send={pc_send.connectionState}, recv={pc_recv.connectionState}"
            )
        await asyncio.sleep(0.01)
    raise TimeoutError(
        f"Timeout ({timeout_s}s) aguardando conexão WebRTC loopback "
        f"(send={pc_send.connectionState}, recv={pc_recv.connectionState})."
    )


async def _run_simulated_session(
    *,
    session_idx: int,
    frame_pool: GameplayFramePool,
    warmup_s: float,
    duration_s: float,
    drain_s: float,
    fps: int,
    bitrate_kbps: int,
    hardware_mode: str,
    preset: str,
    queue_maxsize: int,
    limit_bitrate: bool,
    measure_started_event: asyncio.Event | None = None,
    measure_done_event: asyncio.Event | None = None,
    connected_barrier: dict[str, Any] | None = None,
    measure_barrier: dict[str, Any] | None = None,
    stop_event: asyncio.Event | None = None,
) -> dict[str, Any]:
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.mediastreams import MediaStreamError

    hw_arg = hardware_arg_for_encoder(hardware_mode)
    encoder_for = _load_encoder_for()
    counters = SessionCounters(
        session_idx=session_idx,
        hardware_requested=hardware_mode,
        target_fps=fps,
        bitrate_kbps_requested=bitrate_kbps,
        queue_maxsize=queue_maxsize,
        warmup_s=warmup_s,
        configured_duration_s=duration_s,
    )

    frame_queue = BoundedFrameQueue(maxsize=queue_maxsize)
    track = QueuedGameplayVideoTrack(frame_queue)
    pts_phase_map: dict[int, str] = {}
    measure_pts_produced_at: dict[int, float] = {}
    sent_pts_timeline: deque[tuple[int, float, str]] = deque(maxlen=4096)
    first_sent_pts: int | None = None
    sent_measure_pts: set[int] = set()
    sent_warmup_pts: set[int] = set()
    rx_pts_offset: int | None = None
    rx_seen_measure_pts: set[int] = set()
    measure_window_open = False

    # Strictly local ICE configuration: ZERO external STUN/TURN servers.
    rtc_cfg = RTCConfiguration(iceServers=[])
    pc_send = RTCPeerConnection(configuration=rtc_cfg)
    pc_recv = RTCPeerConnection(configuration=rtc_cfg)

    transceiver = pc_send.addTransceiver(track, direction="sendonly")
    h264_codecs = _select_h264_codecs()
    if h264_codecs:
        transceiver.setCodecPreferences(h264_codecs)
    sender = transceiver.sender

    dc = pc_send.createDataChannel("controls")

    @pc_recv.on("datachannel")
    def on_dc(channel):
        @channel.on("message")
        def on_msg(msg):
            if measure_window_open and isinstance(msg, str) and msg.startswith("m:"):
                try:
                    sent = float(msg[2:])
                    counters.control_latencies_ms.append((time.perf_counter() - sent) * 1000.0)
                except ValueError:
                    pass

    # Instrument RTCRtpSender cleanly (single consumer, real H.264 encoder_for, real RTP bytes/frames)
    encoder_slot = "_RTCRtpSender__encoder"
    orig_next_encoded_frame = sender._next_encoded_frame
    current_send_meta: dict[str, Any] = {"pts": None, "phase": "warmup"}
    transport_hooked = False
    observed_encoder_ref: list[ObservedBenchEncoder] = []

    def _hook_transport_once() -> None:
        nonlocal transport_hooked
        if transport_hooked:
            return
        transport = getattr(sender, "transport", None)
        if transport is None or not hasattr(transport, "_send_rtp"):
            return
        orig_send_rtp = transport._send_rtp
        sender_ssrc = getattr(sender, "_ssrc", None)

        async def wrapped_send_rtp(data: bytes) -> None:
            nonlocal first_sent_pts
            await orig_send_rtp(data)
            if len(data) < 12:
                return
            pkt_ssrc = int.from_bytes(data[8:12], "big")
            if sender_ssrc is not None and pkt_ssrc != sender_ssrc:
                return
            phase = current_send_meta["phase"]
            pts = current_send_meta["pts"]
            if phase == "measure":
                counters.rtp_packets_sent += 1
                counters.bytes_sent += len(data)
            is_marker = bool(data[1] & 0x80)
            if is_marker and pts is not None:
                now_ts = time.perf_counter()
                if first_sent_pts is None:
                    first_sent_pts = pts
                if phase == "measure":
                    if pts not in sent_measure_pts:
                        sent_measure_pts.add(pts)
                        sent_pts_timeline.append((pts, now_ts, phase))
                        counters.frames_sent += 1
                elif phase == "warmup":
                    if pts not in sent_warmup_pts:
                        sent_warmup_pts.add(pts)
                        sent_pts_timeline.append((pts, now_ts, phase))
                        counters.warmup_frames_sent += 1

        transport._send_rtp = wrapped_send_rtp
        transport_hooked = True

    async def observed_next_encoded_frame(codec, trk):
        _hook_transport_once()
        if getattr(sender, encoder_slot) is None:
            enc = encoder_for(
                codec,
                bitrate_kbps,
                preset=preset,
                hardware=hw_arg,
                limit_bitrate=limit_bitrate,
                frame_rate_source=lambda: fps,
            )
            if hasattr(enc, "target_bitrate"):
                enc.target_bitrate = int(bitrate_kbps) * 1000
            obs = ObservedBenchEncoder(
                enc,
                counters=counters,
                hardware_requested=hardware_mode,
                pts_phase_map=pts_phase_map,
            )
            observed_encoder_ref.append(obs)
            setattr(sender, encoder_slot, obs)

        res = await orig_next_encoded_frame(codec, trk)
        meta = track.last_dequeued_meta
        if res is not None and meta is not None:
            current_send_meta["pts"] = meta.pts
            current_send_meta["phase"] = meta.phase
        return res

    sender._next_encoded_frame = observed_next_encoded_frame

    # Active receiver consumer: prevents RemoteStreamTrack._queue unbounded RAM accumulation!
    recv_tasks: list[asyncio.Task[Any]] = []

    @pc_recv.on("track")
    def on_track(rtrack):
        if rtrack.kind != "video":
            return

        async def drain_remote_video() -> None:
            nonlocal rx_pts_offset
            try:
                while True:
                    frame = await rtrack.recv()
                    recv_ts = time.perf_counter()
                    rpts = getattr(frame, "pts", None)

                    if rpts is not None and rx_pts_offset is None and sent_pts_timeline:
                        if first_sent_pts is not None and rpts == 0:
                            rx_pts_offset = first_sent_pts
                        else:
                            # Align with the sent frame closest in time on loopback
                            closest = min(sent_pts_timeline, key=lambda it: abs(recv_ts - it[1]))
                            rx_pts_offset = closest[0] - rpts

                    if rpts is not None and rx_pts_offset is not None:
                        orig_pts = rpts + rx_pts_offset
                        phase = pts_phase_map.get(orig_pts)
                        if phase == "measure":
                            if orig_pts not in rx_seen_measure_pts:
                                rx_seen_measure_pts.add(orig_pts)
                                counters.frames_received += 1
                                prod_ts = measure_pts_produced_at.get(orig_pts)
                                if prod_ts is not None:
                                    counters.e2e_frame_latencies_ms.append(max(0.0, (recv_ts - prod_ts) * 1000.0))
                        elif phase == "warmup":
                            counters.warmup_frames_received += 1
                    elif measure_window_open:
                        counters.rx_match_mode = "window_fallback"
                        counters.frames_received += 1
            except (MediaStreamError, asyncio.CancelledError):
                pass

        recv_tasks.append(asyncio.create_task(drain_remote_video()))

    # Negotiate local loopback SDP
    offer = await pc_send.createOffer()
    await pc_send.setLocalDescription(offer)
    await pc_recv.setRemoteDescription(pc_send.localDescription)
    answer = await pc_recv.createAnswer()
    await pc_recv.setLocalDescription(answer)
    await pc_send.setRemoteDescription(pc_recv.localDescription)
    await _wait_peer_connected(pc_send, pc_recv, timeout_s=10.0)

    async def _arrive_barrier(barrier: dict[str, Any] | None) -> None:
        if barrier is None:
            return
        barrier["arrived"] += 1
        if barrier["arrived"] >= barrier["total"]:
            barrier["event"].set()
        await asyncio.wait_for(barrier["event"].wait(), timeout=15.0)

    await _arrive_barrier(connected_barrier)

    rtp_step = 90000 // fps
    time_base = Fraction(1, 90000)
    session_offset = (session_idx - 1) * 13
    global_seq = 0
    pacer = StrictFramePacer(fps)

    def _emit_frame(phase: str, now_ts: float) -> None:
        nonlocal global_seq
        pts = global_seq * rtp_step
        vf = frame_pool.build_video_frame(
            global_seq,
            pts,
            time_base,
            session_offset=session_offset,
        )
        pts_phase_map[pts] = phase
        if phase == "measure":
            measure_pts_produced_at[pts] = now_ts
            counters.frames_produced += 1
        elif phase == "warmup":
            counters.warmup_frames_produced += 1
        frame_queue.put_frame(QueuedFrame(frame=vf, pts=pts, phase=phase, produced_at=now_ts, seq=global_seq))
        global_seq += 1

    async def control_loop() -> None:
        while stop_event is None or not stop_event.is_set():
            if dc.readyState == "open":
                prefix = "m" if measure_window_open else "w"
                try:
                    dc.send(f"{prefix}:{time.perf_counter()}")
                except Exception:
                    break
            await asyncio.sleep(0.05)

    ctrl_task = asyncio.create_task(control_loop())
    try:
        # 1. Warm-up phase (stabilize encoder context, rate control, and RTP pipeline)
        if warmup_s > 0:
            await pacer.run_window(
                warmup_s,
                lambda _slot, now_ts: _emit_frame("warmup", now_ts),
                stop_event=stop_event,
            )

        # 2. Measurement phase (synchronized across all concurrent sessions)
        await _arrive_barrier(measure_barrier)
        measure_window_open = True
        if measure_started_event is not None:
            measure_started_event.set()
        measure_res = await pacer.run_window(
            duration_s,
            lambda _slot, now_ts: _emit_frame("measure", now_ts),
            stop_event=stop_event,
        )
        measure_window_open = False
        if measure_done_event is not None:
            measure_done_event.set()

        counters.effective_duration_s = measure_res.effective_duration_s
        counters.frames_dropped_pacer = measure_res.frames_dropped_pacer

        # 3. Short drain phase so final in-flight measurement RTP packets arrive cleanly
        if drain_s > 0 and (stop_event is None or not stop_event.is_set()):
            await asyncio.sleep(drain_s)
    finally:
        ctrl_task.cancel()
        try:
            await ctrl_task
        except asyncio.CancelledError:
            pass
        frame_queue.close()
        try:
            await asyncio.wait_for(pc_send.close(), timeout=5.0)
        except Exception:
            pass
        try:
            await asyncio.wait_for(pc_recv.close(), timeout=5.0)
        except Exception:
            pass
        for t in recv_tasks:
            t.cancel()
        if recv_tasks:
            await asyncio.gather(*recv_tasks, return_exceptions=True)
        for obs in observed_encoder_ref:
            try:
                obs.reset()
            except Exception:
                pass
        observed_encoder_ref.clear()

    counters.frames_dropped_queue = frame_queue.drops_measure
    counters.queue_wait_ms = list(frame_queue.wait_ms_measure)
    counters.queue_depth_samples = list(frame_queue.depth_samples_measure)
    counters.queue_depth_max = frame_queue.depth_max_measure

    return summarize_session(counters)


async def benchmark_session_count(
    n_sessions: int,
    duration_s: float,
    fps: int,
    bitrate_kbps: int,
    hardware: str | None,
    *,
    warmup_s: float = 2.0,
    cooldown_s: float = 1.5,
    drain_s: float = 0.25,
    preset: str = "veryfast",
    queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
    limit_bitrate: bool = True,
    frame_pool: GameplayFramePool | None = None,
    seed: int = 264,
    repetition_idx: int = 1,
) -> dict[str, Any]:
    """Run one repetition of `n_sessions` concurrent simulated sessions with warm-up & cleanup."""
    hardware_mode = normalize_hardware(hardware)
    pool = frame_pool or GameplayFramePool(
        width=DEFAULT_WIDTH,
        height=DEFAULT_HEIGHT,
        pool_size=90,
        seed=seed,
    )

    gc.collect()
    proc = psutil.Process(os.getpid())
    ram_before_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)

    measure_started = asyncio.Event()
    measure_done = asyncio.Event()
    stop_event = asyncio.Event()
    connected_barrier = {"arrived": 0, "total": n_sessions, "event": asyncio.Event()}
    measure_barrier = {"arrived": 0, "total": n_sessions, "event": asyncio.Event()}

    loop_lags_ms: list[float] = []
    loop_stalls_gt50ms = 0
    cpu_samples: list[float] = []
    ram_samples_mb: list[float] = []
    gpu_samples: list[dict[str, Any]] = []

    async def monitor_loop_lag() -> None:
        nonlocal loop_stalls_gt50ms
        await measure_started.wait()
        interval = 0.02
        while not measure_done.is_set() and not stop_event.is_set():
            t0 = time.perf_counter()
            await asyncio.sleep(interval)
            if measure_done.is_set():
                break
            lag_ms = max(0.0, (time.perf_counter() - t0 - interval) * 1000.0)
            loop_lags_ms.append(lag_ms)
            if lag_ms > 50.0:
                loop_stalls_gt50ms += 1

    async def monitor_sys() -> None:
        await measure_started.wait()
        proc.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None)
        ram_samples_mb.append(proc.memory_info().rss / (1024.0 * 1024.0))
        tick = 0
        while not measure_done.is_set() and not stop_event.is_set():
            try:
                await asyncio.wait_for(measure_done.wait(), timeout=0.5)
                break
            except asyncio.TimeoutError:
                pass
            cpu_samples.append(psutil.cpu_percent(interval=None))
            ram_samples_mb.append(proc.memory_info().rss / (1024.0 * 1024.0))
            if tick % 2 == 0:
                try:
                    g = await asyncio.wait_for(asyncio.to_thread(sample_nvidia_smi), timeout=2.0)
                    if g:
                        gpu_samples.append(g)
                except Exception:
                    pass
            tick += 1

    session_tasks = [
        _run_simulated_session(
            session_idx=i + 1,
            frame_pool=pool,
            warmup_s=warmup_s,
            duration_s=duration_s,
            drain_s=drain_s,
            fps=fps,
            bitrate_kbps=bitrate_kbps,
            hardware_mode=hardware_mode,
            preset=preset,
            queue_maxsize=queue_maxsize,
            limit_bitrate=limit_bitrate,
            measure_started_event=measure_started if i == 0 else None,
            measure_done_event=measure_done if i == 0 else None,
            connected_barrier=connected_barrier,
            measure_barrier=measure_barrier,
            stop_event=stop_event,
        )
        for i in range(n_sessions)
    ]

    lag_task = asyncio.create_task(monitor_loop_lag())
    sys_task = asyncio.create_task(monitor_sys())
    try:
        sess_results = await asyncio.gather(*session_tasks)
    finally:
        measure_started.set()
        measure_done.set()
        await asyncio.gather(lag_task, sys_task, return_exceptions=True)

    # Post-level cleanup + GC + cooldown before recording retained RAM
    gc.collect()
    gc.collect()
    if cooldown_s > 0:
        await asyncio.sleep(cooldown_s)
        gc.collect()
    ram_after_cleanup_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)
    ram_retained_delta_mb = round(ram_after_cleanup_mb - ram_before_mb, 2)

    lag_sorted = sorted(loop_lags_ms)
    eff_durations = [s["effective_duration_s"] for s in sess_results]
    effective_duration_s = round(statistics.mean(eff_durations), 4) if eff_durations else 0.0

    avg_produced_fps = round(statistics.mean(s["throughput"]["produced_fps"] for s in sess_results), 2)
    avg_encoded_fps = round(statistics.mean(s["throughput"]["encoded_fps"] for s in sess_results), 2)
    avg_sent_fps = round(statistics.mean(s["throughput"]["sent_fps"] for s in sess_results), 2)
    avg_received_fps = round(statistics.mean(s["throughput"]["received_fps"] for s in sess_results), 2)
    total_encoded_mbps = round(sum(s["throughput"]["encoded_bitrate_mbps"] for s in sess_results), 3)
    total_sent_mbps = round(sum(s["throughput"]["sent_bitrate_mbps"] for s in sess_results), 3)

    worst_encode_p95_ms = max(s["encode_latency"]["p95_ms"] for s in sess_results)
    worst_encode_p99_ms = max(s["encode_latency"]["p99_ms"] for s in sess_results)
    total_encoded_frames = sum(s["frames"]["encoded"] for s in sess_results)
    total_over_budget = sum(s["encode_latency"]["over_budget_frames"] for s in sess_results)
    over_budget_pct = round((total_over_budget / total_encoded_frames * 100.0) if total_encoded_frames else 0.0, 2)

    total_drops_pacer = sum(s["drops"]["pacer"] for s in sess_results)
    total_drops_queue = sum(s["drops"]["queue"] for s in sess_results)
    total_drops_encoder = sum(s["drops"]["encoder"] for s in sess_results)
    total_drops_rx = sum(s["drops"]["transport_or_rx"] for s in sess_results)
    total_drops = sum(s["drops"]["total"] for s in sess_results)

    nvenc_active_sessions = sum(1 for s in sess_results if s["nvenc_effective"])
    nvenc_fallback_sessions = sum(1 for s in sess_results if s["nvenc_fallback_to_software"])
    nvenc_effective_all = (
        hardware_mode == "nvenc"
        and nvenc_active_sessions == n_sessions
        and nvenc_fallback_sessions == 0
    )

    return {
        "repetition_idx": repetition_idx,
        "seed": seed,
        "n_sessions": n_sessions,
        "target_fps": fps,
        "frame_budget_ms": frame_budget_ms(fps),
        "hardware_requested": hardware_mode,
        "nvenc_active_sessions": nvenc_active_sessions if hardware_mode == "nvenc" else 0,
        "nvenc_fallback_sessions": nvenc_fallback_sessions,
        "nvenc_effective_all_sessions": nvenc_effective_all if hardware_mode == "nvenc" else None,
        "warmup_s": round(warmup_s, 3),
        "configured_duration_s": round(duration_s, 3),
        "effective_duration_s": effective_duration_s,
        "cooldown_s": round(cooldown_s, 3),
        "avg_produced_fps": avg_produced_fps,
        "avg_encoded_fps": avg_encoded_fps,
        "avg_sent_fps": avg_sent_fps,
        "avg_received_fps": avg_received_fps,
        "worst_encode_p95_ms": worst_encode_p95_ms,
        "worst_encode_p99_ms": worst_encode_p99_ms,
        "total_frames_over_budget": total_over_budget,
        "encode_over_budget_pct": over_budget_pct,
        "drops_summary": {
            "pacer": total_drops_pacer,
            "queue": total_drops_queue,
            "encoder": total_drops_encoder,
            "transport_or_rx": total_drops_rx,
            "total": total_drops,
        },
        "total_drops": total_drops,
        "total_encoded_mbps": total_encoded_mbps,
        "total_sent_mbps": total_sent_mbps,
        "upload_pct_of_600mbps": round(total_sent_mbps / 600.0 * 100.0, 2),
        "cpu_host_avg_pct": round(statistics.mean(cpu_samples), 2) if cpu_samples else 0.0,
        "cpu_host_peak_pct": round(max(cpu_samples), 2) if cpu_samples else 0.0,
        "ram_before_mb": ram_before_mb,
        "proc_ram_peak_mb": round(max(ram_samples_mb), 2) if ram_samples_mb else ram_before_mb,
        "ram_after_cleanup_mb": ram_after_cleanup_mb,
        "ram_retained_delta_mb": ram_retained_delta_mb,
        "loop_lag_p50_ms": percentile(lag_sorted, 50),
        "loop_lag_p95_ms": percentile(lag_sorted, 95),
        "loop_lag_max_ms": round(lag_sorted[-1], 2) if lag_sorted else 0.0,
        "loop_stalls_gt50ms": loop_stalls_gt50ms,
        "gpu_summary": summarize_gpu_samples(gpu_samples),
        "sessions": sess_results,
    }


DEFAULT_PRELOAD_MAX_CPU_PCT = 75.0
DEFAULT_PRELOAD_MAX_RAM_PCT = 85.0
ABSOLUTE_PRELOAD_MAX_CPU_PCT = 85.0
ABSOLUTE_PRELOAD_MAX_RAM_PCT = 90.0
ACTIVE_CONSOLE_PROCESS_NAMES = ("chiaki", "chiaki-ng", "consoleagent", "remoteplay")
ACTIVE_CONSOLE_CMDLINE_MARKERS = (
    "-m consoleagent",
    "consoleagent.server",
    "consoleagent.runtime",
    "consoleagent/__main__.py",
    "consoleagent\\__main__.py",
    "iniciar-agente",
)


def assert_host_ready_for_benchmark(
    *,
    max_cpu_pct: float = DEFAULT_PRELOAD_MAX_CPU_PCT,
    max_ram_pct: float = DEFAULT_PRELOAD_MAX_RAM_PCT,
    cpu_sampler: Callable[[], float] | None = None,
    ram_sampler: Callable[[], float] | None = None,
    gpu_sampler: Callable[[], dict[str, Any] | None] | None = None,
    nvidia_smi_available: Callable[[], bool] | None = None,
    process_iter: Callable[[], Iterable[Any]] | None = None,
    current_pid: int | None = None,
) -> dict[str, Any]:
    """Fail-closed pre-load guard: block if host CPU/RAM is pressured or NVENC/console is active."""
    if (
        isinstance(max_cpu_pct, bool)
        or not isinstance(max_cpu_pct, (int, float))
        or not math.isfinite(float(max_cpu_pct))
        or max_cpu_pct <= 0
        or max_cpu_pct > ABSOLUTE_PRELOAD_MAX_CPU_PCT
    ):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Limite pré-carga max_cpu_pct inválido: {max_cpu_pct!r} "
            f"(permitido: >0..{ABSOLUTE_PRELOAD_MAX_CPU_PCT}%)."
        )
    if (
        isinstance(max_ram_pct, bool)
        or not isinstance(max_ram_pct, (int, float))
        or not math.isfinite(float(max_ram_pct))
        or max_ram_pct <= 0
        or max_ram_pct > ABSOLUTE_PRELOAD_MAX_RAM_PCT
    ):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Limite pré-carga max_ram_pct inválido: {max_ram_pct!r} "
            f"(permitido: >0..{ABSOLUTE_PRELOAD_MAX_RAM_PCT}%)."
        )

    try:
        raw_cpu = cpu_sampler() if cpu_sampler is not None else psutil.cpu_percent(interval=0.25)
        cpu_pct = float(raw_cpu)
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao medir CPU do host antes da carga (fail-closed): "
            f"{type(exc).__name__}."
        ) from exc
    if not math.isfinite(cpu_pct) or cpu_pct < 0.0:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Leitura inválida de CPU do host antes da carga: {cpu_pct!r}."
        )
    if cpu_pct >= float(max_cpu_pct):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Pressão de CPU do host alta antes da carga "
            f"({cpu_pct:.1f}% >= {float(max_cpu_pct):.1f}%). Aborte para proteger o host."
        )

    try:
        raw_ram = ram_sampler() if ram_sampler is not None else float(psutil.virtual_memory().percent)
        ram_pct = float(raw_ram)
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao medir RAM do host antes da carga (fail-closed): "
            f"{type(exc).__name__}."
        ) from exc
    if not math.isfinite(ram_pct) or ram_pct < 0.0:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Leitura inválida de RAM do host antes da carga: {ram_pct!r}."
        )
    if ram_pct >= float(max_ram_pct):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Pressão de RAM do host alta antes da carga "
            f"({ram_pct:.1f}% >= {float(max_ram_pct):.1f}%). Aborte para proteger o host."
        )

    try:
        has_nvidia_smi = (
            bool(nvidia_smi_available())
            if nvidia_smi_available is not None
            else (shutil.which("nvidia-smi") is not None)
        )
        gpu_snapshot = gpu_sampler() if gpu_sampler is not None else sample_nvidia_smi()
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao verificar sessões NVENC ativas (fail-closed): "
            f"{type(exc).__name__}."
        ) from exc

    nvenc_sessions_val = 0
    if gpu_snapshot is None:
        if has_nvidia_smi:
            raise SafetyError(
                "[BLOQUEADO POR SEGURANÇA] nvidia-smi detectado mas indisponível/falhou ao verificar "
                "sessões NVENC ativas antes da carga (fail-closed)."
            )
    elif isinstance(gpu_snapshot, dict):
        raw_nv = gpu_snapshot.get("nvenc_sessions")
        if raw_nv is None or isinstance(raw_nv, bool):
            raise SafetyError(
                "[BLOQUEADO POR SEGURANÇA] Telemetria nvidia-smi não informou 'nvenc_sessions' "
                "antes da carga (fail-closed)."
            )
        try:
            nvenc_sessions_val = int(raw_nv)
        except (TypeError, ValueError) as exc:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Valor inválido de nvenc_sessions: {raw_nv!r}."
            ) from exc
        if nvenc_sessions_val < 0:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Valor negativo de nvenc_sessions: {nvenc_sessions_val}."
            )
        if nvenc_sessions_val > 0:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Sessão NVENC ativa detectada no host "
                f"(nvenc_sessions={nvenc_sessions_val}). Aborte para proteger sessões em andamento."
            )
    else:
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Resposta inválida de telemetria GPU antes da carga (fail-closed)."
        )

    self_pid = os.getpid() if current_pid is None else current_pid
    try:
        procs = (
            process_iter()
            if process_iter is not None
            else psutil.process_iter(["pid", "name", "cmdline"])
        )
        for proc in procs:
            try:
                info = proc if isinstance(proc, dict) else proc.info
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
            pid = info.get("pid")
            if pid == self_pid:
                continue
            raw_name = str(info.get("name") or "").strip()
            stem = raw_name.lower()
            if stem.endswith(".exe"):
                stem = stem[:-4]
            raw_cmd = info.get("cmdline")
            if isinstance(raw_cmd, (list, tuple)):
                cmdline_str = " ".join(str(part) for part in raw_cmd).lower()
            elif isinstance(raw_cmd, str):
                cmdline_str = raw_cmd.lower()
            else:
                cmdline_str = ""
            if "test_agent_capacity_sim" in cmdline_str or "pytest" in cmdline_str:
                continue
            if stem in ACTIVE_CONSOLE_PROCESS_NAMES or any(
                marker in cmdline_str for marker in ACTIVE_CONSOLE_CMDLINE_MARKERS
            ):
                raise SafetyError(
                    f"[BLOQUEADO POR SEGURANÇA] Processo ativo de console/ConsoleAgent detectado no host "
                    f"(pid={pid}, name={raw_name!r}). Aborte para proteger jogadores."
                )
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao inspecionar processos de console ativos (fail-closed): "
            f"{type(exc).__name__}."
        ) from exc

    return {
        "cpu_pct": round(cpu_pct, 2),
        "ram_pct": round(ram_pct, 2),
        "max_cpu_pct": float(max_cpu_pct),
        "max_ram_pct": float(max_ram_pct),
        "nvenc_sessions": nvenc_sessions_val,
        "nvidia_smi_checked": bool(gpu_snapshot is not None),
        "active_console_processes": [],
    }


def _collect_host_metadata() -> dict[str, Any]:
    import av
    import aiortc

    vm = psutil.virtual_memory()
    gpu = sample_nvidia_smi()
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "aiortc": getattr(aiortc, "__version__", "unknown"),
        "av": getattr(av, "__version__", "unknown"),
        "cpu_logical_cores": os.cpu_count(),
        "ram_total_mib": round(vm.total / (1024.0 * 1024.0), 1),
        "nvidia_smi_snapshot": gpu,
    }


def run_profile_benchmark(
    *,
    hardware_mode: str,
    fps: int,
    max_sessions: int,
    duration_s: float,
    warmup_s: float,
    cooldown_s: float,
    repeats: int,
    bitrate_kbps: int,
    preset: str,
    queue_maxsize: int,
    seed: int,
    frame_pool: GameplayFramePool,
    report_dir: Path,
    write_charts: bool = True,
    check_host_pressure: bool = True,
) -> dict[str, Any]:
    """Execute full 1..max_sessions benchmark for a single (encoder, fps) profile and persist reports."""
    mode = normalize_hardware(hardware_mode)
    host_guard = assert_host_ready_for_benchmark() if check_host_pressure else None
    budget_ms = frame_budget_ms(fps)
    profile_id = f"{mode}_{fps}fps"
    host_meta = _collect_host_metadata()
    stat_meta = statistical_confidence_summary(repeats)

    nvenc_probe: dict[str, Any] | None = None
    if mode == "nvenc":
        nvenc_probe = probe_nvenc_availability(
            encoder_for_fn=_load_encoder_for(),
            width=frame_pool.width,
            height=frame_pool.height,
            fps=fps,
            bitrate_kbps=bitrate_kbps,
        )
        if not nvenc_probe.get("available"):
            blocked_report = {
                "schema_version": 2,
                "profile_id": profile_id,
                "simulated": True,
                "status": "BLOCKED",
                "blocked_reason": nvenc_probe.get("reason") or "NVENC indisponível no ambiente.",
                "disclaimer": PHYSICAL_PS5_DISCLAIMER,
                "hardware_requested": mode,
                "hardware_effective": None,
                "nvenc_probe": nvenc_probe,
                "target_fps": fps,
                "frame_budget_ms": budget_ms,
                "bitrate_kbps_requested": bitrate_kbps,
                "preset": preset,
                "queue_maxsize": queue_maxsize,
                "warmup_s": warmup_s,
                "configured_duration_s": duration_s,
                "cooldown_s": cooldown_s,
                "repeats": repeats,
                **stat_meta,
                "content_profile": frame_pool.profile.to_dict(),
                "host": host_meta,
                "preload_host_guard": host_guard,
                "levels": [],
            }
            blocked_report["methodology_violations"] = validate_benchmark_report(blocked_report)
            report_dir.mkdir(parents=True, exist_ok=True)
            out_json = report_dir / f"agent_capacity_{profile_id}.json"
            out_json.write_text(json.dumps(blocked_report, indent=2), encoding="utf-8")
            print(
                f"[AGENT-SIM][{profile_id}] STATUS=BLOCKED motivo={blocked_report['blocked_reason']}",
                file=sys.stderr,
            )
            return blocked_report

    levels: list[dict[str, Any]] = []
    with _high_resolution_timer():
        for n in range(1, max_sessions + 1):
            rep_results: list[dict[str, Any]] = []
            for rep_idx in range(1, repeats + 1):
                res = asyncio.run(
                    benchmark_session_count(
                        n_sessions=n,
                        duration_s=duration_s,
                        fps=fps,
                        bitrate_kbps=bitrate_kbps,
                        hardware=mode,
                        warmup_s=warmup_s,
                        cooldown_s=cooldown_s,
                        preset=preset,
                        queue_maxsize=queue_maxsize,
                        frame_pool=frame_pool,
                        seed=seed + rep_idx - 1,
                        repetition_idx=rep_idx,
                    )
                )
                rep_results.append(res)
                print(
                    f"[AGENT-SIM][{profile_id}] sessions={n} rep={rep_idx}/{repeats} "
                    f"fps(prod/enc/sent/rx)={res['avg_produced_fps']}/{res['avg_encoded_fps']}/"
                    f"{res['avg_sent_fps']}/{res['avg_received_fps']} (meta={fps}) "
                    f"enc_p95={res['worst_encode_p95_ms']}ms enc_p99={res['worst_encode_p99_ms']}ms "
                    f"(budget={budget_ms}ms) over={res['encode_over_budget_pct']}% "
                    f"drops={res['total_drops']} (p={res['drops_summary']['pacer']}/"
                    f"q={res['drops_summary']['queue']}/e={res['drops_summary']['encoder']}/"
                    f"rx={res['drops_summary']['transport_or_rx']}) "
                    f"ul={res['total_sent_mbps']}Mbps cpu={res['cpu_host_avg_pct']}% "
                    f"ram_pk={res['proc_ram_peak_mb']}MB ram_delta={res['ram_retained_delta_mb']}MB "
                    f"eff={res['effective_duration_s']}s",
                    flush=True,
                )
            levels.append(aggregate_level_repetitions(n, fps, mode, rep_results))

    any_fallback = any(lvl.get("encoder_status") == "FALLBACK_TO_SOFTWARE" for lvl in levels)
    overall_status = "DEGRADED_FALLBACK" if any_fallback else "COMPLETED"
    hw_effective = "h264_nvenc" if (mode == "nvenc" and not any_fallback) else ("mixed_fallback" if any_fallback else "libx264")

    report = {
        "schema_version": 2,
        "profile_id": profile_id,
        "simulated": True,
        "status": overall_status,
        "disclaimer": PHYSICAL_PS5_DISCLAIMER,
        "hardware_requested": mode,
        "hardware_effective": hw_effective,
        "nvenc_probe": nvenc_probe,
        "target_fps": fps,
        "frame_budget_ms": budget_ms,
        "bitrate_kbps_requested": bitrate_kbps,
        "preset": preset,
        "queue_maxsize": queue_maxsize,
        "warmup_s": warmup_s,
        "configured_duration_s": duration_s,
        "cooldown_s": cooldown_s,
        "repeats": repeats,
        **stat_meta,
        "content_profile": frame_pool.profile.to_dict(),
        "host": host_meta,
        "preload_host_guard": host_guard,
        "levels": levels,
    }
    report["methodology_violations"] = validate_benchmark_report(report)

    report_dir.mkdir(parents=True, exist_ok=True)
    out_json = report_dir / f"agent_capacity_{profile_id}.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if write_charts and levels:
        labels = [f"{lvl['n_sessions']}s" for lvl in levels]
        write_bar_line_svg(
            report_dir / f"agent_fps_{profile_id}.svg",
            f"Agente Simulado ({profile_id}) - Cadência por Estágio vs Meta ({fps} FPS)",
            labels,
            {
                "Produzido FPS": [lvl["median_produced_fps"] for lvl in levels],
                "Codificado FPS": [lvl["median_encoded_fps"] for lvl in levels],
                "Recebido FPS": [lvl["median_received_fps"] for lvl in levels],
                f"Meta ({fps} FPS)": [float(fps) for _ in levels],
            },
            y_label="FPS",
        )
        write_bar_line_svg(
            report_dir / f"agent_encode_latency_{profile_id}.svg",
            f"Agente Simulado ({profile_id}) - Latência Encode P95/P99 vs Orçamento ({budget_ms} ms)",
            labels,
            {
                "Encode P95 (ms)": [lvl["median_worst_encode_p95_ms"] for lvl in levels],
                "Encode P99 (ms)": [lvl["median_worst_encode_p99_ms"] for lvl in levels],
                f"Orçamento ({budget_ms}ms)": [budget_ms for _ in levels],
            },
            y_label="ms",
        )

    return report


def _validate_cli_safety(args: argparse.Namespace, cfg: PerfConfig) -> list[int]:
    """Fail-closed validation of environment and CLI parameters before running any media load."""
    assert_perf_opt_in()

    cwd = str(Path.cwd().resolve())
    if _is_production_directory(cwd) or _is_production_directory(str(Path(__file__).resolve())):
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Benchmark do agente não pode executar no diretório de produção."
        )

    if isinstance(args.max_sessions, bool) or args.max_sessions <= 0:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] max-sessions inválido: {args.max_sessions!r}.")
    effective_session_cap = min(int(cfg.max_agent_sessions_limit), ABSOLUTE_MAX_AGENT_SESSIONS)
    if args.max_sessions > effective_session_cap:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] max-sessions={args.max_sessions} excede o teto "
            f"({effective_session_cap})."
        )

    if not math.isfinite(args.duration) or args.duration <= 0 or args.duration > cfg.max_duration_s_limit:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] duration={args.duration}s inválido ou excede o teto "
            f"({cfg.max_duration_s_limit}s)."
        )
    if not math.isfinite(args.warmup) or args.warmup < 0 or args.warmup > 30.0:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] warmup={args.warmup}s inválido (permitido: 0..30s).")
    if not math.isfinite(args.cooldown) or args.cooldown < 0 or args.cooldown > 30.0:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] cooldown={args.cooldown}s inválido (permitido: 0..30s).")
    if args.repeats <= 0 or args.repeats > ABSOLUTE_MAX_REPEATS:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] repeats={args.repeats} inválido (permitido: 1..{ABSOLUTE_MAX_REPEATS})."
        )
    if args.bitrate_kbps < ABSOLUTE_MIN_BITRATE_KBPS or args.bitrate_kbps > ABSOLUTE_MAX_BITRATE_KBPS:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] bitrate-kbps={args.bitrate_kbps} fora da faixa segura "
            f"({ABSOLUTE_MIN_BITRATE_KBPS}..{ABSOLUTE_MAX_BITRATE_KBPS})."
        )
    if args.queue_size < 1 or args.queue_size > 30:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] queue-size={args.queue_size} inválido (permitido: 1..30).")

    if args.fps_list:
        fps_values: list[int] = []
        for raw in args.fps_list.split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                val = int(raw)
            except ValueError as exc:
                raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Valor inválido em --fps-list: {raw!r}.") from exc
            if val <= 0 or val > ABSOLUTE_MAX_FPS:
                raise SafetyError(
                    f"[BLOQUEADO POR SEGURANÇA] FPS inválido ({val}); permitido: 1..{ABSOLUTE_MAX_FPS}."
                )
            if val not in fps_values:
                fps_values.append(val)
        if not fps_values:
            raise SafetyError("[BLOQUEADO POR SEGURANÇA] --fps-list vazio.")
    else:
        if args.fps <= 0 or args.fps > ABSOLUTE_MAX_FPS:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] fps={args.fps} inválido (permitido: 1..{ABSOLUTE_MAX_FPS})."
            )
        fps_values = [args.fps]

    if not args.compare:
        normalize_hardware(args.hardware)

    return fps_values


def _build_level_comparison_entry(lvl: dict[str, Any]) -> dict[str, Any]:
    """Build comparison summary row exposing both median and min/max bounds for key metrics."""
    summary = lvl.get("summary") if isinstance(lvl.get("summary"), dict) else {}

    def _bound(metric: str, key: str, digits: int = 2) -> float | None:
        bucket = summary.get(metric)
        if isinstance(bucket, dict) and bucket.get(key) is not None:
            return round(float(bucket[key]), digits)
        top_key = f"{key}_{metric}"
        if lvl.get(top_key) is not None:
            return round(float(lvl[top_key]), digits)
        return None

    return {
        "n_sessions": lvl["n_sessions"],
        "repeats_count": lvl.get("repeats_count"),
        "encoder_status": lvl["encoder_status"],
        "within_budget_p95": lvl["within_budget_p95"],
        "within_budget_p99": lvl["within_budget_p99"],
        "median_produced_fps": lvl["median_produced_fps"],
        "min_produced_fps": _bound("produced_fps", "min"),
        "max_produced_fps": _bound("produced_fps", "max"),
        "median_encoded_fps": lvl["median_encoded_fps"],
        "min_encoded_fps": _bound("encoded_fps", "min"),
        "max_encoded_fps": _bound("encoded_fps", "max"),
        "median_sent_fps": lvl["median_sent_fps"],
        "min_sent_fps": _bound("sent_fps", "min"),
        "max_sent_fps": _bound("sent_fps", "max"),
        "median_received_fps": lvl["median_received_fps"],
        "min_received_fps": _bound("received_fps", "min"),
        "max_received_fps": _bound("received_fps", "max"),
        "median_worst_encode_p95_ms": lvl["median_worst_encode_p95_ms"],
        "min_worst_encode_p95_ms": _bound("worst_encode_p95_ms", "min"),
        "max_worst_encode_p95_ms": _bound("worst_encode_p95_ms", "max"),
        "median_worst_encode_p99_ms": lvl["median_worst_encode_p99_ms"],
        "min_worst_encode_p99_ms": _bound("worst_encode_p99_ms", "min"),
        "max_worst_encode_p99_ms": _bound("worst_encode_p99_ms", "max"),
        "median_encode_over_budget_pct": lvl["median_encode_over_budget_pct"],
        "median_total_drops": lvl["median_total_drops"],
        "min_total_drops": _bound("total_drops", "min", 1),
        "max_total_drops": _bound("total_drops", "max", 1),
        "median_total_sent_mbps": lvl["median_total_sent_mbps"],
        "median_cpu_host_avg_pct": lvl["median_cpu_host_avg_pct"],
        "min_cpu_host_avg_pct": _bound("cpu_host_avg_pct", "min"),
        "max_cpu_host_avg_pct": _bound("cpu_host_avg_pct", "max"),
        "median_proc_ram_peak_mb": lvl["median_proc_ram_peak_mb"],
        "min_proc_ram_peak_mb": _bound("proc_ram_peak_mb", "min"),
        "max_proc_ram_peak_mb": _bound("proc_ram_peak_mb", "max"),
        "median_ram_retained_delta_mb": lvl["median_ram_retained_delta_mb"],
        "median_loop_lag_p95_ms": lvl.get("median_loop_lag_p95_ms"),
        "min_loop_lag_p95_ms": _bound("loop_lag_p95_ms", "min"),
        "max_loop_lag_p95_ms": _bound("loop_lag_p95_ms", "max"),
    }


def _determine_exit_code(profile_reports: dict[str, dict[str, Any]]) -> tuple[int, list[str]]:
    """Fail-closed exit code evaluation: never return 0 on BLOCKED, DEGRADED_FALLBACK, FAIL or violations.

    Exit codes follow tests/performance conventions:
    - 0: all executed profiles COMPLETED with zero methodology_violations.
    - 1: methodology_violations non-empty, FAIL/FAILED, DEGRADED_FALLBACK, or unexpected status.
    - 2: at least one profile BLOCKED (and no higher-severity failure).
    """
    if not profile_reports:
        return 1, ["Nenhum perfil de benchmark foi executado."]

    has_failure = False
    has_blocked = False
    reasons: list[str] = []

    for pid, rep in profile_reports.items():
        if not isinstance(rep, dict):
            has_failure = True
            reasons.append(f"{pid}: relatório inválido.")
            continue
        status = str(rep.get("status") or "").strip().upper()
        violations = rep.get("methodology_violations") or []
        if violations:
            has_failure = True
            reasons.append(f"{pid}: {len(violations)} violação(ões) metodológica(s)")
        if status in ("FAIL", "FAILED", "DEGRADED_FALLBACK", "ERROR"):
            has_failure = True
            reasons.append(f"{pid}: status={status}")
        elif status == "BLOCKED":
            has_blocked = True
            reasons.append(f"{pid}: status=BLOCKED ({rep.get('blocked_reason') or 'indisponível'})")
        elif status != "COMPLETED":
            has_failure = True
            reasons.append(f"{pid}: status inesperado={status!r}")

        for lvl in rep.get("levels") or []:
            enc_st = str(lvl.get("encoder_status") or "").strip().upper()
            if enc_st in ("FALLBACK_TO_SOFTWARE", "BLOCKED_UNAVAILABLE", "FAIL", "FAILED"):
                has_failure = True
                reasons.append(f"{pid}: patamar {lvl.get('n_sessions')}s encoder_status={enc_st}")
                break

    if has_failure:
        return 1, reasons
    if has_blocked:
        return 2, reasons
    return 0, []


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Simulated PS5 ConsoleAgent Capacity Benchmark (Card #264 corrected methodology)"
    )
    ap.add_argument("--max-sessions", type=int, default=2)
    ap.add_argument("--duration", type=float, default=10.0, help="Measured window duration per level (s)")
    ap.add_argument("--warmup", type=float, default=2.0, help="Warm-up window excluded from metrics (s)")
    ap.add_argument("--cooldown", type=float, default=1.5, help="Cleanup/GC cooldown between runs (s)")
    ap.add_argument("--repeats", type=int, default=2, help="Repetitions per session-count level")
    ap.add_argument("--fps", type=int, default=30, help="Target FPS (30 or 60)")
    ap.add_argument("--fps-list", default=None, help="Comma-separated FPS targets, e.g. 30,60")
    ap.add_argument("--bitrate-kbps", type=int, default=4000)
    ap.add_argument("--preset", default="veryfast", help="libx264 preset (default: veryfast)")
    ap.add_argument("--queue-size", type=int, default=DEFAULT_QUEUE_MAXSIZE, help="Bounded frame queue size")
    ap.add_argument("--hardware", default="libx264", help="'libx264' (CPU) or 'nvenc' (GPU)")
    ap.add_argument(
        "--compare",
        action="store_true",
        help="Run comparative benchmark for both libx264 and nvenc (records BLOCKED if NVENC unavailable)",
    )
    ap.add_argument("--seed", type=int, default=264, help="Deterministic seed for gameplay frame pool")
    ap.add_argument("--pool-size", type=int, default=90, help="Number of pre-rendered 720p gameplay frames")
    ap.add_argument("--report-dir", default=str(PERF_DIR / "reports"), help="Output directory for reports")
    args = ap.parse_args()

    try:
        cfg = PerfConfig()
        fps_values = _validate_cli_safety(args, cfg)
        assert_host_ready_for_benchmark()
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return 3

    report_dir = Path(args.report_dir)
    hardware_modes = ["libx264", "nvenc"] if args.compare else [normalize_hardware(args.hardware)]

    try:
        frame_pool = GameplayFramePool(
            width=DEFAULT_WIDTH,
            height=DEFAULT_HEIGHT,
            pool_size=args.pool_size,
            seed=args.seed,
        )
        print(
            f"[AGENT-SIM] GameplayFramePool pronto: {frame_pool.profile.width}x{frame_pool.profile.height} "
            f"pool={frame_pool.profile.pool_size} luma_std={frame_pool.profile.luma_std} "
            f"motion_mad={frame_pool.profile.temporal_mad_mean} ram={frame_pool.profile.pool_ram_mb}MB "
            f"({frame_pool.profile.generation_time_s}s)"
        )

        profile_reports: dict[str, dict[str, Any]] = {}
        for mode in hardware_modes:
            for fps in fps_values:
                rep = run_profile_benchmark(
                    hardware_mode=mode,
                    fps=fps,
                    max_sessions=args.max_sessions,
                    duration_s=args.duration,
                    warmup_s=args.warmup,
                    cooldown_s=args.cooldown,
                    repeats=args.repeats,
                    bitrate_kbps=args.bitrate_kbps,
                    preset=args.preset,
                    queue_maxsize=args.queue_size,
                    seed=args.seed,
                    frame_pool=frame_pool,
                    report_dir=report_dir,
                    write_charts=True,
                )
                profile_reports[rep["profile_id"]] = rep
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("[INTERROMPIDO] Benchmark do agente encerrado com segurança.", file=sys.stderr)
        return 130

    if args.compare or len(profile_reports) > 1:
        comparison = {
            "schema_version": 2,
            "simulated": True,
            "disclaimer": PHYSICAL_PS5_DISCLAIMER,
            "profiles_executed": list(profile_reports.keys()),
            "profiles": {
                pid: {
                    "status": rep["status"],
                    "hardware_requested": rep["hardware_requested"],
                    "hardware_effective": rep.get("hardware_effective"),
                    "blocked_reason": rep.get("blocked_reason"),
                    "target_fps": rep["target_fps"],
                    "frame_budget_ms": rep["frame_budget_ms"],
                    "repeats": rep.get("repeats"),
                    **statistical_confidence_summary(int(rep.get("repeats") or 1)),
                    "methodology_violations": rep.get("methodology_violations", []),
                    "levels_summary": [
                        _build_level_comparison_entry(lvl)
                        for lvl in rep.get("levels", [])
                    ],
                }
                for pid, rep in profile_reports.items()
            },
        }
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "agent_capacity_comparison.json").write_text(
            json.dumps(comparison, indent=2), encoding="utf-8"
        )

    exit_code, reasons = _determine_exit_code(profile_reports)
    if exit_code != 0:
        print(
            f"[AGENT-SIM] Encerrando com exit={exit_code} (fail-closed): {'; '.join(reasons)}",
            file=sys.stderr,
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
