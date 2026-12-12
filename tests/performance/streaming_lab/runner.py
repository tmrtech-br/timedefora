"""Isolated aiortc H.264 loopback Streaming Lab runner, telemetry collector, and report generator (Card #273)."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import gc
import json
import logging
import math
import os
import platform
import statistics
import struct
import sys
import time
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Sequence

import av
import numpy as np
import psutil
from aiortc import (
    MediaStreamTrack,
    RTCConfiguration,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError
from aiortc.rtcrtpsender import RTCRtpSender

# Ensure tests/performance and agent/ are importable without altering product code
_THIS_DIR = Path(__file__).resolve().parent
_PERF_DIR = _THIS_DIR.parent
_REPO_ROOT = _PERF_DIR.parent.parent
_AGENT_DIR = _REPO_ROOT / "agent"

for _p in (str(_PERF_DIR), str(_AGENT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from consoleagent.media_telemetry import VideoDiagnostics, VideoTelemetry, observe_sender  # noqa: E402
from consoleagent.video_encoder import encoder_for  # noqa: E402
from helpers.charts import write_bar_line_svg  # noqa: E402
from helpers.metrics import EXIT_PASSED, EXIT_SAFETY_BLOCKED, EXIT_THRESHOLD_FAILED, percentile  # noqa: E402
from helpers.safety import SafetyError, assert_perf_opt_in  # noqa: E402
from helpers.sys_monitor import SysMonitor, sample_nvidia_smi  # noqa: E402
from streaming_lab import PHYSICAL_HARDWARE_BLOCKED_LABEL  # noqa: E402
from streaming_lab.metrics_eval import (  # noqa: E402
    FREEZE_THRESHOLD_MS,
    LOOPBACK_DISCLAIMER,
    RegressionThresholds,
    compute_pacing_stats,
    detect_freezes,
    evaluate_scenario_regression,
    physical_hardware_blocked_scenarios,
    summarize_distribution,
)
from streaming_lab.network_sim import (  # noqa: E402
    BandwidthStage,
    NetworkImpairmentPipe,
    NetworkProfile,
    attach_impairment_to_dtls_transport,
    builtin_network_profiles,
)
from streaming_lab.quality import (  # noqa: E402
    compute_psnr,
    compute_quality_attribution,
    compute_ssim,
    compute_vmaf_pairs,
    is_libvmaf_available,
)
from streaming_lab.safety_guards import (  # noqa: E402
    DEFAULT_RAM_ABORT_PCT,
    SUPPORTED_PROFILES,
    assert_host_ready_for_streaming_lab,
    assert_streaming_lab_safe,
    normalize_encoder_mode,
)
from streaming_lab.scene import (  # noqa: E402
    TAG_BAND_HEIGHT,
    StreamingSceneGenerator,
    decode_visual_tag,
    extract_tag_band_y,
    extract_y_plane,
    extract_yuv420p_planes,
)

DEFAULT_REPORT_DIR = _PERF_DIR / "reports"
_CONTROL_STRUCT = struct.Struct("!IQ")  # seq (uint32), tx_mono_ns (uint64)


@contextlib.contextmanager
def windows_high_res_timer(period_ms: int = 1):
    """Request 1 ms multimedia timer resolution on Windows for accurate frame pacing."""
    if sys.platform != "win32":
        yield
        return
    winmm = None
    try:
        winmm = ctypes.WinDLL("winmm")
        winmm.timeBeginPeriod(int(period_ms))
    except Exception:
        winmm = None
    try:
        yield
    finally:
        if winmm is not None:
            try:
                winmm.timeEndPeriod(int(period_ms))
            except Exception:
                pass


def probe_gpu_name() -> str:
    """Return real GPU model name via nvidia-smi when available."""
    import shutil
    import subprocess

    if not shutil.which("nvidia-smi"):
        return "N/A"
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
            text=True,
            timeout=3,
        ).strip()
        return out.splitlines()[0].strip() if out else "N/A"
    except Exception:
        return "N/A"


def probe_nvenc_support() -> dict[str, Any]:
    """Probe real h264_nvenc availability on this host without faking support."""
    gpu_info = sample_nvidia_smi()
    result: dict[str, Any] = {
        "available": False,
        "gpu": gpu_info,
        "codec": "h264_nvenc",
        "supports_720p60": False,
        "supports_1080p60_level42": False,
        "error": None,
    }
    try:
        av.Codec("h264_nvenc", "w")
    except Exception as exc:
        result["error"] = f"codec_unavailable: {exc}"
        return result

    for label, (w, h, lvl) in (
        ("supports_720p60", (1280, 720, "3.2")),
        ("supports_1080p60_level42", (1920, 1080, "4.2")),
    ):
        try:
            ctx = av.CodecContext.create("h264_nvenc", "w")
            ctx.width, ctx.height = w, h
            ctx.bit_rate = 4_000_000 if w == 1280 else 6_000_000
            ctx.pix_fmt = "nv12"
            ctx.framerate = Fraction(60)
            ctx.time_base = Fraction(1, 60)
            ctx.gop_size = 60
            ctx.max_b_frames = 0
            ctx.options = {
                "profile": "baseline",
                "level": lvl,
                "preset": "p4",
                "tune": "ull",
                "rc": "cbr",
                "forced-idr": "1",
                "zerolatency": "1",
                "rc-lookahead": "0",
                "delay": "0",
                "maxrate": str(ctx.bit_rate),
                "bufsize": str(ctx.bit_rate),
            }
            ctx.open()
            frame = av.VideoFrame(w, h, "nv12")
            ctx.encode(frame)
            del ctx
            result[label] = True
            if label == "supports_720p60":
                result["available"] = True
        except Exception as exc:
            result[label] = False
            if result["error"] is None:
                result["error"] = f"{label}: {type(exc).__name__}: {exc}"
    return result


class StrictFramePacer:
    """Monotonic slot-based frame pacer with zero catch-up bursts (aligned with Card #264)."""

    def __init__(self, fps: int) -> None:
        self.fps = int(fps)
        self.interval_s = 1.0 / float(self.fps)
        self._start_s: float | None = None
        self._next_slot = 0
        self.dropped_slots = 0

    def reset_counters(self) -> None:
        self.dropped_slots = 0

    async def next_slot(self) -> tuple[int, float]:
        now = time.monotonic()
        if self._start_s is None:
            self._start_s = now
            self._next_slot = 1
            return 0, now

        target_s = self._start_s + self._next_slot * self.interval_s
        wait_s = target_s - now
        if wait_s > 0.0:
            await asyncio.sleep(wait_s)
            now = time.monotonic()
            slot = self._next_slot
            self._next_slot += 1
            return slot, now

        # Fell behind: advance directly to current slot without burst catch-up
        current_slot = int((now - self._start_s) / self.interval_s)
        skipped = max(0, current_slot - self._next_slot)
        self.dropped_slots += skipped
        self._next_slot = current_slot + 1
        return current_slot, now


@dataclass
class SessionRecorder:
    """Per-session live telemetry and bounded post-run quality sample buffer."""

    session_idx: int
    requested_encoder: str
    target_fps: int
    bitrate_kbps: int
    max_quality_samples: int = 36
    max_vmaf_samples: int = 12

    measuring: bool = False
    measure_start_s: float = 0.0
    measure_end_s: float = 0.0

    frames_produced: int = 0
    frames_encoded: int = 0
    frames_sent: int = 0
    frames_received: int = 0
    frames_aligned: int = 0
    frames_tag_failed: int = 0
    frames_duplicate_id: int = 0
    frames_out_of_order: int = 0
    drops_pacer: int = 0
    drops_queue: int = 0
    drops_encoder_empty: int = 0
    bytes_sent: int = 0

    effective_encoder: str | None = None
    nvenc_fallback_detected: bool = False
    nvenc_fallback_error: dict[str, Any] | None = None
    encoder_errors: list[dict[str, Any]] = field(default_factory=list)

    encode_ms: list[float] = field(default_factory=list)
    pipeline_e2e_ms: list[float] = field(default_factory=list)
    rx_arrival_times_s: list[float] = field(default_factory=list)
    queue_depths: list[int] = field(default_factory=list)
    queue_ages_ms: list[float] = field(default_factory=list)
    control_rtt_ms: list[float] = field(default_factory=list)
    control_oneway_ms: list[float] = field(default_factory=list)
    control_sent: int = 0
    control_received: int = 0

    # frame_id -> (produced_mono_s, encoded_mono_s)
    produced_timestamps: dict[int, float] = field(default_factory=dict)
    _seen_rx_ids: set[int] = field(default_factory=set)
    _last_rx_id: int = -1
    _rx_sample_stride: int = 1

    # Stored decoded frames for post-run PSNR / SSIM / VMAF (bounded memory)
    quality_y_samples: list[tuple[int, np.ndarray]] = field(default_factory=list)
    vmaf_yuv_samples: list[tuple[int, tuple[np.ndarray, np.ndarray, np.ndarray]]] = field(default_factory=list)

    def start_measurement(self, duration_s: float) -> None:
        self.measuring = True
        self.measure_start_s = time.monotonic()
        self.measure_end_s = self.measure_start_s
        self.frames_produced = 0
        self.frames_encoded = 0
        self.frames_sent = 0
        self.frames_received = 0
        self.frames_aligned = 0
        self.frames_tag_failed = 0
        self.frames_duplicate_id = 0
        self.frames_out_of_order = 0
        self.drops_pacer = 0
        self.drops_queue = 0
        self.drops_encoder_empty = 0
        self.bytes_sent = 0
        self.encode_ms.clear()
        self.pipeline_e2e_ms.clear()
        self.rx_arrival_times_s.clear()
        self.queue_depths.clear()
        self.queue_ages_ms.clear()
        self.control_rtt_ms.clear()
        self.control_oneway_ms.clear()
        self.control_sent = 0
        self.control_received = 0
        self._seen_rx_ids.clear()
        self._last_rx_id = -1
        self.quality_y_samples.clear()
        self.vmaf_yuv_samples.clear()
        expected_frames = max(1, int(self.target_fps * duration_s))
        self._rx_sample_stride = max(1, expected_frames // max(1, self.max_quality_samples))

    def stop_measurement(self) -> None:
        if self.measuring:
            self.measure_end_s = time.monotonic()
            self.measuring = False

    def record_encoder_error(
        self,
        *,
        stage: str,
        exc_type: str,
        message: str,
        hardware: str | None = None,
        width: int | None = None,
        height: int | None = None,
        log_warning: str | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "stage": stage,
            "exception_type": exc_type,
            "message": message,
            "hardware": hardware,
            "resolution": [width, height] if width is not None and height is not None else None,
        }
        if log_warning:
            entry["log_warning"] = log_warning
        if len(self.encoder_errors) < 16:
            self.encoder_errors.append(entry)
        if self.nvenc_fallback_error is None:
            self.nvenc_fallback_error = entry


class TaggedGameplayTrack(MediaStreamTrack):
    """Single-consumer aiortc VideoStreamTrack producing deterministic tagged gameplay frames."""

    kind = "video"

    def __init__(
        self,
        scene_gen: StreamingSceneGenerator,
        recorder: SessionRecorder,
        fps: int,
        queue_maxsize: int = 2,
    ) -> None:
        super().__init__()
        self._scene_gen = scene_gen
        self._recorder = recorder
        self._fps = int(fps)
        self._pacer = StrictFramePacer(fps=self._fps)
        self._queue: asyncio.Queue[tuple[int, float, Any]] = asyncio.Queue(maxsize=max(1, int(queue_maxsize)))
        self._frame_seq = 1
        self._pts_step = int(round(90000 / float(self._fps)))
        self._pts = 0
        self._closed = False
        self._producer_task: asyncio.Task[None] | None = None

    def start_producer(self) -> None:
        if self._producer_task is None:
            self._producer_task = asyncio.create_task(self._produce_loop())

    def reset_pacer_drops(self) -> None:
        self._pacer.reset_counters()

    @property
    def pacer_drops(self) -> int:
        return self._pacer.dropped_slots

    async def _produce_loop(self) -> None:
        slot = self._recorder.session_idx & 0x0F
        try:
            while not self._closed:
                _, produced_at = await self._pacer.next_slot()
                if self._closed:
                    break
                fid = self._frame_seq & 0xFFFF
                if fid == 0:
                    self._frame_seq += 1
                    fid = self._frame_seq & 0xFFFF
                self._frame_seq += 1

                frame = self._scene_gen.build_av_frame(frame_id=fid, session_slot=slot)
                frame.pts = self._pts
                frame.time_base = Fraction(1, 90000)
                self._pts += self._pts_step

                # Retain bounded recent timestamp map so late frames still align
                self._recorder.produced_timestamps[fid] = produced_at
                if len(self._recorder.produced_timestamps) > 2048:
                    oldest_key = next(iter(self._recorder.produced_timestamps))
                    self._recorder.produced_timestamps.pop(oldest_key, None)

                if self._recorder.measuring:
                    self._recorder.frames_produced += 1
                    self._recorder.queue_depths.append(self._queue.qsize())

                # Bounded latest-frame queue: drop oldest frame if encoder lags behind
                if self._queue.full():
                    try:
                        self._queue.get_nowait()
                        if self._recorder.measuring:
                            self._recorder.drops_queue += 1
                    except asyncio.QueueEmpty:
                        pass
                try:
                    self._queue.put_nowait((fid, produced_at, frame))
                except asyncio.QueueFull:
                    if self._recorder.measuring:
                        self._recorder.drops_queue += 1
        except asyncio.CancelledError:
            return

    async def recv(self) -> Any:
        if self._closed:
            raise MediaStreamError("Track stopped")
        if self._producer_task is None:
            self.start_producer()
        item = await self._queue.get()
        if item is None or self._closed:
            raise MediaStreamError("Track stopped")
        fid, produced_at, frame = item
        if self._recorder.measuring:
            age_ms = max(0.0, (time.monotonic() - produced_at) * 1000.0)
            self._recorder.queue_ages_ms.append(round(age_ms, 3))
        return frame

    def stop(self) -> None:
        self._closed = True
        if self._producer_task is not None:
            self._producer_task.cancel()
        while self._queue.full():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)  # type: ignore[arg-type]
        super().stop()


class _EncoderWarningCapture(logging.Handler):
    """Captures warning log lines from consoleagent.video_encoder during a single encode call."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.messages.append(record.getMessage())
        except Exception:
            pass


class LabEncoderProxy:
    """Thin QA measurement proxy around real consoleagent.video_encoder encoder."""

    def __init__(self, inner: Any, recorder: SessionRecorder) -> None:
        self._inner = inner
        self._recorder = recorder
        orig_open_hw = getattr(inner, "_open_hardware", None)
        if callable(orig_open_hw):
            def _observed_open_hardware(frame: Any, bitrate: int) -> Any:
                try:
                    return orig_open_hw(frame, bitrate)
                except Exception as exc:
                    self._recorder.record_encoder_error(
                        stage="_open_hardware",
                        exc_type=type(exc).__name__,
                        message=str(exc),
                        hardware=getattr(inner, "hardware", None),
                        width=getattr(frame, "width", None),
                        height=getattr(frame, "height", None),
                    )
                    raise

            setattr(inner, "_open_hardware", _observed_open_hardware)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def target_bitrate(self) -> int:
        return self._inner.target_bitrate

    @target_bitrate.setter
    def target_bitrate(self, value: int) -> None:
        self._inner.target_bitrate = value

    def encode(self, frame: Any, force_keyframe: bool = False) -> tuple[list[bytes], int]:
        watch_warnings = (
            self._recorder.requested_encoder == "nvenc"
            and not self._recorder.nvenc_fallback_detected
        )
        warn_handler: _EncoderWarningCapture | None = None
        enc_logger: logging.Logger | None = None
        if watch_warnings:
            warn_handler = _EncoderWarningCapture()
            enc_logger = logging.getLogger("consoleagent.video_encoder")
            enc_logger.addHandler(warn_handler)

        t0 = time.perf_counter()
        try:
            payloads, timestamp = self._inner.encode(frame, force_keyframe)
        except Exception as exc:
            self._recorder.record_encoder_error(
                stage="encode",
                exc_type=type(exc).__name__,
                message=str(exc),
                hardware=getattr(self._inner, "hardware", None),
                width=getattr(frame, "width", None),
                height=getattr(frame, "height", None),
                log_warning=warn_handler.messages[0] if warn_handler and warn_handler.messages else None,
            )
            raise
        finally:
            if enc_logger is not None and warn_handler is not None:
                enc_logger.removeHandler(warn_handler)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        codec_ctx = getattr(self._inner, "codec", None)
        actual_name = getattr(codec_ctx, "name", None) or type(self._inner).__name__
        self._recorder.effective_encoder = actual_name
        if self._recorder.requested_encoder == "nvenc" and actual_name != "h264_nvenc":
            self._recorder.nvenc_fallback_detected = True
            if warn_handler and warn_handler.messages:
                if self._recorder.nvenc_fallback_error is not None:
                    self._recorder.nvenc_fallback_error.setdefault("log_warning", warn_handler.messages[0])
                else:
                    self._recorder.record_encoder_error(
                        stage="video_encoder_log",
                        exc_type="LoggedWarning",
                        message=warn_handler.messages[0],
                        hardware="nvenc",
                        width=getattr(frame, "width", None),
                        height=getattr(frame, "height", None),
                        log_warning=warn_handler.messages[0],
                    )

        if self._recorder.measuring:
            self._recorder.encode_ms.append(round(elapsed_ms, 3))
            if payloads:
                self._recorder.frames_encoded += 1
                self._recorder.frames_sent += 1
                self._recorder.bytes_sent += sum(len(p) for p in payloads)
            else:
                self._recorder.drops_encoder_empty += 1
        return payloads, timestamp

    def pack(self, packet: Any) -> tuple[list[bytes], int]:
        return self._inner.pack(packet)


class LoopbackStreamingSession:
    """One isolated aiortc loopback session (sender + receiver + control channel + impairment pipes)."""

    def __init__(
        self,
        *,
        session_idx: int,
        scene_gen: StreamingSceneGenerator,
        fps: int,
        bitrate_kbps: int,
        encoder_mode: str,
        network_profile: NetworkProfile,
        max_quality_samples: int = 36,
        max_vmaf_samples: int = 12,
        enable_control_channel: bool = True,
    ) -> None:
        self.session_idx = session_idx
        self.scene_gen = scene_gen
        self.fps = int(fps)
        self.bitrate_kbps = int(bitrate_kbps)
        self.encoder_mode = normalize_encoder_mode(encoder_mode)
        self.network_profile = network_profile
        self.enable_control_channel = enable_control_channel

        self.recorder = SessionRecorder(
            session_idx=session_idx,
            requested_encoder=self.encoder_mode,
            target_fps=self.fps,
            bitrate_kbps=self.bitrate_kbps,
            max_quality_samples=max_quality_samples,
            max_vmaf_samples=max_vmaf_samples,
        )
        self.video_telemetry = VideoTelemetry()
        self.video_diagnostics = VideoDiagnostics()
        self.video_telemetry.diagnostics = self.video_diagnostics

        self.pc_send: RTCPeerConnection | None = None
        self.pc_recv: RTCPeerConnection | None = None
        self.track: TaggedGameplayTrack | None = None
        self.fwd_pipe: NetworkImpairmentPipe | None = None
        self.rev_pipe: NetworkImpairmentPipe | None = None
        self._rx_task: asyncio.Task[None] | None = None
        self._ctrl_task: asyncio.Task[None] | None = None
        self._dc_send: Any = None
        self._dc_open_ev = asyncio.Event()
        self._rx_started_ev = asyncio.Event()
        self._closed = False

    async def start(self) -> None:
        # Strict loopback-only RTCConfiguration (zero STUN/TURN)
        cfg = RTCConfiguration(iceServers=[])
        self.pc_send = RTCPeerConnection(configuration=cfg)
        self.pc_recv = RTCPeerConnection(configuration=cfg)

        self.track = TaggedGameplayTrack(
            scene_gen=self.scene_gen,
            recorder=self.recorder,
            fps=self.fps,
            queue_maxsize=2,
        )
        sender = self.pc_send.addTrack(self.track)

        # Force H.264 codec negotiation (matching agent/consoleagent/h264_negotiation.py)
        caps = RTCRtpSender.getCapabilities("video")
        h264_codecs = [c for c in caps.codecs if c.mimeType.lower() == "video/h264"]
        if not h264_codecs:
            raise RuntimeError("Codec H.264 indisponível no aiortc para negociação.")
        for transceiver in self.pc_send.getTransceivers():
            if transceiver.sender is sender:
                transceiver.setCodecPreferences(h264_codecs)

        hw_arg = "nvenc" if self.encoder_mode == "nvenc" else None

        def _make_encoder(codec: Any) -> Any:
            enc = encoder_for(
                codec,
                max_kbps=max(self.bitrate_kbps, 1000),
                preset="veryfast",
                hardware=hw_arg,
                limit_bitrate=False,
                frame_rate_source=lambda: self.fps,
            )
            enc.target_bitrate = self.bitrate_kbps * 1000
            return LabEncoderProxy(enc, self.recorder)

        # Attach product VideoTelemetry/NetworkTelemetry observer (read-only reuse of media_telemetry.py)
        observe_sender(sender, self.video_telemetry, encoder_factory=_make_encoder)

        # Control channel (WebRTC RTCDataChannel — ordered=False, maxRetransmits=0 like gamepad)
        if self.enable_control_channel:
            dc = self.pc_send.createDataChannel("control", ordered=False, maxRetransmits=0)
            self._dc_send = dc

            @dc.on("open")
            def _on_dc_open() -> None:
                self._dc_open_ev.set()

            @dc.on("message")
            def _on_dc_reply(message: Any) -> None:
                if not self.recorder.measuring:
                    return
                if isinstance(message, (bytes, bytearray)) and len(message) == _CONTROL_STRUCT.size:
                    _, tx_ns = _CONTROL_STRUCT.unpack(message)
                    rtt_ms = max(0.0, (time.monotonic_ns() - tx_ns) / 1_000_000.0)
                    self.recorder.control_received += 1
                    self.recorder.control_rtt_ms.append(round(rtt_ms, 3))
                    self.recorder.control_oneway_ms.append(round(rtt_ms * 0.5, 3))

            @self.pc_recv.on("datachannel")
            def _on_remote_dc(channel: Any) -> None:
                @channel.on("message")
                def _on_msg(msg: Any) -> None:
                    if channel.readyState == "open":
                        try:
                            channel.send(msg)
                        except Exception:
                            pass

        @self.pc_recv.on("track")
        def _on_track(remote_track: MediaStreamTrack) -> None:
            if remote_track.kind == "video":
                self._rx_task = asyncio.create_task(self._recv_loop(remote_track))

        # Local SDP offer/answer loopback handshake
        offer = await self.pc_send.createOffer()
        await self.pc_send.setLocalDescription(offer)
        await self.pc_recv.setRemoteDescription(self.pc_send.localDescription)
        answer = await self.pc_recv.createAnswer()
        await self.pc_recv.setLocalDescription(answer)
        await self.pc_send.setRemoteDescription(self.pc_recv.localDescription)

        # Wait until video starts flowing on receiver (up to 8s)
        await asyncio.wait_for(self._rx_started_ev.wait(), timeout=8.0)

        # Attach isolated QA network impairment pipes after DTLS/ICE handshake is connected
        self.fwd_pipe = attach_impairment_to_dtls_transport(
            sender.transport,
            self.network_profile,
            direction="forward",
            apply_bandwidth_shaping=True,
            seed_offset=self.session_idx * 101,
        )
        receivers = self.pc_recv.getReceivers()
        if receivers and getattr(receivers[0], "transport", None) is not None:
            self.rev_pipe = attach_impairment_to_dtls_transport(
                receivers[0].transport,
                self.network_profile,
                direction="reverse",
                apply_bandwidth_shaping=False,
                seed_offset=self.session_idx * 101 + 53,
            )

        if self.enable_control_channel:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._dc_open_ev.wait(), timeout=2.0)
            self._ctrl_task = asyncio.create_task(self._control_probe_loop())

    async def _control_probe_loop(self) -> None:
        """Send 31.25 Hz (32ms MEL-0132 cadence) control probes over WebRTC DataChannel."""
        seq = 0
        try:
            while not self._closed:
                await asyncio.sleep(0.032)
                if self._closed:
                    break
                if self._dc_send is not None and self._dc_send.readyState == "open" and self.recorder.measuring:
                    seq += 1
                    payload = _CONTROL_STRUCT.pack(seq, time.monotonic_ns())
                    try:
                        self._dc_send.send(payload)
                        self.recorder.control_sent += 1
                    except Exception:
                        pass
        except asyncio.CancelledError:
            return

    async def _recv_loop(self, remote_track: MediaStreamTrack) -> None:
        """Drain decoded frames in real time, decode lightweight visual tag, and buffer bounded quality samples."""
        expected_slot = self.session_idx & 0x0F
        try:
            while not self._closed:
                frame = await remote_track.recv()
                rx_now = time.monotonic()
                if not self._rx_started_ev.is_set():
                    self._rx_started_ev.set()

                if not self.recorder.measuring:
                    continue

                self.recorder.frames_received += 1
                self.recorder.rx_arrival_times_s.append(rx_now)

                # Ultra-fast top-strip tag extraction (reads only 32 rows; full Y copied only on quality samples)
                tag_band = extract_tag_band_y(frame)
                tag = decode_visual_tag(tag_band)
                if tag is None or tag.session_slot != expected_slot:
                    self.recorder.frames_tag_failed += 1
                    continue

                fid = tag.frame_id
                self.recorder.frames_aligned += 1
                if fid in self.recorder._seen_rx_ids:
                    self.recorder.frames_duplicate_id += 1
                else:
                    self.recorder._seen_rx_ids.add(fid)
                    if fid < self.recorder._last_rx_id:
                        self.recorder.frames_out_of_order += 1
                    self.recorder._last_rx_id = max(self.recorder._last_rx_id, fid)

                tx_time = self.recorder.produced_timestamps.get(fid)
                if tx_time is not None:
                    e2e_ms = max(0.0, (rx_now - tx_time) * 1000.0)
                    self.recorder.pipeline_e2e_ms.append(round(e2e_ms, 3))

                # Sample evenly for post-run PSNR/SSIM and VMAF (zero hot-path interference)
                aligned_n = self.recorder.frames_aligned
                if (
                    len(self.recorder.quality_y_samples) < self.recorder.max_quality_samples
                    and (aligned_n - 1) % self.recorder._rx_sample_stride == 0
                ):
                    self.recorder.quality_y_samples.append((fid, extract_y_plane(frame)))
                    vmaf_step = max(1, self.recorder.max_quality_samples // max(1, self.recorder.max_vmaf_samples))
                    if (
                        len(self.recorder.vmaf_yuv_samples) < self.recorder.max_vmaf_samples
                        and (len(self.recorder.quality_y_samples) - 1) % vmaf_step == 0
                    ):
                        self.recorder.vmaf_yuv_samples.append((fid, extract_yuv420p_planes(frame)))
        except asyncio.CancelledError:
            return
        except Exception:
            return

    def begin_measurement(self, duration_s: float) -> None:
        if self.track is not None:
            self.track.reset_pacer_drops()
        if self.fwd_pipe is not None:
            self.fwd_pipe.set_measuring(True)
        if self.rev_pipe is not None:
            self.rev_pipe.set_measuring(True)
        # Flush warm-up telemetry snapshots before starting clean measurement window
        self.video_telemetry.snapshot(1.0)
        self.video_diagnostics.snapshot()
        self.recorder.start_measurement(duration_s=duration_s)

    def end_measurement(self) -> tuple[dict[str, Any], dict[str, Any]]:
        self.recorder.stop_measurement()
        if self.track is not None:
            self.recorder.drops_pacer = self.track.pacer_drops
        if self.fwd_pipe is not None:
            self.fwd_pipe.set_measuring(False)
        if self.rev_pipe is not None:
            self.rev_pipe.set_measuring(False)
        eff_dur = max(0.001, self.recorder.measure_end_s - self.recorder.measure_start_s)
        vt_snap = self.video_telemetry.snapshot(eff_dur)
        vd_snap = self.video_diagnostics.snapshot()
        return vt_snap, vd_snap

    async def close(self) -> None:
        self._closed = True
        if self.track is not None:
            self.track.stop()
        if self._ctrl_task is not None:
            self._ctrl_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
                await asyncio.wait_for(self._ctrl_task, timeout=2.0)
        if self._rx_task is not None:
            self._rx_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
                await asyncio.wait_for(self._rx_task, timeout=2.0)
        if self.fwd_pipe is not None:
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(self.fwd_pipe.close(), timeout=2.0)
        if self.rev_pipe is not None:
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(self.rev_pipe.close(), timeout=2.0)
        if self.pc_send is not None:
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(self.pc_send.close(), timeout=4.0)
        if self.pc_recv is not None:
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(self.pc_recv.close(), timeout=4.0)

    def build_session_report(
        self,
        vt_snap: dict[str, Any],
        vd_snap: dict[str, Any],
        *,
        compute_vmaf: bool = True,
    ) -> dict[str, Any]:
        """Compute post-run PSNR/SSIM/VMAF, freezes, pacing, and ConsoleAgent-aligned summary."""
        r = self.recorder
        eff_dur = max(0.001, r.measure_end_s - r.measure_start_s)
        slot = self.session_idx & 0x0F

        psnr_vals: list[float] = []
        ssim_vals: list[float] = []
        for fid, rx_y in r.quality_y_samples:
            ref_y, _, _ = self.scene_gen.get_reference_planes(fid, session_slot=slot)
            if ref_y.shape == rx_y.shape:
                psnr_vals.append(compute_psnr(ref_y, rx_y))
                ssim_vals.append(compute_ssim(ref_y, rx_y))

        vmaf_res_dict: dict[str, Any]
        if compute_vmaf and r.vmaf_yuv_samples:
            vmaf_pairs = [
                (dist_yuv, self.scene_gen.get_reference_planes(fid, session_slot=slot))
                for fid, dist_yuv in r.vmaf_yuv_samples
            ]
            vmaf_res_dict = compute_vmaf_pairs(vmaf_pairs, fps=self.fps, n_threads=2).to_dict()
        else:
            vmaf_res_dict = {
                "available": is_libvmaf_available(),
                "frames_evaluated": 0,
                "mean": None,
                "min": None,
                "harmonic_mean": None,
                "error": "disabled" if not compute_vmaf else "no_vmaf_samples",
            }

        # Free buffered frames immediately after quality computation
        r.quality_y_samples.clear()
        r.vmaf_yuv_samples.clear()

        fwd_summary = self.fwd_pipe.summary(elapsed_s=eff_dur) if self.fwd_pipe is not None else {}
        rev_summary = self.rev_pipe.summary(elapsed_s=eff_dur) if self.rev_pipe is not None else {}

        injected_oneway_p50 = float(fwd_summary.get("injected_oneway_p50_ms", 0.0))
        pipeline_local_samples = [max(0.0, v - injected_oneway_p50) for v in r.pipeline_e2e_ms]

        freezes = detect_freezes(
            r.rx_arrival_times_s,
            window_start_s=r.measure_start_s,
            window_end_s=r.measure_end_s,
            threshold_ms=FREEZE_THRESHOLD_MS,
        )
        pacing = compute_pacing_stats(r.rx_arrival_times_s, target_fps=self.fps)
        encode_dist = summarize_distribution(r.encode_ms)
        e2e_dist = summarize_distribution(r.pipeline_e2e_ms)
        local_dist = summarize_distribution(pipeline_local_samples)
        ctrl_rtt_dist = summarize_distribution(r.control_rtt_ms)
        ctrl_oneway_dist = summarize_distribution(r.control_oneway_ms)
        psnr_dist = summarize_distribution(psnr_vals, include_low_tail=True)
        ssim_dist = summarize_distribution(ssim_vals, include_low_tail=True)

        budget_ms = 1000.0 / float(self.fps)
        over_budget_pct = (
            round(sum(1 for v in r.encode_ms if v > budget_ms) / len(r.encode_ms) * 100.0, 2)
            if r.encode_ms
            else 0.0
        )

        # Effective loss: combines simulated pipe drop + RTCP loss visibility
        pipe_loss_pct = float(fwd_summary.get("effective_loss_pct", 0.0))
        rtcp_lost_pkts = int(vt_snap.get("rede_pacotes_perdidos") or 0)
        rtp_in = int(fwd_summary.get("rtp_packets_in") or 0)
        rtcp_loss_pct = round((rtcp_lost_pkts / rtp_in * 100.0), 3) if rtp_in > 0 else 0.0
        effective_loss_pct = round(max(pipe_loss_pct, rtcp_loss_pct), 3)

        aligned_ratio = round(r.frames_aligned / r.frames_received, 4) if r.frames_received > 0 else 0.0
        sent_bitrate_kbps = round((r.bytes_sent * 8.0) / eff_dur / 1000.0, 2)
        rx_bitrate_kbps = float(fwd_summary.get("forwarded_bitrate_kbps", sent_bitrate_kbps))

        rtcp_rtt_ms = vt_snap.get("rede_rtt_ms")
        injected_rtt_ms = float(self.network_profile.added_rtt_ms)

        # Aligned ConsoleAgent telemetry dictionary (matching media_telemetry.py & input_timing.py)
        consoleagent_aligned = {
            "encoder": r.effective_encoder,
            "preset": vt_snap.get("preset"),
            "resolucao": [self.scene_gen.width, self.scene_gen.height],
            "bitrate_alvo_bps": self.bitrate_kbps * 1000,
            "bitrate_efetivo_bps": int(round(sent_bitrate_kbps * 1000)),
            "fps_enviado": round(r.frames_sent / eff_dur, 2),
            "encode_media_ms": encode_dist["mean"],
            "encode_p95_ms": encode_dist["p95"],
            "quadros_sem_payload": r.drops_encoder_empty,
            "encoder_keyframes_generated": vd_snap.get("encoder_keyframes_generated", 0),
            "rede_relatorios": vt_snap.get("rede_relatorios"),
            "rede_pacotes_perdidos": vt_snap.get("rede_pacotes_perdidos"),
            "rede_perda_max_pct": vt_snap.get("rede_perda_max_pct"),
            "rede_jitter_max_ms": vt_snap.get("rede_jitter_max_ms"),
            "rede_rtt_ms": rtcp_rtt_ms,
            "pedidos_quadro_chave": vt_snap.get("pedidos_quadro_chave"),
            "reenvios_pedidos": vt_snap.get("reenvios_pedidos"),
            "reenvios_pacotes": vt_snap.get("reenvios_pacotes"),
            "control_p50_ms": ctrl_oneway_dist["p50"],
            "control_p95_ms": ctrl_oneway_dist["p95"],
        }

        return {
            "session_idx": self.session_idx,
            "effective_duration_s": round(eff_dur, 3),
            "requested_encoder": self.encoder_mode,
            "effective_encoder": r.effective_encoder,
            "nvenc_fallback_detected": r.nvenc_fallback_detected,
            "nvenc_fallback_error": r.nvenc_fallback_error,
            "encoder_errors": list(r.encoder_errors),
            "fps": {
                "target": self.fps,
                "produced": round(r.frames_produced / eff_dur, 2),
                "encoded": round(r.frames_encoded / eff_dur, 2),
                "sent": round(r.frames_sent / eff_dur, 2),
                "received": round(r.frames_received / eff_dur, 2),
                "aligned": round(r.frames_aligned / eff_dur, 2),
            },
            "frames": {
                "produced": r.frames_produced,
                "encoded": r.frames_encoded,
                "sent": r.frames_sent,
                "received": r.frames_received,
                "aligned": r.frames_aligned,
                "tag_decode_failed": r.frames_tag_failed,
                "duplicate_ids": r.frames_duplicate_id,
                "out_of_order": r.frames_out_of_order,
                "aligned_ratio": aligned_ratio,
            },
            "drops": {
                "pacer": r.drops_pacer,
                "queue": r.drops_queue,
                "encoder_empty": r.drops_encoder_empty,
                "network_loss_packets": int(fwd_summary.get("packets_dropped_loss", 0)),
                "network_bw_packets": int(fwd_summary.get("packets_dropped_bandwidth", 0)),
                "rx_unaligned": r.frames_tag_failed,
            },
            "queues": {
                "depth_max": max(r.queue_depths) if r.queue_depths else 0,
                "depth_p95": percentile(sorted(float(x) for x in r.queue_depths), 95) if r.queue_depths else 0.0,
                "age_ms": summarize_distribution(r.queue_ages_ms),
            },
            "bitrate": {
                "target_kbps": self.bitrate_kbps,
                "sent_kbps": sent_bitrate_kbps,
                "received_kbps": rx_bitrate_kbps,
            },
            "latency": {
                "encode_ms": {**encode_dist, "budget_ms": round(budget_ms, 2), "over_budget_pct": over_budget_pct},
                "pipeline_e2e_loopback_ms": e2e_dist,
                "pipeline_local_excl_injected_net_ms": local_dist,
                "network_rtt": {
                    "configured_added_rtt_ms": injected_rtt_ms,
                    "rtcp_measured_rtt_ms": rtcp_rtt_ms,
                    "injected_oneway_p50_ms": fwd_summary.get("injected_oneway_p50_ms", 0.0),
                    "injected_oneway_p95_ms": fwd_summary.get("injected_oneway_p95_ms", 0.0),
                },
                "control_datachannel": {
                    "sent": r.control_sent,
                    "received": r.control_received,
                    "rtt_ms": ctrl_rtt_dist,
                    "oneway_ms": ctrl_oneway_dist,
                },
                "input_to_photon_hardware_ms": None,
                "input_to_photon_status": PHYSICAL_HARDWARE_BLOCKED_LABEL,
            },
            "network": {
                "profile": self.network_profile.name,
                "effective_loss_pct": effective_loss_pct,
                "pipe_forward": fwd_summary,
                "pipe_reverse": rev_summary,
                "rtcp_jitter_max_ms": vt_snap.get("rede_jitter_max_ms"),
                "rtcp_nacks": vt_snap.get("reenvios_pedidos"),
                "rtcp_keyframe_requests": vt_snap.get("pedidos_quadro_chave"),
            },
            "pacing": pacing,
            "freezes": freezes,
            "quality": {
                "psnr_y_db": psnr_dist,
                "ssim_y": ssim_dist,
                "vmaf": vmaf_res_dict,
                "samples_psnr_ssim": len(psnr_vals),
            },
            "consoleagent_telemetry_aligned": consoleagent_aligned,
        }


async def run_scenario(
    *,
    profile_name: str,
    sessions_count: int,
    encoder_mode: str,
    network_profile: NetworkProfile,
    duration_s: float = 6.0,
    warmup_s: float = 1.5,
    cooldown_s: float = 0.8,
    bitrate_kbps: int | None = None,
    max_quality_samples: int = 30,
    max_vmaf_samples: int = 10,
    compute_vmaf: bool = True,
    scene_cache: dict[tuple[int, int], StreamingSceneGenerator] | None = None,
    clean_baseline_quality: dict[str, float | None] | None = None,
    thresholds: RegressionThresholds | None = None,
) -> dict[str, Any]:
    """Execute one multi-session isolated QA loopback scenario and return complete structured telemetry."""
    if profile_name not in SUPPORTED_PROFILES:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Perfil de vídeo desconhecido: {profile_name!r}. "
            f"Aceitos: {sorted(SUPPORTED_PROFILES)}"
        )
    width, height, fps, default_kbps = SUPPORTED_PROFILES[profile_name]
    eff_bitrate = int(bitrate_kbps if bitrate_kbps is not None else default_kbps)
    norm_encoder = normalize_encoder_mode(encoder_mode)

    safety_info = assert_streaming_lab_safe(
        sessions=sessions_count,
        duration_s=duration_s,
        warmup_s=warmup_s,
        fps=fps,
        bitrate_kbps=eff_bitrate,
        ice_servers=[],
        loss_pct=network_profile.packet_loss_pct,
        jitter_ms=network_profile.jitter_ms,
        added_rtt_ms=network_profile.added_rtt_ms,
        bandwidth_kbps=network_profile.bandwidth_kbps,
    )

    if scene_cache is not None and (width, height) in scene_cache:
        scene_gen = scene_cache[(width, height)]
    else:
        pool_sz = 60 if width >= 1920 else 90
        scene_gen = StreamingSceneGenerator(width=width, height=height, pool_size=pool_sz, seed=273)
        if scene_cache is not None:
            scene_cache[(width, height)] = scene_gen

    proc = psutil.Process(os.getpid())
    ram_before_mb = proc.memory_info().rss / (1024 * 1024)
    sys_mon = SysMonitor(target_pid=os.getpid())
    ram_aborted = False
    error_detail: str | None = None

    sessions: list[LoopbackStreamingSession] = []
    vt_snaps: list[tuple[dict[str, Any], dict[str, Any]]] = []

    with windows_high_res_timer(1):
        try:
            for idx in range(sessions_count):
                sess = LoopbackStreamingSession(
                    session_idx=idx,
                    scene_gen=scene_gen,
                    fps=fps,
                    bitrate_kbps=eff_bitrate,
                    encoder_mode=norm_encoder,
                    network_profile=network_profile,
                    max_quality_samples=max_quality_samples,
                    max_vmaf_samples=max_vmaf_samples,
                    enable_control_channel=True,
                )
                sessions.append(sess)

            # Start sessions concurrently
            await asyncio.gather(*(s.start() for s in sessions))

            if warmup_s > 0:
                await asyncio.sleep(warmup_s)

            for s in sessions:
                s.begin_measurement(duration_s=duration_s)

            await asyncio.to_thread(sys_mon.sample_once, True)
            t_end = time.monotonic() + duration_s
            while time.monotonic() < t_end:
                remaining = t_end - time.monotonic()
                await asyncio.sleep(min(0.5, max(0.05, remaining)))
                sample = await asyncio.to_thread(sys_mon.sample_once, True)
                if sample["ram_pct"] >= DEFAULT_RAM_ABORT_PCT:
                    ram_aborted = True
                    break

            for s in sessions:
                vt_snaps.append(s.end_measurement())
        except Exception as exc:
            error_detail = f"{type(exc).__name__}: {exc}"
        finally:
            await asyncio.gather(*(s.close() for s in sessions), return_exceptions=True)

    session_reports: list[dict[str, Any]] = []
    for idx, s in enumerate(sessions):
        vt_s, vd_s = vt_snaps[idx] if idx < len(vt_snaps) else ({}, {})
        session_reports.append(s.build_session_report(vt_s, vd_s, compute_vmaf=compute_vmaf))

    # Release references and collect garbage before measuring retained RAM delta
    sessions.clear()
    gc.collect()
    if cooldown_s > 0:
        await asyncio.sleep(cooldown_s)
    ram_after_mb = proc.memory_info().rss / (1024 * 1024)

    sys_summary = sys_mon.summary()
    gpu_samples = [s["gpu"] for s in sys_mon.samples if "gpu" in s]
    gpu_utils = [g["gpu_util_pct"] for g in gpu_samples if g.get("gpu_util_pct") is not None]
    vram_used = [g["vram_used_mib"] for g in gpu_samples if g.get("vram_used_mib") is not None]
    vram_total = next((g["vram_total_mib"] for g in gpu_samples if g.get("vram_total_mib")), None)
    nvenc_sess = [g["nvenc_sessions"] for g in gpu_samples if g.get("nvenc_sessions") is not None]
    nvenc_fps = [g["nvenc_avg_fps"] for g in gpu_samples if g.get("nvenc_avg_fps") is not None]
    nvenc_lat_us = [g["nvenc_avg_latency_us"] for g in gpu_samples if g.get("nvenc_avg_latency_us") is not None]

    resources = {
        **sys_summary,
        "ram_before_mb": round(ram_before_mb, 2),
        "ram_after_mb": round(ram_after_mb, 2),
        "ram_retained_delta_mb": round(ram_after_mb - ram_before_mb, 2),
        "ram_safety_aborted": ram_aborted,
        "gpu_util_avg_pct": round(statistics.mean(gpu_utils), 2) if gpu_utils else None,
        "gpu_util_peak_pct": round(max(gpu_utils), 2) if gpu_utils else None,
        "vram_peak_mib": round(max(vram_used), 1) if vram_used else None,
        "vram_total_mib": vram_total,
        "vram_peak_pct": round(max(vram_used) / vram_total * 100.0, 2) if vram_used and vram_total else None,
        "nvenc_sessions_peak": max(nvenc_sess) if nvenc_sess else None,
        "nvenc_avg_fps_mean": round(statistics.mean(nvenc_fps), 2) if nvenc_fps else None,
        "nvenc_avg_latency_ms": round(statistics.mean(nvenc_lat_us) / 1000.0, 3) if nvenc_lat_us else None,
    }

    def _mean_or_none(vals: Sequence[float | None]) -> float | None:
        clean = [float(v) for v in vals if v is not None]
        return round(statistics.mean(clean), 3) if clean else None

    def _max_or_none(vals: Sequence[float | None]) -> float | None:
        clean = [float(v) for v in vals if v is not None]
        return round(max(clean), 3) if clean else None

    effective_encoders = sorted({str(sr["effective_encoder"]) for sr in session_reports if sr.get("effective_encoder")})
    nvenc_fallback_sessions = sum(1 for sr in session_reports if sr.get("nvenc_fallback_detected"))
    nvenc_fallback_errors = [
        {"session_idx": sr["session_idx"], **sr["nvenc_fallback_error"]}
        for sr in session_reports
        if isinstance(sr.get("nvenc_fallback_error"), dict)
    ]

    agg_psnr = _mean_or_none([sr["quality"]["psnr_y_db"]["mean"] for sr in session_reports])
    agg_ssim = _mean_or_none([sr["quality"]["ssim_y"]["mean"] for sr in session_reports])
    agg_vmaf = _mean_or_none([sr["quality"]["vmaf"]["mean"] for sr in session_reports])

    aggregate = {
        "sessions_count": sessions_count,
        "effective_encoders": effective_encoders,
        "nvenc_fallback_sessions": nvenc_fallback_sessions,
        "nvenc_fallback_errors": nvenc_fallback_errors,
        "fps_produced_mean": _mean_or_none([sr["fps"]["produced"] for sr in session_reports]),
        "fps_encoded_mean": _mean_or_none([sr["fps"]["encoded"] for sr in session_reports]),
        "fps_sent_mean": _mean_or_none([sr["fps"]["sent"] for sr in session_reports]),
        "fps_received_mean": _mean_or_none([sr["fps"]["received"] for sr in session_reports]),
        "fps_aligned_mean": _mean_or_none([sr["fps"]["aligned"] for sr in session_reports]),
        "aligned_ratio_mean": _mean_or_none([sr["frames"]["aligned_ratio"] for sr in session_reports]),
        "bitrate_sent_total_kbps": round(sum(sr["bitrate"]["sent_kbps"] for sr in session_reports), 2),
        "bitrate_received_total_kbps": round(sum(sr["bitrate"]["received_kbps"] for sr in session_reports), 2),
        "encode_p50_ms": _mean_or_none([sr["latency"]["encode_ms"]["p50"] for sr in session_reports]),
        "encode_p95_ms": _max_or_none([sr["latency"]["encode_ms"]["p95"] for sr in session_reports]),
        "encode_p99_ms": _max_or_none([sr["latency"]["encode_ms"]["p99"] for sr in session_reports]),
        "pipeline_e2e_p50_ms": _mean_or_none([sr["latency"]["pipeline_e2e_loopback_ms"]["p50"] for sr in session_reports]),
        "pipeline_e2e_p95_ms": _max_or_none([sr["latency"]["pipeline_e2e_loopback_ms"]["p95"] for sr in session_reports]),
        "pipeline_e2e_p99_ms": _max_or_none([sr["latency"]["pipeline_e2e_loopback_ms"]["p99"] for sr in session_reports]),
        "pipeline_local_p95_ms": _max_or_none([sr["latency"]["pipeline_local_excl_injected_net_ms"]["p95"] for sr in session_reports]),
        "network_rtcp_rtt_ms": _mean_or_none([sr["latency"]["network_rtt"]["rtcp_measured_rtt_ms"] for sr in session_reports]),
        "control_p50_ms": _mean_or_none([sr["latency"]["control_datachannel"]["oneway_ms"]["p50"] for sr in session_reports]),
        "control_p95_ms": _max_or_none([sr["latency"]["control_datachannel"]["oneway_ms"]["p95"] for sr in session_reports]),
        "control_p99_ms": _max_or_none([sr["latency"]["control_datachannel"]["oneway_ms"]["p99"] for sr in session_reports]),
        "pacing_p95_ms": _max_or_none([sr["pacing"]["intervals_ms"]["p95"] for sr in session_reports]),
        "pacing_jitter_std_ms": _mean_or_none([sr["pacing"]["jitter_std_ms"] for sr in session_reports]),
        "freezes_gt_500ms_total": sum(int(sr["freezes"]["count"]) for sr in session_reports),
        "max_freeze_ms": _max_or_none([sr["freezes"]["max_freeze_ms"] for sr in session_reports]) or 0.0,
        "effective_loss_pct": _mean_or_none([sr["network"]["effective_loss_pct"] for sr in session_reports]) or 0.0,
        "drops_total": sum(
            sr["drops"]["pacer"] + sr["drops"]["queue"] + sr["drops"]["encoder_empty"] + sr["drops"]["rx_unaligned"]
            for sr in session_reports
        ),
        "queue_depth_max": max((sr["queues"]["depth_max"] for sr in session_reports), default=0),
        "psnr_y_mean_db": agg_psnr,
        "psnr_y_p05_db": _mean_or_none([sr["quality"]["psnr_y_db"]["p05"] for sr in session_reports]),
        "ssim_y_mean": agg_ssim,
        "ssim_y_p05": _mean_or_none([sr["quality"]["ssim_y"]["p05"] for sr in session_reports]),
        "vmaf_mean": agg_vmaf,
    }

    scenario_id = f"{profile_name}_{norm_encoder}_{sessions_count}s_{network_profile.name}"
    scenario_report: dict[str, Any] = {
        "scenario_id": scenario_id,
        "profile": profile_name,
        "resolution": [width, height],
        "fps": fps,
        "bitrate_target_kbps": eff_bitrate,
        "sessions_count": sessions_count,
        "requested_encoder": norm_encoder,
        "network_profile": network_profile.to_dict(),
        "source_scene": scene_gen.stats.to_dict(),
        "quality_attribution": compute_quality_attribution(
            source_stats=scene_gen.stats.to_dict(),
            pipeline_psnr_mean=agg_psnr,
            pipeline_ssim_mean=agg_ssim,
            pipeline_vmaf_mean=agg_vmaf,
            clean_baseline=clean_baseline_quality,
        ),
        "aggregate": aggregate,
        "resources": resources,
        "preload_host_guard": safety_info.get("host_guard"),
        "sessions": session_reports,
        "error": error_detail,
        "disclaimer": LOOPBACK_DISCLAIMER,
    }
    scenario_report["regression"] = evaluate_scenario_regression(scenario_report, thresholds=thresholds)
    return scenario_report


def write_lab_reports(
    baseline: dict[str, Any],
    *,
    report_dir: Path = DEFAULT_REPORT_DIR,
) -> dict[str, Path]:
    """Write consolidated JSON, per-scenario session JSONs, SVG charts, and Markdown report."""
    report_dir.mkdir(parents=True, exist_ok=True)
    sessions_dir = report_dir / "streaming_lab_sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)

    json_path = report_dir / "streaming_lab_baseline.json"
    json_path.write_text(json.dumps(baseline, indent=2, ensure_ascii=False), encoding="utf-8")

    scenarios: list[dict[str, Any]] = baseline.get("scenarios", [])
    for sc in scenarios:
        sc_path = sessions_dir / f"{sc['scenario_id']}.json"
        sc_path.write_text(json.dumps(sc, indent=2, ensure_ascii=False), encoding="utf-8")

    # Build charts across stable scenarios
    stable_scs = [sc for sc in scenarios if sc["network_profile"]["is_stable"]]
    labels = [f"{sc['profile']} {sc['requested_encoder']} {sc['sessions_count']}s" for sc in stable_scs]

    quality_svg = report_dir / "streaming_lab_quality.svg"
    latency_svg = report_dir / "streaming_lab_latency.svg"
    fps_svg = report_dir / "streaming_lab_fps.svg"

    if stable_scs:
        write_bar_line_svg(
            quality_svg,
            "QA Streaming Lab — Qualidade Visual (PSNR dB e VMAF)",
            labels,
            {
                "PSNR-Y (dB)": [round(sc["aggregate"]["psnr_y_mean_db"] or 0.0, 1) for sc in stable_scs],
                "VMAF (0-100)": [round(sc["aggregate"]["vmaf_mean"] or 0.0, 1) for sc in stable_scs],
            },
            y_label="score / dB",
        )
        write_bar_line_svg(
            latency_svg,
            "QA Streaming Lab — Latencia Encode P95 vs Pipeline Loopback P95 (ms)",
            labels,
            {
                "Encode P95 (ms)": [round(sc["aggregate"]["encode_p95_ms"] or 0.0, 2) for sc in stable_scs],
                "Pipeline E2E P95 (ms)": [round(sc["aggregate"]["pipeline_e2e_p95_ms"] or 0.0, 2) for sc in stable_scs],
                "Control P95 (ms)": [round(sc["aggregate"]["control_p95_ms"] or 0.0, 2) for sc in stable_scs],
            },
            y_label="ms",
        )
        write_bar_line_svg(
            fps_svg,
            "QA Streaming Lab — FPS Alvo vs FPS Recebido (Loopback)",
            labels,
            {
                "FPS Alvo": [float(sc["fps"]) for sc in stable_scs],
                "FPS Recebido": [round(sc["aggregate"]["fps_received_mean"] or 0.0, 2) for sc in stable_scs],
            },
            y_label="FPS",
        )

    md_path = report_dir / "RELATORIO_STREAMING_LAB.md"
    md_path.write_text(render_markdown_report(baseline), encoding="utf-8")

    return {
        "json": json_path,
        "sessions_dir": sessions_dir,
        "markdown": md_path,
        "quality_svg": quality_svg,
        "latency_svg": latency_svg,
        "fps_svg": fps_svg,
    }


def _fmt(val: Any, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "N/A"
    if isinstance(val, float):
        return f"{val:.{digits}f}{suffix}"
    return f"{val}{suffix}"


def _collect_nvenc_fallback_errors(scenarios: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract deduplicated runtime encoder errors recorded across scenarios/sessions."""
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for sc in scenarios:
        sc_id = str(sc.get("scenario_id") or "")
        candidates: list[dict[str, Any]] = []
        agg_errs = sc.get("aggregate", {}).get("nvenc_fallback_errors")
        if isinstance(agg_errs, list):
            candidates.extend(e for e in agg_errs if isinstance(e, dict))
        for sr in sc.get("sessions", []):
            if isinstance(sr, dict) and isinstance(sr.get("nvenc_fallback_error"), dict):
                candidates.append(sr["nvenc_fallback_error"])
        for err in candidates:
            exc_type = str(err.get("exception_type") or "").strip()
            msg = str(err.get("message") or "").strip()
            if not exc_type and not msg:
                continue
            key = (sc_id, exc_type, msg)
            if key in seen:
                continue
            seen.add(key)
            found.append(
                {
                    "scenario_id": sc_id,
                    "stage": err.get("stage"),
                    "exception_type": exc_type,
                    "message": msg,
                }
            )
    return found


def _render_nvenc_fallback_finding(scenarios: Sequence[dict[str, Any]]) -> str:
    """Render Section 1 NVENC fallback finding distinguishing runtime error evidence vs probable hypothesis."""
    captured = _collect_nvenc_fallback_errors(scenarios)
    qsv_amf_note = (
        "Observação adicional (somente leitura, sem alteração de produto): `video_encoder.py:132-135` "
        "também fixa `level='32'` para backends QSV/AMF quando `fps > 30`, com potencial limitação "
        "equivalente em 1080p60 (não testado neste host)."
    )
    if captured:
        parts = [
            f"`{e['scenario_id']}`: `{e['exception_type']}` ({e['message']})"
            if e["message"]
            else f"`{e['scenario_id']}`: `{e['exception_type']}`"
            for e in captured[:5]
        ]
        evidence_str = "; ".join(parts)
        return (
            "- **Achado no código de produto (somente leitura, sem alteração) com evidência de erro capturada em runtime:** "
            "em `agent/consoleagent/video_encoder.py:123-131`, `HardwareH264._open_hardware` fixa `level='3.2'` "
            "para `fps > 30` no NVENC sem considerar resolução (`_encode_frame`, linhas 141-151, captura "
            "`av.FFmpegError`/`ValueError` e ativa fallback silencioso para `libx264`). "
            f"Exceção/mensagem real registrada no JSON durante o fallback em runtime: {evidence_str}. "
            f"{qsv_amf_note} "
            "O laboratório registra essa falha explicitamente em `nvenc_fallback_detected=True` / `nvenc_fallback_error` "
            "e **reprova** o gate em vez de mascarar."
        )
    return (
        "- **Achado no código de produto (somente leitura, sem alteração) e hipótese provável para fallback em 1080p60:** "
        "em `agent/consoleagent/video_encoder.py:123-131`, `HardwareH264._open_hardware` fixa `level='3.2'` "
        "para `fps > 30` no NVENC sem considerar resolução (`_encode_frame`, linhas 141-151, captura "
        "`av.FFmpegError`/`ValueError` e ativa fallback silencioso para `libx264`). "
        "Como nenhuma exceção/mensagem de erro do encoder foi capturada em runtime no JSON desta execução, "
        "a causa exata do fallback em **1080p60** (ex.: rejeição de `level='3.2'` com `ArgumentError` pelo driver NVENC, "
        "já que 1080p60 exige nível H.264 >= 4.2) é tratada explicitamente como **hipótese/inferência provável**, "
        "sustentada pela correlação medida resolução x fallback (fallback em 1/3/5 sessões 1080p60 vs nenhum fallback "
        "em 720p60, enquanto o probe direto confirma `supports_1080p60_level42=True`) e pela leitura de "
        "`video_encoder.py:123-131`. "
        f"{qsv_amf_note} "
        "O laboratório registra o fallback explicitamente em `nvenc_fallback_detected=True` (e grava `nvenc_fallback_error` "
        "quando a exceção é capturada em runtime) e **reprova** o gate em vez de mascarar."
    )


def render_markdown_report(baseline: dict[str, Any]) -> str:
    """Render consolidated Markdown report separating QA loopback evidence from physical PS5 blocks."""
    env = baseline.get("environment", {})
    nvenc = baseline.get("nvenc_probe", {})
    scenarios = baseline.get("scenarios", [])
    blocked = baseline.get("physical_hardware_blocked", [])

    stable_scs = [sc for sc in scenarios if sc["network_profile"]["is_stable"]]
    impaired_scs = [sc for sc in scenarios if not sc["network_profile"]["is_stable"]]

    lines: list[str] = [
        "# Relatório Consolidado — QA Streaming Lab (Card #273)",
        "",
        f"**Data/Hora (UTC):** {baseline.get('generated_at_utc')}  ",
        f"**Host de QA:** {env.get('platform')} | CPU {env.get('cpu_logical_cores')} núcleos lógicos | "
        f"RAM {env.get('ram_total_gb')} GiB | GPU {env.get('gpu_name', 'N/A')}  ",
        f"**Stack real:** `aiortc` {env.get('aiortc_version')} + `PyAV` {env.get('av_version')} + "
        f"`consoleagent.video_encoder` + `consoleagent.media_telemetry` (`libvmaf`: {'disponível' if env.get('libvmaf_available') else 'indisponível'})  ",
        f"**Reutilização:** helpers de `tests/performance/helpers/{{safety,metrics,sys_monitor,charts}}.py` + código de produto apenas em leitura (`agent/consoleagent/{{video_encoder,media_telemetry,input_timing}}.py`); sem merge da branch `orca/qa-264-fps-bench` para manter diff limpo e livre de conflitos.",
        "",
        "> **AVISO OBRIGATÓRIO — Escopo de Loopback Isolado vs Hardware Físico:**  ",
        f"> {LOOPBACK_DISCLAIMER}",
        "",
        "## Artefatos Gerados",
        "- Baseline consolidado JSON: [streaming_lab_baseline.json](streaming_lab_baseline.json)",
        "- Relatórios detalhados por cenário/sessão: `tests/performance/reports/streaming_lab_sessions/*.json`",
        "- Gráficos SVG: [streaming_lab_quality.svg](streaming_lab_quality.svg) | [streaming_lab_latency.svg](streaming_lab_latency.svg) | [streaming_lab_fps.svg](streaming_lab_fps.svg)",
        "",
        "## 1. Verificação Real de Encoder (`h264_nvenc` vs `consoleagent/video_encoder.py`)",
        f"- **Probe direto do hardware `h264_nvenc`:** `available={nvenc.get('available')}`, "
        f"`supports_720p60={nvenc.get('supports_720p60')}`, `supports_1080p60_level42={nvenc.get('supports_1080p60_level42')}`.",
        _render_nvenc_fallback_finding(scenarios),
        "",
        "## 2. Matriz em Rede Estável (Loopback Isolado QA — 1, 3 e 5 Sessões)",
        "",
        "| Cenário | Encoder (Req -> Efetivo) | FPS Prod/Enc/Sent/Rx | Encode P50/P95/P99 (ms) | E2E Loopback P95 (ms) | Controle P95 (ms) | PSNR-Y (dB) | SSIM-Y | VMAF | Freezes >500ms | Perda (%) | CPU/RAM/GPU Méd (%) | Gate |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]

    for sc in stable_scs:
        a = sc["aggregate"]
        r = sc["resources"]
        reg = sc["regression"]
        enc_col = f"`{sc['requested_encoder']}` -> `{','.join(a['effective_encoders']) or 'N/A'}`"
        if a["nvenc_fallback_sessions"] > 0:
            enc_col += " **(FALLBACK)**"
        fps_col = (
            f"{_fmt(a['fps_produced_mean'], digits=1)} / {_fmt(a['fps_encoded_mean'], digits=1)} / "
            f"{_fmt(a['fps_sent_mean'], digits=1)} / {_fmt(a['fps_received_mean'], digits=1)}"
        )
        enc_lat = f"{_fmt(a['encode_p50_ms'])} / {_fmt(a['encode_p95_ms'])} / {_fmt(a['encode_p99_ms'])}"
        res_col = f"{_fmt(r.get('cpu_avg_pct'), digits=1)} / {_fmt(r.get('ram_avg_pct'), digits=1)} / {_fmt(r.get('gpu_util_avg_pct'), digits=1)}"
        status_badge = "**PASS**" if reg["passed"] else "**FAIL**"
        lines.append(
            f"| `{sc['scenario_id']}` | {enc_col} | {fps_col} | {enc_lat} | "
            f"{_fmt(a['pipeline_e2e_p95_ms'])} | {_fmt(a['control_p95_ms'])} | "
            f"{_fmt(a['psnr_y_mean_db'])} | {_fmt(a['ssim_y_mean'], digits=4)} | {_fmt(a['vmaf_mean'], digits=1)} | "
            f"{a['freezes_gt_500ms_total']} | {_fmt(a['effective_loss_pct'])} | {res_col} | {status_badge} |"
        )

    lines.extend(["", "### Falhas / Gargalos Reais Observados na Rede Estável"])
    any_fail = False
    for sc in stable_scs:
        if sc["regression"]["failures"]:
            any_fail = True
            lines.append(f"- **`{sc['scenario_id']}`:** " + "; ".join(sc["regression"]["failures"]))
    if not any_fail:
        lines.append("- Nenhuma violação nos cenários de rede estável executados.")

    lines.extend(
        [
            "",
            "## 3. Cenários com Simulação Isolada de Rede em QA (Perda, Jitter, RTT e Banda Variável)",
            "",
            "Separação explícita entre **qualidade da origem** (PSNR ideal 100 dB / SSIM 1,0 + baseline limpo), **perda adicional do pipeline/rede** (`ΔPSNR`, `ΔSSIM`, `ΔVMAF`) e **RTT de rede vs latência local de encode/pipeline**.",
            "",
            "| Cenário | Perfil de Rede QA | FPS Rx | Encode P95 (ms) | RTT Adic / RTCP (ms) | E2E Total P95 (ms) | Local excl. Rede P95 (ms) | PSNR-Y (dB) / Δ vs Limpo | SSIM-Y / Δ | VMAF / Δ | Freezes >500ms | Perda Efetiva (%) |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )

    for sc in impaired_scs:
        a = sc["aggregate"]
        np_cfg = sc["network_profile"]
        attr = sc["quality_attribution"].get("additional_loss_vs_clean_loopback") or {}
        net_desc = f"loss={np_cfg['packet_loss_pct']}%, jitter={np_cfg['jitter_ms']}ms, RTT+{np_cfg['added_rtt_ms']}ms"
        if np_cfg.get("bandwidth_schedule"):
            bw_str = "->".join(f"{int(s['kbps'])}" for s in np_cfg["bandwidth_schedule"])
            net_desc += f", bw={bw_str}kbps"
        elif np_cfg.get("bandwidth_kbps"):
            net_desc += f", bw={int(np_cfg['bandwidth_kbps'])}kbps"

        d_psnr = attr.get("delta_psnr_db")
        d_ssim = attr.get("delta_ssim")
        d_vmaf = attr.get("delta_vmaf")
        psnr_col = f"{_fmt(a['psnr_y_mean_db'])} / {('+' if d_psnr and d_psnr < 0 else '-') + _fmt(abs(d_psnr)) if d_psnr is not None else 'N/A'}"
        ssim_col = f"{_fmt(a['ssim_y_mean'], digits=4)} / {('+' if d_ssim and d_ssim < 0 else '-') + _fmt(abs(d_ssim), digits=4) if d_ssim is not None else 'N/A'}"
        vmaf_col = f"{_fmt(a['vmaf_mean'], digits=1)} / {('+' if d_vmaf and d_vmaf < 0 else '-') + _fmt(abs(d_vmaf), digits=1) if d_vmaf is not None else 'N/A'}"
        rtt_col = f"{_fmt(np_cfg['added_rtt_ms'], digits=0)} / {_fmt(a['network_rtcp_rtt_ms'], digits=1)}"

        lines.append(
            f"| `{sc['scenario_id']}` | {net_desc} | {_fmt(a['fps_received_mean'], digits=1)} | "
            f"{_fmt(a['encode_p95_ms'])} | {rtt_col} | {_fmt(a['pipeline_e2e_p95_ms'])} | "
            f"{_fmt(a['pipeline_local_p95_ms'])} | {psnr_col} | {ssim_col} | {vmaf_col} | "
            f"{a['freezes_gt_500ms_total']} | {_fmt(a['effective_loss_pct'])} |"
        )

    lines.extend(
        [
            "",
            "## 4. Resumo por Sessão (Detalhamento Individual)",
            "",
            "| Cenário | Sessão | Encoder Efetivo | FPS Rx | Alinhamento (%) | Encode P95 (ms) | E2E P95 (ms) | Pacing P95 (ms) | PSNR-Y (dB) | SSIM-Y | VMAF | Freezes | Fila Máx |",
            "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )

    for sc in scenarios:
        for sr in sc.get("sessions", []):
            lines.append(
                f"| `{sc['scenario_id']}` | #{sr['session_idx'] + 1} | `{sr['effective_encoder']}` | "
                f"{_fmt(sr['fps']['received'], digits=1)} | {_fmt(sr['frames']['aligned_ratio'] * 100.0, digits=1)} | "
                f"{_fmt(sr['latency']['encode_ms']['p95'])} | {_fmt(sr['latency']['pipeline_e2e_loopback_ms']['p95'])} | "
                f"{_fmt(sr['pacing']['intervals_ms']['p95'])} | {_fmt(sr['quality']['psnr_y_db']['mean'])} | "
                f"{_fmt(sr['quality']['ssim_y']['mean'], digits=4)} | {_fmt(sr['quality']['vmaf']['mean'], digits=1)} | "
                f"{sr['freezes']['count']} | {sr['queues']['depth_max']} |"
            )

    lines.extend(
        [
            "",
            "## 5. Cenários Dependentes de Hardware Físico / Bancada PS5 (NÃO Aprovados por Mock)",
            "",
            "| ID | Cenário | Status | Aprovado por Mock? | Motivo |",
            "|---|---|---|---|---|",
        ]
    )
    for item in blocked:
        lines.append(
            f"| `{item['id']}` | {item['scenario']} | **{item['status']}** | Não | {item['reason']} |"
        )

    lines.extend(
        [
            "",
            "## 6. Critérios de Regressão Utilizados (Rede Estável)",
            "- Zero freezes > 500 ms (`freezes_gt_500ms == 0`)",
            "- Latência de controle DataChannel P95 < 5,0 ms",
            "- Latência de encode NVENC @ 60 FPS P95 < 12,0 ms (e < orçamento por quadro nos demais perfis)",
            "- Perda de pacotes < 0,5%",
            "- Recursos críticos sustentados (CPU, RAM, GPU) < 80%",
            "- Qualidade visual mínima: PSNR-Y >= 28,0 dB, SSIM-Y >= 0,85, alinhamento temporal >= 90%",
            "- Proibido fallback silencioso de `h264_nvenc` para `libx264`",
            "",
            "## 7. Como Reproduzir",
            "```powershell",
            '$env:PERF_QA_OPT_IN="1"',
            '$env:PERF_STREAMING_LAB_MAX_SESSIONS="5"',
            '$env:PYTHONPATH="tests/performance"',
            "E:\\LocadoraOnline\\_envs\\agent-win313\\Scripts\\python.exe -m streaming_lab --baseline",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


async def run_default_baseline(
    *,
    duration_s: float = 5.0,
    warmup_s: float = 1.5,
    cooldown_s: float = 0.8,
    report_dir: Path = DEFAULT_REPORT_DIR,
    compute_vmaf: bool = True,
) -> dict[str, Any]:
    """Run the repeatable Card #273 Streaming Lab baseline matrix (1/3/5 sessions, 720p30/720p60/1080p60 + QA network sim)."""
    assert_perf_opt_in()
    host_guard = assert_host_ready_for_streaming_lab()
    nvenc_probe = probe_nvenc_support()
    has_nvenc = bool(nvenc_probe.get("available"))
    profiles = builtin_network_profiles()
    scene_cache: dict[tuple[int, int], StreamingSceneGenerator] = {}

    primary_enc = "nvenc" if has_nvenc else "libx264"

    # Full reproducible matrix:
    # - 720p30 (1, 3, 5 sessions) on primary encoder + 1s CPU libx264 comparison
    # - 720p60 (1, 3, 5 sessions) on primary encoder + 1s CPU libx264 comparison
    # - 1080p60 (1, 3, 5 sessions) on primary encoder (captures real NVENC fallback on product code!) + 1s libx264
    # - Isolated QA network impairments on 720p60 (1s loss_jitter, 1s variable_bw, 3s loss_jitter)
    plan: list[tuple[str, int, str, NetworkProfile]] = [
        ("720p30", 1, primary_enc, profiles["stable"]),
        ("720p30", 3, primary_enc, profiles["stable"]),
        ("720p30", 5, primary_enc, profiles["stable"]),
        ("720p60", 1, primary_enc, profiles["stable"]),
        ("720p60", 3, primary_enc, profiles["stable"]),
        ("720p60", 5, primary_enc, profiles["stable"]),
        ("1080p60", 1, primary_enc, profiles["stable"]),
        ("1080p60", 3, primary_enc, profiles["stable"]),
        ("1080p60", 5, primary_enc, profiles["stable"]),
    ]
    if has_nvenc:
        # Include libx264 software reference points for direct CPU vs NVENC comparison
        plan.extend(
            [
                ("720p30", 1, "libx264", profiles["stable"]),
                ("720p60", 1, "libx264", profiles["stable"]),
                ("720p60", 5, "libx264", profiles["stable"]),
                ("1080p60", 1, "libx264", profiles["stable"]),
            ]
        )
    # Isolated QA network impairment scenarios
    plan.extend(
        [
            ("720p60", 1, primary_enc, profiles["loss_jitter"]),
            ("720p60", 1, primary_enc, profiles["variable_bw"]),
            ("720p60", 3, primary_enc, profiles["loss_jitter"]),
        ]
    )

    clean_baselines: dict[tuple[str, str], dict[str, float | None]] = {}
    scenario_results: list[dict[str, Any]] = []

    for idx, (prof, sess_n, enc, net_prof) in enumerate(plan, start=1):
        print(
            f"[{idx}/{len(plan)}] Executando {prof} | {enc} | {sess_n} sessoes | rede={net_prof.name} ...",
            flush=True,
        )
        ref_clean = clean_baselines.get((prof, enc))
        sc_res = await run_scenario(
            profile_name=prof,
            sessions_count=sess_n,
            encoder_mode=enc,
            network_profile=net_prof,
            duration_s=duration_s,
            warmup_s=warmup_s,
            cooldown_s=cooldown_s,
            compute_vmaf=compute_vmaf,
            scene_cache=scene_cache,
            clean_baseline_quality=ref_clean,
        )
        scenario_results.append(sc_res)
        if sess_n == 1 and net_prof.is_stable:
            clean_baselines[(prof, enc)] = {
                "psnr_y_mean_db": sc_res["aggregate"]["psnr_y_mean_db"],
                "ssim_y_mean": sc_res["aggregate"]["ssim_y_mean"],
                "vmaf_mean": sc_res["aggregate"]["vmaf_mean"],
            }
        a = sc_res["aggregate"]
        print(
            f"    -> rx_fps={a['fps_received_mean']} | enc_p95={a['encode_p95_ms']}ms | "
            f"e2e_p95={a['pipeline_e2e_p95_ms']}ms | ctrl_p95={a['control_p95_ms']}ms | "
            f"PSNR={a['psnr_y_mean_db']}dB | SSIM={a['ssim_y_mean']} | VMAF={a['vmaf_mean']} | "
            f"freezes={a['freezes_gt_500ms_total']} | gate={sc_res['regression']['status']}",
            flush=True,
        )

    import aiortc

    vm = psutil.virtual_memory()
    gpu_info = nvenc_probe.get("gpu") or {}
    baseline = {
        "schema_version": "streaming_lab_v1",
        "card": "#273",
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "disclaimer": LOOPBACK_DISCLAIMER,
        "environment": {
            "platform": f"{platform.system()} {platform.release()}",
            "python_version": platform.python_version(),
            "aiortc_version": aiortc.__version__,
            "av_version": av.__version__,
            "numpy_version": np.__version__,
            "cpu_logical_cores": os.cpu_count(),
            "ram_total_gb": round(vm.total / (1024**3), 2),
            "gpu_name": probe_gpu_name(),
            "vram_total_mib": gpu_info.get("vram_total_mib"),
            "libvmaf_available": is_libvmaf_available(),
        },
        "nvenc_probe": nvenc_probe,
        "preload_host_guard": host_guard,
        "thresholds": RegressionThresholds().to_dict(),
        "scenarios": scenario_results,
        "physical_hardware_blocked": physical_hardware_blocked_scenarios(),
    }

    paths = write_lab_reports(baseline, report_dir=report_dir)
    print(f"Relatorios gravados em: {paths['markdown']} e {paths['json']}", flush=True)
    return baseline


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="QA Streaming Lab — Loopback Visual Quality & Latency Harness (Card #273)")
    p.add_argument("--baseline", action="store_true", help="Executa a matriz baseline completa (1/3/5 sessoes, 720p30/720p60/1080p60 + rede simulada).")
    p.add_argument("--profile", choices=sorted(SUPPORTED_PROFILES), default="720p60")
    p.add_argument("--sessions", type=int, default=1)
    p.add_argument("--encoder", default="nvenc", help="libx264 ou nvenc")
    p.add_argument("--network", choices=["stable", "loss_jitter", "variable_bw", "custom"], default="stable")
    p.add_argument("--loss-pct", type=float, default=0.0)
    p.add_argument("--jitter-ms", type=float, default=0.0)
    p.add_argument("--rtt-ms", type=float, default=0.0)
    p.add_argument("--bw-kbps", type=float, default=None)
    p.add_argument("--duration", type=float, default=5.0)
    p.add_argument("--warmup", type=float, default=1.5)
    p.add_argument("--cooldown", type=float, default=0.8)
    p.add_argument("--bitrate-kbps", type=int, default=None)
    p.add_argument("--no-vmaf", action="store_true", help="Pula calculo VMAF (mantem PSNR e SSIM).")
    p.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        if args.baseline:
            res = asyncio.run(
                run_default_baseline(
                    duration_s=args.duration,
                    warmup_s=args.warmup,
                    cooldown_s=args.cooldown,
                    report_dir=args.report_dir,
                    compute_vmaf=not args.no_vmaf,
                )
            )
            failed = [sc["scenario_id"] for sc in res["scenarios"] if not sc["regression"]["passed"]]
            return EXIT_THRESHOLD_FAILED if failed else EXIT_PASSED

        profiles = builtin_network_profiles()
        if args.network == "custom":
            net_prof = NetworkProfile(
                name="custom",
                packet_loss_pct=args.loss_pct,
                jitter_ms=args.jitter_ms,
                added_rtt_ms=args.rtt_ms,
                bandwidth_kbps=args.bw_kbps,
            )
        else:
            net_prof = profiles[args.network]

        sc = asyncio.run(
            run_scenario(
                profile_name=args.profile,
                sessions_count=args.sessions,
                encoder_mode=args.encoder,
                network_profile=net_prof,
                duration_s=args.duration,
                warmup_s=args.warmup,
                cooldown_s=args.cooldown,
                bitrate_kbps=args.bitrate_kbps,
                compute_vmaf=not args.no_vmaf,
            )
        )
        print(json.dumps(sc["aggregate"], indent=2, ensure_ascii=False))
        return EXIT_PASSED if sc["regression"]["passed"] else EXIT_THRESHOLD_FAILED
    except SafetyError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_SAFETY_BLOCKED


if __name__ == "__main__":
    raise SystemExit(main())
