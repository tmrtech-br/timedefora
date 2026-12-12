"""Metrics aggregation, freeze detection (>500ms), pacing, ConsoleAgent alignment, and regression gates (Card #273)."""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Any, Sequence

from helpers.metrics import percentile
from streaming_lab import PHYSICAL_HARDWARE_BLOCKED_LABEL

FREEZE_THRESHOLD_MS = 500.0

LOOPBACK_DISCLAIMER = (
    "Validado exclusivamente em loopback local isolado aiortc (RTCConfiguration(iceServers=[]), "
    "sem STUN/TURN externo, sem rede de clientes, sem PS5 físico e sem capturadora HDMI). "
    "Latência medida refere-se ao pipeline de encode/loopback/impedância simulada em QA e "
    "NÃO substitui nem equivale a input-to-photon real em hardware físico."
)


def summarize_distribution(values: Sequence[float], *, include_low_tail: bool = False) -> dict[str, Any]:
    """Compute count, min, mean, p50, p95, p99, max (and optional p05 for quality metrics)."""
    clean = sorted(float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)))
    if not clean:
        out: dict[str, Any] = {
            "count": 0,
            "min": None,
            "mean": None,
            "p50": None,
            "p95": None,
            "p99": None,
            "max": None,
        }
        if include_low_tail:
            out["p05"] = None
        return out
    out = {
        "count": len(clean),
        "min": round(clean[0], 3),
        "mean": round(statistics.mean(clean), 3),
        "p50": percentile(clean, 50),
        "p95": percentile(clean, 95),
        "p99": percentile(clean, 99),
        "max": round(clean[-1], 3),
    }
    if include_low_tail:
        out["p05"] = percentile(clean, 5)
    return out


def detect_freezes(
    arrival_times_s: Sequence[float],
    *,
    window_start_s: float | None = None,
    window_end_s: float | None = None,
    threshold_ms: float = FREEZE_THRESHOLD_MS,
) -> dict[str, Any]:
    """Detect playback freezes strictly exceeding `threshold_ms` (default > 500.0 ms).

    Inspects inter-frame arrival gaps plus optional leading/trailing silence inside
    [window_start_s, window_end_s] so complete stream stalls are never masked as zero freezes.
    """
    times = sorted(float(t) for t in arrival_times_s if math.isfinite(float(t)))
    events: list[dict[str, Any]] = []

    if not times:
        if window_start_s is not None and window_end_s is not None:
            span_ms = max(0.0, (window_end_s - window_start_s) * 1000.0)
            if span_ms > threshold_ms:
                events.append(
                    {
                        "kind": "total_stall_no_frames",
                        "start_offset_s": 0.0,
                        "duration_ms": round(span_ms, 2),
                    }
                )
        return {
            "threshold_ms": threshold_ms,
            "count": len(events),
            "max_freeze_ms": events[0]["duration_ms"] if events else 0.0,
            "total_freeze_ms": events[0]["duration_ms"] if events else 0.0,
            "events": events,
        }

    ref_start = window_start_s if window_start_s is not None else times[0]

    if window_start_s is not None:
        lead_ms = (times[0] - window_start_s) * 1000.0
        if lead_ms > threshold_ms:
            events.append(
                {
                    "kind": "leading_stall",
                    "start_offset_s": 0.0,
                    "duration_ms": round(lead_ms, 2),
                }
            )

    for idx in range(1, len(times)):
        gap_ms = (times[idx] - times[idx - 1]) * 1000.0
        if gap_ms > threshold_ms:
            events.append(
                {
                    "kind": "inter_frame_freeze",
                    "start_offset_s": round(max(0.0, times[idx - 1] - ref_start), 3),
                    "duration_ms": round(gap_ms, 2),
                }
            )

    if window_end_s is not None:
        tail_ms = (window_end_s - times[-1]) * 1000.0
        if tail_ms > threshold_ms:
            events.append(
                {
                    "kind": "trailing_stall",
                    "start_offset_s": round(max(0.0, times[-1] - ref_start), 3),
                    "duration_ms": round(tail_ms, 2),
                }
            )

    max_ms = max((e["duration_ms"] for e in events), default=0.0)
    total_ms = round(sum(e["duration_ms"] for e in events), 2)
    return {
        "threshold_ms": threshold_ms,
        "count": len(events),
        "max_freeze_ms": round(max_ms, 2),
        "total_freeze_ms": total_ms,
        "events": events,
    }


def compute_pacing_stats(arrival_times_s: Sequence[float], target_fps: int) -> dict[str, Any]:
    """Compute receiver inter-frame pacing intervals, deviation from target cadence, and jitter."""
    ideal_ms = round(1000.0 / float(max(1, target_fps)), 3)
    times = sorted(float(t) for t in arrival_times_s if math.isfinite(float(t)))
    if len(times) < 2:
        return {
            "target_interval_ms": ideal_ms,
            "intervals_ms": summarize_distribution([]),
            "deviation_abs_p95_ms": None,
            "jitter_std_ms": None,
            "over_1_5x_budget_pct": 0.0,
        }
    gaps_ms = [(times[i] - times[i - 1]) * 1000.0 for i in range(1, len(times))]
    deviations = sorted(abs(g - ideal_ms) for g in gaps_ms)
    over_1_5x = sum(1 for g in gaps_ms if g > ideal_ms * 1.5)
    return {
        "target_interval_ms": ideal_ms,
        "intervals_ms": summarize_distribution(gaps_ms),
        "deviation_abs_p95_ms": percentile(deviations, 95),
        "jitter_std_ms": round(statistics.pstdev(gaps_ms), 3) if len(gaps_ms) >= 2 else 0.0,
        "over_1_5x_budget_pct": round(over_1_5x / len(gaps_ms) * 100.0, 2),
    }


@dataclass(frozen=True)
class RegressionThresholds:
    """Reference QA regression criteria for stable loopback streaming (Card #273)."""

    max_freezes_gt_500ms: int = 0
    max_control_p95_ms: float = 5.0
    max_nvenc_encode_p95_ms_60fps: float = 12.0
    max_packet_loss_pct: float = 0.5
    max_critical_resource_sustained_pct: float = 80.0
    min_psnr_y_mean_db: float = 28.0
    min_ssim_y_mean: float = 0.85
    min_aligned_ratio: float = 0.90
    min_rx_fps_ratio: float = 0.90
    forbid_silent_nvenc_fallback: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_freezes_gt_500ms": self.max_freezes_gt_500ms,
            "max_control_p95_ms": self.max_control_p95_ms,
            "max_nvenc_encode_p95_ms_60fps": self.max_nvenc_encode_p95_ms_60fps,
            "max_packet_loss_pct": self.max_packet_loss_pct,
            "max_critical_resource_sustained_pct": self.max_critical_resource_sustained_pct,
            "min_psnr_y_mean_db": self.min_psnr_y_mean_db,
            "min_ssim_y_mean": self.min_ssim_y_mean,
            "min_aligned_ratio": self.min_aligned_ratio,
            "min_rx_fps_ratio": self.min_rx_fps_ratio,
            "forbid_silent_nvenc_fallback": self.forbid_silent_nvenc_fallback,
        }


def evaluate_scenario_regression(
    scenario: dict[str, Any],
    thresholds: RegressionThresholds | None = None,
) -> dict[str, Any]:
    """Evaluate a Streaming Lab scenario against Card #273 regression gates (zero false greens)."""
    th = thresholds or RegressionThresholds()
    is_stable_net = bool(scenario.get("network_profile", {}).get("is_stable", True))
    requested_encoder = str(scenario.get("requested_encoder", "libx264"))
    target_fps = int(scenario.get("fps", 30))
    frame_budget = 1000.0 / float(max(1, target_fps))

    agg = scenario.get("aggregate", {})
    resources = scenario.get("resources", {})
    checks: list[dict[str, Any]] = []
    failures: list[str] = []
    warnings: list[str] = []

    def _add_check(
        name: str,
        observed: Any,
        limit: Any,
        passed: bool,
        *,
        blocking: bool = True,
        detail: str = "",
    ) -> None:
        checks.append(
            {
                "check": name,
                "observed": observed,
                "limit": limit,
                "passed": passed,
                "blocking": blocking,
                "detail": detail,
            }
        )
        if not passed:
            msg = f"{name}: observed={observed} vs limit={limit}" + (f" ({detail})" if detail else "")
            if blocking:
                failures.append(msg)
            else:
                warnings.append(msg)

    # 1. Encoder audit: fail-closed if NVENC requested and fell back to libx264
    nvenc_fallback_sessions = int(agg.get("nvenc_fallback_sessions", 0))
    if requested_encoder == "nvenc" and th.forbid_silent_nvenc_fallback:
        _add_check(
            "nvenc_no_silent_fallback",
            nvenc_fallback_sessions,
            0,
            nvenc_fallback_sessions == 0,
            blocking=True,
            detail="h264_nvenc solicitado mas caiu em fallback libx264",
        )

    # 2. Host critical resources sustained < 80% (always checked)
    cpu_sust = resources.get("cpu_avg_pct")
    ram_sust = resources.get("ram_avg_pct")
    gpu_sust = resources.get("gpu_util_avg_pct")
    if cpu_sust is not None:
        _add_check(
            "cpu_sustained_pct",
            cpu_sust,
            f"< {th.max_critical_resource_sustained_pct}",
            float(cpu_sust) < th.max_critical_resource_sustained_pct,
            blocking=True,
        )
    if ram_sust is not None:
        _add_check(
            "ram_sustained_pct",
            ram_sust,
            f"< {th.max_critical_resource_sustained_pct}",
            float(ram_sust) < th.max_critical_resource_sustained_pct,
            blocking=True,
        )
    if gpu_sust is not None:
        _add_check(
            "gpu_sustained_pct",
            gpu_sust,
            f"< {th.max_critical_resource_sustained_pct}",
            float(gpu_sust) < th.max_critical_resource_sustained_pct,
            blocking=True,
        )

    # 3. Encode latency P95
    encode_p95 = agg.get("encode_p95_ms")
    if encode_p95 is None:
        _add_check("encode_p95_ms_present", None, "numeric", False, blocking=True)
    else:
        if requested_encoder == "nvenc" and target_fps >= 60:
            _add_check(
                "nvenc_encode_p95_ms_60fps",
                encode_p95,
                f"< {th.max_nvenc_encode_p95_ms_60fps}",
                float(encode_p95) < th.max_nvenc_encode_p95_ms_60fps,
                blocking=is_stable_net,
            )
        else:
            _add_check(
                "encode_p95_ms_vs_frame_budget",
                encode_p95,
                f"< {round(frame_budget, 2)}",
                float(encode_p95) < frame_budget,
                blocking=is_stable_net,
            )

    # 4. Freezes > 500ms
    freezes_total = int(agg.get("freezes_gt_500ms_total", 0))
    _add_check(
        "freezes_gt_500ms",
        freezes_total,
        f"<= {th.max_freezes_gt_500ms}",
        freezes_total <= th.max_freezes_gt_500ms,
        blocking=is_stable_net,
        detail="" if is_stable_net else "rede degradada simulada (observacional)",
    )

    # 5. Packet loss %
    loss_pct = agg.get("effective_loss_pct")
    if loss_pct is not None:
        if is_stable_net:
            _add_check(
                "packet_loss_pct",
                loss_pct,
                f"< {th.max_packet_loss_pct}",
                float(loss_pct) < th.max_packet_loss_pct,
                blocking=True,
            )
        else:
            # On impaired profiles, verify impairment actually took effect if loss/bw configured
            cfg_loss = float(scenario.get("network_profile", {}).get("packet_loss_pct", 0.0))
            if cfg_loss > 0.0:
                _add_check(
                    "impairment_loss_applied",
                    loss_pct,
                    "> 0.0",
                    float(loss_pct) > 0.0,
                    blocking=True,
                    detail="perfil com perda configurada deve registrar perda efetiva",
                )

    # 6. Control channel P95 < 5ms (when exercised on stable loopback)
    control_p95 = agg.get("control_p95_ms")
    if control_p95 is not None:
        _add_check(
            "control_p95_ms",
            control_p95,
            f"< {th.max_control_p95_ms}",
            float(control_p95) < th.max_control_p95_ms,
            blocking=is_stable_net,
            detail="" if is_stable_net else "RTT de rede simulado ativo",
        )

    # 7. Received FPS continuity & temporal alignment & visual quality (PSNR / SSIM)
    rx_fps = agg.get("fps_received_mean")
    if rx_fps is not None:
        min_rx = round(target_fps * th.min_rx_fps_ratio, 2)
        _add_check(
            "fps_received_mean",
            rx_fps,
            f">= {min_rx}",
            float(rx_fps) >= min_rx,
            blocking=is_stable_net,
        )

    aligned_ratio = agg.get("aligned_ratio_mean")
    if aligned_ratio is not None:
        _add_check(
            "aligned_ratio_mean",
            aligned_ratio,
            f">= {th.min_aligned_ratio}",
            float(aligned_ratio) >= th.min_aligned_ratio,
            blocking=is_stable_net,
        )

    psnr_mean = agg.get("psnr_y_mean_db")
    if psnr_mean is None:
        _add_check("psnr_y_mean_db_present", None, "numeric", False, blocking=is_stable_net)
    else:
        _add_check(
            "psnr_y_mean_db",
            psnr_mean,
            f">= {th.min_psnr_y_mean_db}",
            float(psnr_mean) >= th.min_psnr_y_mean_db,
            blocking=is_stable_net,
        )

    ssim_mean = agg.get("ssim_y_mean")
    if ssim_mean is None:
        _add_check("ssim_y_mean_present", None, "numeric", False, blocking=is_stable_net)
    else:
        _add_check(
            "ssim_y_mean",
            ssim_mean,
            f">= {th.min_ssim_y_mean}",
            float(ssim_mean) >= th.min_ssim_y_mean,
            blocking=is_stable_net,
        )

    status = "passed" if not failures else "failed"
    return {
        "mode": "stable_regression_gate" if is_stable_net else "network_impairment_observation",
        "status": status,
        "passed": len(failures) == 0,
        "failures": failures,
        "warnings": warnings,
        "checks": checks,
    }


def physical_hardware_blocked_scenarios() -> list[dict[str, Any]]:
    """Explicit registry of physical PS5 / HDMI / client-network scenarios that MUST remain BLOCKED."""
    return [
        {
            "id": "PS5-PHY-001",
            "scenario": "Captura real PS5 físico (Chiaki/Remote Play/HDMI) em 720p30, 720p60 e 1080p60",
            "status": PHYSICAL_HARDWARE_BLOCKED_LABEL,
            "approved_by_mock": False,
            "reason": "Depende de console PS5 físico, captura HDMI e autorização expressa do owner.",
        },
        {
            "id": "PS5-PHY-002",
            "scenario": "Latência input-to-photon ponta a ponta (controle -> WebRTC -> ConsoleAgent -> PS5 -> display)",
            "status": PHYSICAL_HARDWARE_BLOCKED_LABEL,
            "approved_by_mock": False,
            "reason": "RTT e loopback local medem apenas encode/transporte de QA; input-to-photon exige medição física com hardware.",
        },
        {
            "id": "PS5-PHY-003",
            "scenario": "Streaming em rede real de clientes (Wi-Fi/4G/5G/NAT/TURN/ISP real)",
            "status": PHYSICAL_HARDWARE_BLOCKED_LABEL,
            "approved_by_mock": False,
            "reason": "Proibido usar rede de clientes em QA automatizado; simulador QA substitui apenas testes isolados em loopback.",
        },
        {
            "id": "PS5-PHY-004",
            "scenario": "5 consoles PS5 simultâneos em bancada física (HDMI, energia, térmica, rede LAN real)",
            "status": PHYSICAL_HARDWARE_BLOCKED_LABEL,
            "approved_by_mock": False,
            "reason": "Loopback com 5 sessões valida apenas capacidade de software/GPU do host de QA, nunca bancada física completa.",
        },
    ]
