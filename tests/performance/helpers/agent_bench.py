"""Core methodology, pacing, telemetry, and verification helpers for ConsoleAgent video benchmarks.

Design principles (Card #264):
- Strict monotonic slot pacing with zero catch-up bursts: produced FPS never exceeds target FPS.
- Exact per-stage frame accounting: produced, encoded, sent, received, and explicit drops (pacer/queue/encoder/rx).
- Clear separation between per-frame encode latency (vs 33.33ms / 16.67ms budget) and pipeline throughput (FPS / Mbps).
- Deterministic procedural gameplay frame pool with realistic spatial & temporal entropy (not flat synthetic boxes).
- Fail-closed NVENC verification: probes real `h264_nvenc` and explicitly detects silent fallback to `libx264`.
- Warm-up isolation, inter-level cleanup/cooldown with GC, and multi-repetition statistical aggregation.
"""
from __future__ import annotations

import asyncio
import math
import os
import shutil
import statistics
import time
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Awaitable, Callable, Iterable

import psutil

from helpers.metrics import percentile
from helpers.safety import SafetyError
from helpers.sys_monitor import sample_nvidia_smi

DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720
DEFAULT_QUEUE_MAXSIZE = 2
ABSOLUTE_MAX_AGENT_SESSIONS = 12
ABSOLUTE_MAX_REPEATS = 10
RECOMMENDED_MIN_REPEATS = 5
ABSOLUTE_MAX_FPS = 120
ABSOLUTE_MIN_BITRATE_KBPS = 500
ABSOLUTE_MAX_BITRATE_KBPS = 50_000
PHYSICAL_PS5_DISCLAIMER = (
    "Benchmark simulado em loopback local aiortc (ICE local sem STUN externo) com quadros procedurais "
    "de gameplay; NÃO comprova capacidade física de consoles PS5 reais, Chiaki ou captura HDMI."
)


def frame_budget_ms(fps: int) -> float:
    """Return per-frame time budget in milliseconds (33.33ms @ 30 FPS, 16.67ms @ 60 FPS)."""
    if isinstance(fps, bool) or not isinstance(fps, int) or fps <= 0:
        raise ValueError(f"FPS inválido para cálculo de orçamento: {fps!r}")
    return round(1000.0 / float(fps), 2)


def normalize_hardware(hardware: str | None) -> str:
    """Normalize encoder mode to 'libx264' or 'nvenc' (fail-closed on unknown values)."""
    if hardware is None:
        return "libx264"
    val = str(hardware).strip().lower()
    if val in ("", "none", "cpu", "software", "libx264", "libx264-cpu", "x264"):
        return "libx264"
    if val in ("nvenc", "h264_nvenc", "gpu", "nvidia"):
        return "nvenc"
    raise SafetyError(
        f"[BLOQUEADO POR SEGURANÇA] Modo de encoder inválido: {hardware!r}. Use 'libx264' ou 'nvenc'."
    )


def hardware_arg_for_encoder(mode: str) -> str | None:
    """Map normalized mode ('libx264' | 'nvenc') to consoleagent.video_encoder.encoder_for hardware arg."""
    norm = normalize_hardware(mode)
    return "nvenc" if norm == "nvenc" else None


@dataclass(frozen=True)
class GameplayContentProfile:
    """Verifiable spatial and temporal characteristics of the procedural gameplay sequence."""

    profile_name: str
    seed: int
    width: int
    height: int
    pool_size: int
    luma_mean: float
    luma_std: float
    temporal_mad_mean: float
    temporal_mad_max: float
    scene_cut_indices: list[int]
    generation_time_s: float
    pool_ram_mb: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_name": self.profile_name,
            "seed": self.seed,
            "width": self.width,
            "height": self.height,
            "pool_size": self.pool_size,
            "luma_mean": self.luma_mean,
            "luma_std": self.luma_std,
            "temporal_mad_mean": self.temporal_mad_mean,
            "temporal_mad_max": self.temporal_mad_max,
            "scene_cut_indices": list(self.scene_cut_indices),
            "generation_time_s": self.generation_time_s,
            "pool_ram_mb": self.pool_ram_mb,
        }


class GameplayFramePool:
    """Deterministic pre-rendered YUV420p gameplay sequence with realistic motion and entropy.

    Pre-rendering into compact Y/U/V byte planes eliminates numpy/swscale CPU bottlenecks inside
    the timed benchmark loop while preserving real H.264 inter-frame motion estimation, texture
    entropy, animated HUD changes, and periodic scene cuts.
    """

    def __init__(
        self,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        pool_size: int = 90,
        seed: int = 264,
    ) -> None:
        import av
        import numpy as np

        if width <= 0 or height <= 0 or width % 2 != 0 or height % 2 != 0:
            raise ValueError(f"Resolução deve ser par e positiva: {width}x{height}")
        if pool_size < 4:
            raise ValueError(f"pool_size deve ser >= 4: {pool_size}")

        t0 = time.perf_counter()
        self.width = width
        self.height = height
        self.pool_size = pool_size
        self.seed = seed

        rng = np.random.default_rng(seed)
        pad_x = max(256, width // 2)
        pad_y = max(128, height // 3)
        world_w = width + pad_x
        world_h = height + pad_y

        # Multi-frequency textured game world (coarse blocks + fine grain + sharp edges/grid)
        block = 8
        coarse = rng.integers(
            20,
            235,
            (math.ceil(world_h / block), math.ceil(world_w / block), 3),
            dtype=np.uint8,
        )
        world = np.repeat(np.repeat(coarse, block, axis=0), block, axis=1)[:world_h, :world_w]
        fine = rng.integers(-28, 29, (world_h, world_w, 3), dtype=np.int16)
        world = np.clip(world.astype(np.int16) + fine, 0, 255).astype(np.uint8)

        # Sharp architectural grid & horizon band to exercise macroblock edge coding
        world[::32, :, :] = np.clip(world[::32, :, :].astype(np.int16) + 50, 0, 255).astype(np.uint8)
        world[:, ::32, :] = np.clip(world[:, ::32, :].astype(np.int16) - 45, 0, 255).astype(np.uint8)

        # Pre-generate high-detail foreground sprite textures
        sprites = [
            rng.integers(30, 250, (72, 112, 3), dtype=np.uint8)
            for _ in range(5)
        ]

        scene_cut_indices = sorted({0, pool_size // 2})
        self._planes: list[tuple[bytes, bytes, bytes]] = []
        luma_means: list[float] = []
        luma_stds: list[float] = []
        temporal_mads: list[float] = []
        prev_y: Any = None
        total_bytes = 0

        for idx in range(pool_size):
            # Continuous camera pan + subtle sinusoidal vertical sway
            ox = (idx * 11) % pad_x
            oy = int((pad_y // 2) + (pad_y * 0.42) * math.sin(idx * 0.14)) % pad_y
            rgb = world[oy : oy + height, ox : ox + width].copy()

            # Scene cut at midpoint simulates camera switch / flash / explosion
            if idx == pool_size // 2:
                rgb = (255 - rgb).astype(np.uint8)

            # Moving foreground gameplay entities
            for s_idx, spr in enumerate(sprites):
                sh, sw = spr.shape[0], spr.shape[1]
                if sh >= height or sw >= width:
                    continue
                ex = (idx * (13 + s_idx * 7) + s_idx * 197) % (width - sw)
                ey = (idx * (5 + s_idx * 4) + s_idx * 113) % (height - sh)
                rgb[ey : ey + sh, ex : ex + sw] = spr

            # Animated HUD strip at bottom-left (health/speed bar + pulsing radar)
            hud_h = max(12, height // 24)
            hud_w = max(48, width // 4)
            bar_fill = int(((idx % 30) / 30.0) * (hud_w - 8)) + 4
            rgb[height - hud_h - 8 : height - 8, 12 : 12 + hud_w] = (24, 28, 36)
            rgb[height - hud_h - 4 : height - 12, 16 : 16 + bar_fill] = (40, 210, 120)

            # Subtle deterministic per-frame shimmer on a small patch so static residuals never collapse
            patch_x = (idx * 37) % max(1, width - 64)
            patch_y = (idx * 29) % max(1, height - 64)
            shimmer = rng.integers(0, 256, (min(64, height), min(64, width), 3), dtype=np.uint8)
            rgb[patch_y : patch_y + shimmer.shape[0], patch_x : patch_x + shimmer.shape[1]] = shimmer

            vf = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format="yuv420p")
            y_plane = np.frombuffer(vf.planes[0], dtype=np.uint8).reshape(height, vf.planes[0].line_size)[:, :width]
            luma_means.append(float(y_plane.mean()))
            luma_stds.append(float(y_plane.std()))
            if prev_y is not None:
                diff = np.abs(y_plane.astype(np.int16) - prev_y.astype(np.int16))
                temporal_mads.append(float(diff.mean()))
            prev_y = y_plane.copy()

            planes_tuple = (bytes(vf.planes[0]), bytes(vf.planes[1]), bytes(vf.planes[2]))
            total_bytes += sum(len(p) for p in planes_tuple)
            self._planes.append(planes_tuple)

        gen_s = time.perf_counter() - t0
        self.profile = GameplayContentProfile(
            profile_name=f"procedural_gameplay_{width}x{height}",
            seed=seed,
            width=width,
            height=height,
            pool_size=pool_size,
            luma_mean=round(statistics.mean(luma_means), 2),
            luma_std=round(statistics.mean(luma_stds), 2),
            temporal_mad_mean=round(statistics.mean(temporal_mads), 2) if temporal_mads else 0.0,
            temporal_mad_max=round(max(temporal_mads), 2) if temporal_mads else 0.0,
            scene_cut_indices=scene_cut_indices,
            generation_time_s=round(gen_s, 3),
            pool_ram_mb=round(total_bytes / (1024.0 * 1024.0), 2),
        )

    def build_video_frame(
        self,
        frame_idx: int,
        pts: int,
        time_base: Fraction,
        *,
        session_offset: int = 0,
    ) -> Any:
        import av

        planes = self._planes[(frame_idx + session_offset) % self.pool_size]
        frame = av.VideoFrame(self.width, self.height, "yuv420p")
        for dst, src in zip(frame.planes, planes):
            dst.update(src)
        frame.pts = pts
        frame.time_base = time_base
        return frame


@dataclass
class PacerResult:
    """Summary returned by StrictFramePacer.run_window."""

    fps: int
    configured_duration_s: float
    effective_duration_s: float
    target_slots: int
    frames_emitted: int
    frames_dropped_pacer: int
    start_ts: float
    end_ts: float

    @property
    def produced_fps(self) -> float:
        return round(self.frames_emitted / max(self.effective_duration_s, 1e-6), 2)


class StrictFramePacer:
    """Monotonic slot-based frame pacer that NEVER emits catch-up bursts above target FPS.

    Slots are anchored at `start_ts + slot_idx / fps` for `slot_idx in [0, target_slots - 1]`.
    If execution stalls past a full frame interval, missed slots are explicitly counted as
    `frames_dropped_pacer` and skipped instead of bursting back-to-back frames. The window
    always waits until `start_ts + configured_duration_s` before closing, guaranteeing that
    `frames_emitted / effective_duration_s <= fps`.
    """

    def __init__(
        self,
        fps: int,
        *,
        clock: Callable[[], float] = time.perf_counter,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if isinstance(fps, bool) or not isinstance(fps, int) or fps <= 0:
            raise ValueError(f"FPS inválido para pacer: {fps!r}")
        self.fps = fps
        self.interval_s = 1.0 / float(fps)
        self._clock = clock
        self._sleeper = sleeper

    async def run_window(
        self,
        duration_s: float,
        on_slot: Callable[[int, float], Awaitable[None] | None],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> PacerResult:
        if duration_s <= 0:
            now = self._clock()
            return PacerResult(
                fps=self.fps,
                configured_duration_s=duration_s,
                effective_duration_s=0.0,
                target_slots=0,
                frames_emitted=0,
                frames_dropped_pacer=0,
                start_ts=now,
                end_ts=now,
            )

        target_slots = max(1, int(math.floor(duration_s * self.fps + 1e-9)))
        start_ts = self._clock()
        window_end = start_ts + (target_slots * self.interval_s)
        slot_idx = 0
        emitted = 0
        dropped_pacer = 0

        while slot_idx < target_slots:
            if stop_event is not None and stop_event.is_set():
                break

            deadline = start_ts + (slot_idx * self.interval_s)
            now = self._clock()
            if deadline > now:
                await self._sleeper(deadline - now)
                if stop_event is not None and stop_event.is_set():
                    break
                now = self._clock()

            # If we woke up past the next slot boundary, skip missed slots rather than bursting.
            late_s = now - deadline
            if late_s >= self.interval_s:
                missed = int(late_s // self.interval_s)
                if slot_idx + missed >= target_slots:
                    dropped_pacer += target_slots - slot_idx
                    slot_idx = target_slots
                    break
                dropped_pacer += missed
                slot_idx += missed

            if now >= window_end:
                dropped_pacer += target_slots - slot_idx
                slot_idx = target_slots
                break

            maybe_coro = on_slot(slot_idx, now)
            if asyncio.iscoroutine(maybe_coro):
                await maybe_coro
            emitted += 1
            slot_idx += 1

        # Wait until full nominal window boundary so denominator reflects real slot span.
        if stop_event is None or not stop_event.is_set():
            rem = window_end - self._clock()
            if rem > 0:
                await self._sleeper(rem)

        end_ts = self._clock()
        effective = max(end_ts - start_ts, 1e-6)
        return PacerResult(
            fps=self.fps,
            configured_duration_s=round(duration_s, 4),
            effective_duration_s=round(effective, 4),
            target_slots=target_slots,
            frames_emitted=emitted,
            frames_dropped_pacer=dropped_pacer,
            start_ts=start_ts,
            end_ts=end_ts,
        )


@dataclass
class QueuedFrame:
    """Frame envelope flowing from the paced producer into the bounded WebRTC track queue."""

    frame: Any
    pts: int
    phase: str  # "warmup" | "measure" | "drain"
    produced_at: float
    seq: int


class BoundedFrameQueue:
    """Latest-wins bounded queue with explicit drop and queue-wait instrumentation."""

    def __init__(self, maxsize: int = DEFAULT_QUEUE_MAXSIZE) -> None:
        if isinstance(maxsize, bool) or not isinstance(maxsize, int) or maxsize < 1:
            raise ValueError(f"maxsize inválido: {maxsize!r}")
        self.maxsize = maxsize
        self._queue: asyncio.Queue[QueuedFrame | None] = asyncio.Queue(maxsize=maxsize)
        self._closed = False
        self.drops_total = 0
        self.drops_measure = 0
        self.depth_max_measure = 0
        self.depth_samples_measure: list[int] = []
        self.wait_ms_measure: list[float] = []

    def qsize(self) -> int:
        return self._queue.qsize()

    def put_frame(self, item: QueuedFrame) -> QueuedFrame | None:
        """Insert frame; if full, drop oldest frame (latest-wins) and return it."""
        if self._closed:
            return item
        dropped: QueuedFrame | None = None
        if self._queue.full():
            try:
                old = self._queue.get_nowait()
                if old is not None:
                    dropped = old
                    self.drops_total += 1
                    if old.phase == "measure":
                        self.drops_measure += 1
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self.drops_total += 1
            if item.phase == "measure":
                self.drops_measure += 1
            return item

        depth = self._queue.qsize()
        if item.phase == "measure":
            self.depth_samples_measure.append(depth)
            if depth > self.depth_max_measure:
                self.depth_max_measure = depth
        return dropped

    async def get_frame(self, *, clock: Callable[[], float] = time.perf_counter) -> QueuedFrame | None:
        item = await self._queue.get()
        if item is None:
            return None
        if item.phase == "measure":
            wait_ms = max(0.0, (clock() - item.produced_at) * 1000.0)
            self.wait_ms_measure.append(wait_ms)
        return item

    def close(self) -> int:
        """Drain remaining frames and unblock any waiting consumer with a None sentinel."""
        self._closed = True
        drained = 0
        while True:
            try:
                it = self._queue.get_nowait()
                if it is not None:
                    drained += 1
            except asyncio.QueueEmpty:
                break
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        return drained


def probe_nvenc_availability(
    *,
    encoder_for_fn: Callable[..., Any],
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = 30,
    bitrate_kbps: int = 4000,
) -> dict[str, Any]:
    """Verify whether real `h264_nvenc` can actually open and encode a frame (never simulates success)."""
    try:
        import av
        import numpy as np
        from aiortc.rtcrtpparameters import RTCRtpCodecParameters
    except ImportError as exc:
        return {
            "available": False,
            "status": "BLOCKED_UNAVAILABLE",
            "codec_name": None,
            "reason": f"Dependência ausente para probe NVENC: {type(exc).__name__}: {exc}",
        }

    if "h264_nvenc" not in av.codecs_available:
        return {
            "available": False,
            "status": "BLOCKED_UNAVAILABLE",
            "codec_name": None,
            "reason": "Codec 'h264_nvenc' ausente em av.codecs_available.",
        }

    codec = RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000)
    enc = None
    try:
        enc = encoder_for_fn(
            codec,
            bitrate_kbps,
            preset="veryfast",
            hardware="nvenc",
            limit_bitrate=True,
            frame_rate_source=lambda: fps,
        )
        if hasattr(enc, "target_bitrate"):
            enc.target_bitrate = int(bitrate_kbps) * 1000
        rng = np.random.default_rng(1)
        arr = rng.integers(20, 220, (height, width, 3), dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(arr, format="rgb24").reformat(format="yuv420p")
        frame.pts = 0
        frame.time_base = Fraction(1, 90000)
        payloads, _ = enc.encode(frame, True)
        actual_codec = getattr(getattr(enc, "codec", None), "name", None)
        effective_hw = getattr(enc, "hardware", None)
        if actual_codec != "h264_nvenc" or effective_hw != "nvenc" or not payloads:
            return {
                "available": False,
                "status": "BLOCKED_UNAVAILABLE",
                "codec_name": actual_codec,
                "reason": (
                    f"NVENC não abriu efetivamente (codec={actual_codec!r}, hardware={effective_hw!r}, "
                    f"payloads={len(payloads)}): fallback silencioso para software detectado."
                ),
            }
        return {
            "available": True,
            "status": "AVAILABLE",
            "codec_name": actual_codec,
            "framerate_configured": str(getattr(getattr(enc, "codec", None), "framerate", fps)),
            "reason": None,
        }
    except Exception as exc:
        return {
            "available": False,
            "status": "BLOCKED_UNAVAILABLE",
            "codec_name": None,
            "reason": f"Falha ao inicializar h264_nvenc: {type(exc).__name__}: {exc}",
        }
    finally:
        if enc is not None and hasattr(enc, "reset"):
            try:
                enc.reset()
            except Exception:
                pass


@dataclass
class SessionCounters:
    """Raw measured counters and samples for one simulated session."""

    session_idx: int
    hardware_requested: str
    target_fps: int
    bitrate_kbps_requested: int
    queue_maxsize: int
    warmup_s: float
    configured_duration_s: float
    effective_duration_s: float = 0.0

    # Warm-up verification counters (excluded from measured metrics)
    warmup_frames_produced: int = 0
    warmup_frames_encoded: int = 0
    warmup_frames_sent: int = 0
    warmup_frames_received: int = 0

    # Measured pipeline counters
    frames_produced: int = 0
    frames_encoded: int = 0
    frames_sent: int = 0
    frames_received: int = 0

    # Explicit drops by stage
    frames_dropped_pacer: int = 0
    frames_dropped_queue: int = 0
    frames_dropped_encoder: int = 0

    # Bytes & packets during measurement
    bytes_encoded: int = 0
    bytes_sent: int = 0
    rtp_packets_sent: int = 0

    # Latency samples (ms) — strictly separate from throughput!
    encode_latencies_ms: list[float] = field(default_factory=list)
    queue_wait_ms: list[float] = field(default_factory=list)
    queue_depth_samples: list[int] = field(default_factory=list)
    queue_depth_max: int = 0
    e2e_frame_latencies_ms: list[float] = field(default_factory=list)
    control_latencies_ms: list[float] = field(default_factory=list)

    # Codec audit
    codecs_seen: list[str] = field(default_factory=list)
    encoder_framerate_configured: float | None = None
    encoder_bitrate_configured_kbps: int | None = None
    nvenc_fallback_to_software: bool = False
    rx_match_mode: str = "exact_pts"


def summarize_session(c: SessionCounters) -> dict[str, Any]:
    """Build structured, verifiable per-session metrics separating latency and throughput."""
    eff_s = max(float(c.effective_duration_s), 1e-6)
    budget_ms = frame_budget_ms(c.target_fps)

    # Preserve raw frames_received (never clamp to frames_sent) so rx > sent anomalies surface to the validator.
    frames_received = c.frames_received
    frames_dropped_rx = max(0, c.frames_sent - frames_received)
    total_drops = (
        c.frames_dropped_pacer
        + c.frames_dropped_queue
        + c.frames_dropped_encoder
        + frames_dropped_rx
    )

    enc_sorted = sorted(c.encode_latencies_ms)
    over_budget = sum(1 for x in enc_sorted if x > budget_ms)
    over_budget_pct = round((over_budget / len(enc_sorted) * 100.0) if enc_sorted else 0.0, 2)

    q_wait_sorted = sorted(c.queue_wait_ms)
    e2e_sorted = sorted(c.e2e_frame_latencies_ms)
    ctrl_sorted = sorted(c.control_latencies_ms)

    produced_fps = round(c.frames_produced / eff_s, 2)
    encoded_fps = round(c.frames_encoded / eff_s, 2)
    sent_fps = round(c.frames_sent / eff_s, 2)
    received_fps = round(frames_received / eff_s, 2)

    encoded_mbps = round((c.bytes_encoded * 8.0) / eff_s / 1_000_000.0, 3)
    sent_mbps = round((c.bytes_sent * 8.0) / eff_s / 1_000_000.0, 3)

    unique_codecs = list(dict.fromkeys(c.codecs_seen))
    primary_codec = unique_codecs[-1] if unique_codecs else "unknown"
    nvenc_effective = (
        c.hardware_requested == "nvenc"
        and primary_codec == "h264_nvenc"
        and not c.nvenc_fallback_to_software
    )

    return {
        "session_idx": c.session_idx,
        "hardware_requested": c.hardware_requested,
        "codec_used": primary_codec,
        "codecs_seen": unique_codecs,
        "nvenc_effective": nvenc_effective,
        "nvenc_fallback_to_software": bool(c.nvenc_fallback_to_software),
        "encoder_framerate_configured": c.encoder_framerate_configured,
        "encoder_bitrate_configured_kbps": c.encoder_bitrate_configured_kbps,
        "target_fps": c.target_fps,
        "frame_budget_ms": budget_ms,
        "warmup_s": round(c.warmup_s, 3),
        "configured_duration_s": round(c.configured_duration_s, 3),
        "effective_duration_s": round(eff_s, 4),
        "warmup_frames": {
            "produced": c.warmup_frames_produced,
            "encoded": c.warmup_frames_encoded,
            "sent": c.warmup_frames_sent,
            "received": c.warmup_frames_received,
        },
        "frames": {
            "produced": c.frames_produced,
            "encoded": c.frames_encoded,
            "sent": c.frames_sent,
            "received": frames_received,
        },
        "drops": {
            "pacer": c.frames_dropped_pacer,
            "queue": c.frames_dropped_queue,
            "encoder": c.frames_dropped_encoder,
            "transport_or_rx": frames_dropped_rx,
            "total": total_drops,
        },
        "queue": {
            "maxsize": c.queue_maxsize,
            "depth_avg": round(statistics.mean(c.queue_depth_samples), 2) if c.queue_depth_samples else 0.0,
            "depth_max": c.queue_depth_max,
            "wait_p50_ms": percentile(q_wait_sorted, 50),
            "wait_p95_ms": percentile(q_wait_sorted, 95),
            "wait_max_ms": round(q_wait_sorted[-1], 2) if q_wait_sorted else 0.0,
        },
        "throughput": {
            "produced_fps": produced_fps,
            "encoded_fps": encoded_fps,
            "sent_fps": sent_fps,
            "received_fps": received_fps,
            "delivery_ratio_pct": round((received_fps / c.target_fps) * 100.0, 2),
            "encoded_bitrate_mbps": encoded_mbps,
            "sent_bitrate_mbps": sent_mbps,
            "rtp_packets_sent": c.rtp_packets_sent,
        },
        "encode_latency": {
            "samples": len(enc_sorted),
            "avg_ms": round(statistics.mean(enc_sorted), 2) if enc_sorted else 0.0,
            "p50_ms": percentile(enc_sorted, 50),
            "p95_ms": percentile(enc_sorted, 95),
            "p99_ms": percentile(enc_sorted, 99),
            "max_ms": round(enc_sorted[-1], 2) if enc_sorted else 0.0,
            "over_budget_frames": over_budget,
            "over_budget_pct": over_budget_pct,
        },
        "e2e_latency": {
            "samples": len(e2e_sorted),
            "p50_ms": percentile(e2e_sorted, 50),
            "p95_ms": percentile(e2e_sorted, 95),
            "max_ms": round(e2e_sorted[-1], 2) if e2e_sorted else 0.0,
            "rx_match_mode": c.rx_match_mode,
        },
        "control_latency": {
            "samples": len(ctrl_sorted),
            "p50_ms": percentile(ctrl_sorted, 50),
            "p95_ms": percentile(ctrl_sorted, 95),
            "p99_ms": percentile(ctrl_sorted, 99),
        },
    }


def _stat_bundle(values: list[float]) -> dict[str, float]:
    if not values:
        return {"median": 0.0, "mean": 0.0, "min": 0.0, "max": 0.0, "stdev": 0.0}
    return {
        "median": round(statistics.median(values), 3),
        "mean": round(statistics.mean(values), 3),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
        "stdev": round(statistics.stdev(values), 3) if len(values) >= 2 else 0.0,
    }


def summarize_gpu_samples(samples: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Aggregate nvidia-smi telemetry collected strictly during the measurement window."""
    if not samples:
        return None

    def _vals(key: str) -> list[float]:
        return [float(s[key]) for s in samples if s.get(key) is not None]

    gpu_u = _vals("gpu_util_pct")
    vram_used = _vals("vram_used_mib")
    nv_sess = _vals("nvenc_sessions")
    nv_fps = _vals("nvenc_avg_fps")
    nv_lat = _vals("nvenc_avg_latency_us")

    return {
        "samples_count": len(samples),
        "gpu_util_avg_pct": round(statistics.mean(gpu_u), 2) if gpu_u else None,
        "gpu_util_peak_pct": round(max(gpu_u), 2) if gpu_u else None,
        "vram_used_peak_mib": round(max(vram_used), 1) if vram_used else None,
        "vram_total_mib": samples[-1].get("vram_total_mib"),
        "nvenc_sessions_peak": int(max(nv_sess)) if nv_sess else None,
        "nvenc_avg_fps_mean": round(statistics.mean(nv_fps), 2) if nv_fps else None,
        "nvenc_avg_latency_us_mean": round(statistics.mean(nv_lat), 2) if nv_lat else None,
    }


def statistical_confidence_summary(repeats: int) -> dict[str, Any]:
    """Classify statistical confidence of repeated benchmark runs (n < 5 is indicative only)."""
    n = int(repeats)
    if n < RECOMMENDED_MIN_REPEATS:
        note = (
            f"Amostra reduzida (n={n} repetições; para n=2, mediana equivale à média). "
            f"Os cortes de capacidade são indicativos (baixa confiança estatística); "
            f"avalie os intervalos min–max e recomenda-se >= {RECOMMENDED_MIN_REPEATS} repetições em futuras rodadas."
        )
        return {
            "statistical_confidence": "low_indicative",
            "recommended_min_repeats": RECOMMENDED_MIN_REPEATS,
            "statistical_note": note,
        }
    return {
        "statistical_confidence": "standard",
        "recommended_min_repeats": RECOMMENDED_MIN_REPEATS,
        "statistical_note": (
            f"Amostra com n={n} repetições (>= {RECOMMENDED_MIN_REPEATS}); "
            "avalie mediana em conjunto com os intervalos min–max."
        ),
    }


def aggregate_level_repetitions(
    n_sessions: int,
    target_fps: int,
    hardware_requested: str,
    repetitions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate repeated runs of a single (encoder, fps, n_sessions) level."""
    if not repetitions:
        raise ValueError("Nenhuma repetição fornecida para agregação.")

    budget_ms = frame_budget_ms(target_fps)
    any_fallback = any(r.get("nvenc_fallback_sessions", 0) > 0 for r in repetitions)
    all_nvenc_ok = (
        hardware_requested == "nvenc"
        and all(r.get("nvenc_effective_all_sessions") is True for r in repetitions)
    )

    if hardware_requested == "nvenc" and not all_nvenc_ok:
        encoder_status = "FALLBACK_TO_SOFTWARE" if any_fallback else "BLOCKED_UNAVAILABLE"
    else:
        encoder_status = "OK"

    summary = {
        "produced_fps": _stat_bundle([r["avg_produced_fps"] for r in repetitions]),
        "encoded_fps": _stat_bundle([r["avg_encoded_fps"] for r in repetitions]),
        "sent_fps": _stat_bundle([r["avg_sent_fps"] for r in repetitions]),
        "received_fps": _stat_bundle([r["avg_received_fps"] for r in repetitions]),
        "worst_encode_p95_ms": _stat_bundle([r["worst_encode_p95_ms"] for r in repetitions]),
        "worst_encode_p99_ms": _stat_bundle([r["worst_encode_p99_ms"] for r in repetitions]),
        "encode_over_budget_pct": _stat_bundle([r["encode_over_budget_pct"] for r in repetitions]),
        "total_drops": _stat_bundle([float(r["total_drops"]) for r in repetitions]),
        "total_sent_mbps": _stat_bundle([r["total_sent_mbps"] for r in repetitions]),
        "cpu_host_avg_pct": _stat_bundle([r["cpu_host_avg_pct"] for r in repetitions]),
        "proc_ram_peak_mb": _stat_bundle([r["proc_ram_peak_mb"] for r in repetitions]),
        "ram_retained_delta_mb": _stat_bundle([r["ram_retained_delta_mb"] for r in repetitions]),
        "loop_lag_p95_ms": _stat_bundle([r["loop_lag_p95_ms"] for r in repetitions]),
    }

    within_budget_p95 = summary["worst_encode_p95_ms"]["median"] <= budget_ms
    within_budget_p99 = summary["worst_encode_p99_ms"]["median"] <= budget_ms
    stat_meta = statistical_confidence_summary(len(repetitions))

    return {
        "n_sessions": n_sessions,
        "target_fps": target_fps,
        "frame_budget_ms": budget_ms,
        "hardware_requested": hardware_requested,
        "encoder_status": encoder_status,
        "nvenc_effective_all_sessions": all_nvenc_ok if hardware_requested == "nvenc" else None,
        "within_budget_p95": within_budget_p95,
        "within_budget_p99": within_budget_p99,
        "repeats_count": len(repetitions),
        **stat_meta,
        "summary": summary,
        # Top-level median + min/max convenience fields so variance is never hidden behind n=2 medians
        "median_produced_fps": round(summary["produced_fps"]["median"], 2),
        "min_produced_fps": round(summary["produced_fps"]["min"], 2),
        "max_produced_fps": round(summary["produced_fps"]["max"], 2),
        "median_encoded_fps": round(summary["encoded_fps"]["median"], 2),
        "min_encoded_fps": round(summary["encoded_fps"]["min"], 2),
        "max_encoded_fps": round(summary["encoded_fps"]["max"], 2),
        "median_sent_fps": round(summary["sent_fps"]["median"], 2),
        "min_sent_fps": round(summary["sent_fps"]["min"], 2),
        "max_sent_fps": round(summary["sent_fps"]["max"], 2),
        "median_received_fps": round(summary["received_fps"]["median"], 2),
        "min_received_fps": round(summary["received_fps"]["min"], 2),
        "max_received_fps": round(summary["received_fps"]["max"], 2),
        "median_worst_encode_p95_ms": round(summary["worst_encode_p95_ms"]["median"], 2),
        "min_worst_encode_p95_ms": round(summary["worst_encode_p95_ms"]["min"], 2),
        "max_worst_encode_p95_ms": round(summary["worst_encode_p95_ms"]["max"], 2),
        "median_worst_encode_p99_ms": round(summary["worst_encode_p99_ms"]["median"], 2),
        "min_worst_encode_p99_ms": round(summary["worst_encode_p99_ms"]["min"], 2),
        "max_worst_encode_p99_ms": round(summary["worst_encode_p99_ms"]["max"], 2),
        "median_encode_over_budget_pct": round(summary["encode_over_budget_pct"]["median"], 2),
        "median_total_drops": round(summary["total_drops"]["median"], 1),
        "min_total_drops": round(summary["total_drops"]["min"], 1),
        "max_total_drops": round(summary["total_drops"]["max"], 1),
        "median_total_sent_mbps": round(summary["total_sent_mbps"]["median"], 3),
        "median_upload_pct_of_600mbps": round(summary["total_sent_mbps"]["median"] / 600.0 * 100.0, 2),
        "median_cpu_host_avg_pct": round(summary["cpu_host_avg_pct"]["median"], 2),
        "min_cpu_host_avg_pct": round(summary["cpu_host_avg_pct"]["min"], 2),
        "max_cpu_host_avg_pct": round(summary["cpu_host_avg_pct"]["max"], 2),
        "median_proc_ram_peak_mb": round(summary["proc_ram_peak_mb"]["median"], 2),
        "min_proc_ram_peak_mb": round(summary["proc_ram_peak_mb"]["min"], 2),
        "max_proc_ram_peak_mb": round(summary["proc_ram_peak_mb"]["max"], 2),
        "median_ram_retained_delta_mb": round(summary["ram_retained_delta_mb"]["median"], 2),
        "median_loop_lag_p95_ms": round(summary["loop_lag_p95_ms"]["median"], 2),
        "min_loop_lag_p95_ms": round(summary["loop_lag_p95_ms"]["min"], 2),
        "max_loop_lag_p95_ms": round(summary["loop_lag_p95_ms"]["max"], 2),
        "repetitions": repetitions,
    }


def validate_benchmark_report(report: dict[str, Any]) -> list[str]:
    """Audit methodological invariants of a generated benchmark report. Returns list of violations."""
    violations: list[str] = []
    if not isinstance(report, dict):
        return ["Relatório inválido (esperado dict)."]
    if report.get("simulated") is not True:
        violations.append("Campo 'simulated' deve ser True.")
    disclaimer = str(report.get("disclaimer") or "")
    if "PS5" not in disclaimer or "NÃO" not in disclaimer.upper():
        violations.append("Disclaimer obrigatório contra extrapolação para PS5 físico ausente.")

    status = report.get("status")
    hw_req = report.get("hardware_requested")
    if status == "BLOCKED":
        if not report.get("blocked_reason"):
            violations.append("Relatório BLOCKED deve informar 'blocked_reason'.")
        if report.get("levels"):
            violations.append("Relatório BLOCKED não deve simular sucesso em 'levels'.")
        return violations

    target_fps = report.get("target_fps")
    if not isinstance(target_fps, int) or target_fps <= 0:
        violations.append(f"target_fps inválido: {target_fps!r}")
        return violations

    expected_budget = frame_budget_ms(target_fps)
    if abs(float(report.get("frame_budget_ms", 0.0)) - expected_budget) > 0.05:
        violations.append(
            f"frame_budget_ms inconsistente: {report.get('frame_budget_ms')} != {expected_budget}"
        )

    levels = report.get("levels")
    if not isinstance(levels, list) or not levels:
        violations.append("Campo 'levels' ausente ou vazio em relatório não bloqueado.")
        return violations

    fps_ceiling = target_fps * 1.02  # 2% tolerance for OS clock quantization; never 41-54 FPS @ 30!
    for lvl in levels:
        n = lvl.get("n_sessions")
        reps = lvl.get("repetitions") or []
        if not reps:
            violations.append(f"Patamar {n}s sem repetições registradas.")
        for rep_idx, rep in enumerate(reps, start=1):
            eff_s = float(rep.get("effective_duration_s", 0.0))
            if eff_s <= 0:
                violations.append(f"Patamar {n}s rep {rep_idx}: effective_duration_s inválido ({eff_s}).")
            for sess in rep.get("sessions", []):
                s_idx = sess.get("session_idx")
                fr = sess.get("frames", {})
                th = sess.get("throughput", {})
                produced = int(fr.get("produced", -1))
                encoded = int(fr.get("encoded", -1))
                sent = int(fr.get("sent", -1))
                received = int(fr.get("received", -1))
                if received > sent:
                    violations.append(
                        f"Patamar {n}s rep {rep_idx} sess {s_idx}: anomalia de contagem received > sent "
                        f"(received={received}, sent={sent})."
                    )
                if not (0 <= sent <= encoded <= produced) or received < 0:
                    violations.append(
                        f"Patamar {n}s rep {rep_idx} sess {s_idx}: invariante de estágios violada "
                        f"(produced={produced}, encoded={encoded}, sent={sent}, received={received})."
                    )
                e2e_info = sess.get("e2e_latency") if isinstance(sess.get("e2e_latency"), dict) else {}
                rx_match_mode = e2e_info.get("rx_match_mode", sess.get("rx_match_mode"))
                if rx_match_mode == "window_fallback":
                    violations.append(
                        f"Patamar {n}s rep {rep_idx} sess {s_idx}: rx_match_mode='window_fallback' "
                        f"(contagem heurística por janela não garante alinhamento exato de PTS)."
                    )
                for fps_key in ("produced_fps", "encoded_fps", "sent_fps", "received_fps"):
                    val = float(th.get(fps_key, -1.0))
                    if val < 0 or val > fps_ceiling:
                        violations.append(
                            f"Patamar {n}s rep {rep_idx} sess {s_idx}: {fps_key}={val} excede teto {fps_ceiling:.2f}."
                        )
                if hw_req == "nvenc" and sess.get("codec_used") != "h264_nvenc":
                    if sess.get("nvenc_effective") is True or not sess.get("nvenc_fallback_to_software"):
                        violations.append(
                            f"Patamar {n}s rep {rep_idx} sess {s_idx}: fallback de NVENC para "
                            f"{sess.get('codec_used')} não sinalizado."
                        )
    return violations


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
            if "test_agent_capacity_sim" in cmdline_str or "agent_stability" in cmdline_str or "pytest" in cmdline_str:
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
