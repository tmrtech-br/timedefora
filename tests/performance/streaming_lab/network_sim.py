"""Isolated QA loopback network impairment simulator (loss, jitter, RTT, variable bandwidth) (Card #273)."""
from __future__ import annotations

import asyncio
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Sequence

from helpers.metrics import percentile


@dataclass(frozen=True)
class BandwidthStage:
    """Bandwidth cap step in kbps starting at `start_s` seconds into the measurement window."""

    start_s: float
    kbps: float


@dataclass(frozen=True)
class NetworkProfile:
    """Isolated QA loopback network impairment specification (never uses real client networks)."""

    name: str
    packet_loss_pct: float = 0.0
    burst_loss_prob: float = 0.0        # Probability next packet also drops when previous dropped (Gilbert-Elliott)
    jitter_ms: float = 0.0              # One-way delay jitter std/half-spread in ms
    added_rtt_ms: float = 0.0           # Total added round-trip delay (split 50/50 forward & reverse)
    bandwidth_kbps: float | None = None # Static bandwidth cap in kbps (None = uncapped loopback)
    bandwidth_schedule: tuple[BandwidthStage, ...] = ()
    queue_capacity_bytes: int = 128_000 # Bounded link buffer before tail drop under bandwidth congestion
    seed: int = 273

    @property
    def is_stable(self) -> bool:
        return (
            self.packet_loss_pct == 0.0
            and self.burst_loss_prob == 0.0
            and self.jitter_ms == 0.0
            and self.added_rtt_ms == 0.0
            and self.bandwidth_kbps is None
            and not self.bandwidth_schedule
        )

    def current_bandwidth_kbps(self, elapsed_s: float) -> float | None:
        if self.bandwidth_schedule:
            active: float | None = self.bandwidth_kbps
            for stage in self.bandwidth_schedule:
                if elapsed_s >= stage.start_s:
                    active = stage.kbps
            return active
        return self.bandwidth_kbps

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "is_stable": self.is_stable,
            "packet_loss_pct": self.packet_loss_pct,
            "burst_loss_prob": self.burst_loss_prob,
            "jitter_ms": self.jitter_ms,
            "added_rtt_ms": self.added_rtt_ms,
            "bandwidth_kbps": self.bandwidth_kbps,
            "bandwidth_schedule": [
                {"start_s": s.start_s, "kbps": s.kbps} for s in self.bandwidth_schedule
            ],
            "queue_capacity_bytes": self.queue_capacity_bytes,
            "seed": self.seed,
        }


def builtin_network_profiles() -> dict[str, NetworkProfile]:
    """Standard QA loopback network profiles for reproducible regression testing."""
    return {
        "stable": NetworkProfile(
            name="stable",
            packet_loss_pct=0.0,
            jitter_ms=0.0,
            added_rtt_ms=0.0,
            bandwidth_kbps=None,
            seed=273,
        ),
        "loss_jitter": NetworkProfile(
            name="loss_jitter",
            packet_loss_pct=2.0,
            burst_loss_prob=0.15,
            jitter_ms=12.0,
            added_rtt_ms=40.0,
            bandwidth_kbps=None,
            seed=2731,
        ),
        "variable_bw": NetworkProfile(
            name="variable_bw",
            packet_loss_pct=1.0,
            burst_loss_prob=0.10,
            jitter_ms=8.0,
            added_rtt_ms=30.0,
            bandwidth_kbps=6000.0,
            bandwidth_schedule=(
                BandwidthStage(start_s=0.0, kbps=6000.0),
                BandwidthStage(start_s=2.5, kbps=1800.0),
                BandwidthStage(start_s=5.5, kbps=5000.0),
            ),
            queue_capacity_bytes=96_000,
            seed=2732,
        ),
    }


@dataclass
class PipeCounters:
    packets_in: int = 0
    packets_forwarded: int = 0
    packets_dropped_loss: int = 0
    packets_dropped_bandwidth: int = 0
    rtcp_packets_in: int = 0
    rtcp_packets_forwarded: int = 0
    bytes_in: int = 0
    bytes_forwarded: int = 0
    injected_delays_ms: list[float] = field(default_factory=list)
    queue_delays_ms: list[float] = field(default_factory=list)


class NetworkImpairmentPipe:
    """Simulates isolated QA packet loss, jitter, one-way latency, and variable bandwidth shaping.

    Operates purely in memory around an async send callback (e.g. aiortc `RTCDtlsTransport._send_rtp`)
    so real OS network interfaces and client networks are never touched.
    """

    def __init__(
        self,
        profile: NetworkProfile,
        send_fn: Callable[[bytes], Awaitable[None]],
        *,
        direction: str = "forward",
        apply_loss_to_rtcp: bool = False,
        apply_bandwidth_shaping: bool = True,
        seed_offset: int = 0,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.profile = profile
        self._send_fn = send_fn
        self.direction = direction
        self.apply_loss_to_rtcp = apply_loss_to_rtcp
        self.apply_bandwidth_shaping = apply_bandwidth_shaping
        self._rng = random.Random(profile.seed + seed_offset)
        self._now = now_fn
        self._started_at = now_fn()
        self._in_burst_loss = False
        self._next_free_tx_at = self._started_at
        self._active = True
        self._measuring = True
        self._closed = False
        self._pending_tasks: set[asyncio.Task[Any]] = set()
        self.counters = PipeCounters()

    def set_measuring(self, enabled: bool) -> None:
        """Toggle metric recording (e.g. disable during warm-up, enable during measurement window)."""
        self._measuring = enabled
        if enabled:
            self._started_at = self._now()
            self._next_free_tx_at = self._started_at
            self.counters = PipeCounters()

    def _should_drop_packet(self, *, is_rtcp_pkt: bool) -> bool:
        if is_rtcp_pkt and not self.apply_loss_to_rtcp:
            return False
        loss_p = self.profile.packet_loss_pct / 100.0
        if loss_p <= 0.0:
            return False
        if self._in_burst_loss and self.profile.burst_loss_prob > 0.0:
            drop = self._rng.random() < self.profile.burst_loss_prob
        else:
            drop = self._rng.random() < loss_p
        self._in_burst_loss = drop
        return drop

    def _sample_base_oneway_delay_s(self) -> float:
        base_ms = 0.5 * max(0.0, self.profile.added_rtt_ms)
        jitter = max(0.0, self.profile.jitter_ms)
        if jitter > 0.0:
            # Bounded symmetric triangular jitter around base_ms, clamped >= 0
            delta = self._rng.triangular(-jitter, jitter, 0.0)
            delay_ms = max(0.0, base_ms + delta)
        else:
            delay_ms = base_ms
        return delay_ms / 1000.0

    def _compute_bandwidth_queue_delay_s(self, pkt_bytes: int, now: float) -> float | None:
        """Return serialization + queueing delay in seconds, or None if tail-dropped by full buffer."""
        if not self.apply_bandwidth_shaping:
            return 0.0
        elapsed = max(0.0, now - self._started_at)
        bw_kbps = self.profile.current_bandwidth_kbps(elapsed)
        if bw_kbps is None or bw_kbps <= 0.0:
            return 0.0

        bytes_per_s = (bw_kbps * 1000.0) / 8.0
        tx_time_s = pkt_bytes / bytes_per_s
        backlog_s = max(0.0, self._next_free_tx_at - now)
        backlog_bytes = backlog_s * bytes_per_s

        if backlog_bytes + pkt_bytes > float(self.profile.queue_capacity_bytes):
            return None  # Tail drop due to bandwidth saturation

        departure_time = max(now, self._next_free_tx_at) + tx_time_s
        self._next_free_tx_at = departure_time
        return max(0.0, departure_time - now)

    async def send(self, data: bytes, *, is_rtcp_pkt: bool = False) -> None:
        """Intercept a single RTP/RTCP packet, applying loss, bandwidth shaping, jitter, and RTT."""
        if self._closed:
            return
        if self.profile.is_stable:
            if self._measuring:
                self.counters.packets_in += 1
                self.counters.bytes_in += len(data)
                if is_rtcp_pkt:
                    self.counters.rtcp_packets_in += 1
            await self._send_fn(data)
            if self._measuring:
                self.counters.packets_forwarded += 1
                self.counters.bytes_forwarded += len(data)
                if is_rtcp_pkt:
                    self.counters.rtcp_packets_forwarded += 1
            return

        now = self._now()
        if self._measuring:
            self.counters.packets_in += 1
            self.counters.bytes_in += len(data)
            if is_rtcp_pkt:
                self.counters.rtcp_packets_in += 1

        if self._should_drop_packet(is_rtcp_pkt=is_rtcp_pkt):
            if self._measuring:
                self.counters.packets_dropped_loss += 1
            return

        queue_delay_s = 0.0
        if not is_rtcp_pkt:
            q_delay = self._compute_bandwidth_queue_delay_s(len(data), now)
            if q_delay is None:
                if self._measuring:
                    self.counters.packets_dropped_bandwidth += 1
                return
            queue_delay_s = q_delay

        prop_delay_s = self._sample_base_oneway_delay_s()
        total_delay_s = prop_delay_s + queue_delay_s
        if self._measuring:
            self.counters.injected_delays_ms.append(round(total_delay_s * 1000.0, 3))
            if queue_delay_s > 0.0:
                self.counters.queue_delays_ms.append(round(queue_delay_s * 1000.0, 3))

        if total_delay_s <= 0.0005:
            await self._deliver(data, is_rtcp_pkt=is_rtcp_pkt)
        else:
            task = asyncio.create_task(self._delayed_deliver(data, total_delay_s, is_rtcp_pkt=is_rtcp_pkt))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)

    async def _delayed_deliver(self, data: bytes, delay_s: float, *, is_rtcp_pkt: bool) -> None:
        try:
            await asyncio.sleep(delay_s)
            if not self._closed:
                await self._deliver(data, is_rtcp_pkt=is_rtcp_pkt)
        except asyncio.CancelledError:
            return
        except Exception:
            # Peer may close while delayed packets are in flight — ignore cleanly during teardown.
            return

    async def _deliver(self, data: bytes, *, is_rtcp_pkt: bool) -> None:
        if self._closed:
            return
        try:
            await self._send_fn(data)
            if self._measuring:
                self.counters.packets_forwarded += 1
                self.counters.bytes_forwarded += len(data)
                if is_rtcp_pkt:
                    self.counters.rtcp_packets_forwarded += 1
        except Exception:
            return

    async def close(self) -> None:
        """Cancel in-flight delayed packets cleanly on session shutdown."""
        self._closed = True
        pending = list(self._pending_tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._pending_tasks.clear()

    def summary(self, elapsed_s: float | None = None) -> dict[str, Any]:
        c = self.counters
        rtp_in = max(0, c.packets_in - c.rtcp_packets_in)
        dropped_total = c.packets_dropped_loss + c.packets_dropped_bandwidth
        loss_pct = (dropped_total / rtp_in * 100.0) if rtp_in > 0 else 0.0
        delays = sorted(c.injected_delays_ms)
        q_delays = sorted(c.queue_delays_ms)
        dur = elapsed_s if elapsed_s is not None and elapsed_s > 0 else max(0.001, self._now() - self._started_at)
        return {
            "direction": self.direction,
            "profile_name": self.profile.name,
            "packets_in": c.packets_in,
            "rtp_packets_in": rtp_in,
            "packets_forwarded": c.packets_forwarded,
            "packets_dropped_loss": c.packets_dropped_loss,
            "packets_dropped_bandwidth": c.packets_dropped_bandwidth,
            "packets_dropped_total": dropped_total,
            "effective_loss_pct": round(loss_pct, 3),
            "bytes_in": c.bytes_in,
            "bytes_forwarded": c.bytes_forwarded,
            "forwarded_bitrate_kbps": round((c.bytes_forwarded * 8.0) / dur / 1000.0, 2),
            "injected_oneway_p50_ms": percentile(delays, 50) if delays else 0.0,
            "injected_oneway_p95_ms": percentile(delays, 95) if delays else 0.0,
            "injected_oneway_p99_ms": percentile(delays, 99) if delays else 0.0,
            "queue_delay_p95_ms": percentile(q_delays, 95) if q_delays else 0.0,
            "configured_added_rtt_ms": self.profile.added_rtt_ms,
            "configured_jitter_ms": self.profile.jitter_ms,
        }


def attach_impairment_to_dtls_transport(
    transport: Any,
    profile: NetworkProfile,
    *,
    direction: str = "forward",
    apply_bandwidth_shaping: bool = True,
    seed_offset: int = 0,
) -> NetworkImpairmentPipe:
    """Attach a NetworkImpairmentPipe to an aiortc RTCDtlsTransport._send_rtp hook (loopback QA only)."""
    from aiortc.rtp import is_rtcp

    original_send_rtp = transport._send_rtp
    pipe = NetworkImpairmentPipe(
        profile=profile,
        send_fn=original_send_rtp,
        direction=direction,
        apply_loss_to_rtcp=False,
        apply_bandwidth_shaping=apply_bandwidth_shaping,
        seed_offset=seed_offset,
    )

    async def wrapped_send_rtp(data: bytes) -> None:
        await pipe.send(data, is_rtcp_pkt=is_rtcp(data))

    transport._send_rtp = wrapped_send_rtp
    return pipe
