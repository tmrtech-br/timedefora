"""Unit and functional tests for QA Streaming Lab (Card #273).

Validates:
- Deterministic scene generation, visual frame-id barcode encoding/decoding, CRC-8 fail-closed rejection,
  and temporal alignment under drops/reordering/compression noise.
- Exact NumPy PSNR and SSIM calculations + VMAF integration + source vs pipeline quality attribution.
- Freeze detection strictly > 500ms (boundary, multiple freezes, leading/trailing/total stalls).
- Isolated QA network impairment simulator (packet loss, burst loss, jitter, added RTT, variable bandwidth).
- Regression criteria gates (zero false greens, NVENC silent fallback rejection, stable vs impaired modes,
  and physical PS5/HDMI scenarios permanently marked BLOQUEADO).
- Fail-closed QA safety guards (PERF_QA_OPT_IN, no external ICE, no proxies/credentials, no production dir,
  parameter bounds, physical hardware block).
- Real isolated aiortc H.264 loopback functional smoke test (real encode/decode, visual alignment,
  PSNR/SSIM, control DataChannel latency, and ConsoleAgent telemetry alignment).
"""
from __future__ import annotations

import asyncio
import math
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

_PERF_DIR = Path(__file__).resolve().parent
if str(_PERF_DIR) not in sys.path:
    sys.path.insert(0, str(_PERF_DIR))

from helpers.safety import SafetyError
from streaming_lab import PHYSICAL_HARDWARE_BLOCKED_LABEL
from streaming_lab.metrics_eval import (
    FREEZE_THRESHOLD_MS,
    RegressionThresholds,
    compute_pacing_stats,
    detect_freezes,
    evaluate_scenario_regression,
    physical_hardware_blocked_scenarios,
    summarize_distribution,
)
from streaming_lab.network_sim import (
    BandwidthStage,
    NetworkImpairmentPipe,
    NetworkProfile,
    builtin_network_profiles,
)
from streaming_lab.quality import (
    PSNR_IDENTICAL_CAP_DB,
    compute_psnr,
    compute_quality_attribution,
    compute_ssim,
    compute_vmaf_pairs,
    is_libvmaf_available,
)
from streaming_lab.safety_guards import (
    ABSOLUTE_MAX_DURATION_S,
    ABSOLUTE_MAX_SESSIONS,
    ABSOLUTE_PRELOAD_MAX_GPU_UTIL_PCT,
    assert_host_ready_for_streaming_lab,
    assert_loopback_ice_only,
    assert_no_physical_hardware_target,
    assert_not_in_production_tree,
    assert_streaming_lab_safe,
    assert_valid_lab_params,
    normalize_encoder_mode,
)
from streaming_lab.scene import (
    TAG_BAND_HEIGHT,
    StreamingSceneGenerator,
    crc8_smbus,
    decode_visual_tag,
    stamp_visual_tag,
)


# ---------------------------------------------------------------------------
# 1. Visual Tagging, Determinism & Temporal Alignment
# ---------------------------------------------------------------------------


def test_visual_tag_roundtrip_and_session_slots() -> None:
    y = np.full((64, 320), 128, dtype=np.uint8)
    for fid, slot in [(1, 0), (42, 3), (1024, 7), (65535, 15)]:
        stamp_visual_tag(y, frame_id=fid, session_slot=slot)
        decoded = decode_visual_tag(y)
        assert decoded is not None
        assert decoded.frame_id == fid
        assert decoded.session_slot == slot
        assert decoded.crc_valid is True
        assert decoded.sync_contrast > 150.0


def test_visual_tag_resilient_to_compression_like_noise() -> None:
    rng = np.random.default_rng(273)
    y = np.full((64, 320), 120, dtype=np.uint8)
    stamp_visual_tag(y, frame_id=1337, session_slot=4)
    # Add heavy compression-like additive noise (+/- 25 luma levels)
    noisy = np.clip(y.astype(np.int16) + rng.integers(-25, 26, size=y.shape), 0, 255).astype(np.uint8)
    decoded = decode_visual_tag(noisy)
    assert decoded is not None
    assert decoded.frame_id == 1337
    assert decoded.session_slot == 4


def test_visual_tag_fail_closed_on_corrupted_bit_and_low_contrast() -> None:
    y = np.full((64, 320), 128, dtype=np.uint8)
    # Flat image without tag must fail closed
    assert decode_visual_tag(y) is None

    # Flip one payload bit after stamping -> CRC-8 MUST reject
    stamp_visual_tag(y, frame_id=500, session_slot=2)
    # Cell index 4 (payload bit 2) starts at x = 8 + 4*8 = 40
    cur_mean = float(y[12:20, 42:46].mean())
    y[8:24, 40:48] = 16 if cur_mean > 128 else 235
    assert decode_visual_tag(y) is None


def test_scene_generator_deterministic_and_intense_motion() -> None:
    g1 = StreamingSceneGenerator(width=320, height=180, pool_size=24, seed=273)
    g2 = StreamingSceneGenerator(width=320, height=180, pool_size=24, seed=273)
    assert g1.stats.luma_std > 20.0
    assert g1.stats.temporal_mad_mean > 10.0
    assert g1.stats.scene_cut_indices

    y1, u1, v1 = g1.get_reference_planes(frame_id=99, session_slot=2)
    y2, u2, v2 = g2.get_reference_planes(frame_id=99, session_slot=2)
    assert np.array_equal(y1, y2)
    assert np.array_equal(u1, u2)
    assert np.array_equal(v1, v2)
    tag = decode_visual_tag(y1)
    assert tag is not None and tag.frame_id == 99 and tag.session_slot == 2


# ---------------------------------------------------------------------------
# 2. PSNR, SSIM, VMAF & Source vs Pipeline Attribution
# ---------------------------------------------------------------------------


def test_psnr_and_ssim_exact_mathematical_properties() -> None:
    gen = StreamingSceneGenerator(width=320, height=180, pool_size=8, seed=273)
    ref_y, _, _ = gen.get_reference_planes(frame_id=3, session_slot=0)

    # Identical frames
    assert compute_psnr(ref_y, ref_y) == PSNR_IDENTICAL_CAP_DB
    assert compute_ssim(ref_y, ref_y) == pytest.approx(1.0, abs=1e-6)

    # Constant offset +10 on interior values -> analytical MSE = 100 -> PSNR = 10*log10(255^2 / 100) = 28.1308 dB
    mid = np.full((128, 128), 100, dtype=np.uint8)
    shifted = np.full((128, 128), 110, dtype=np.uint8)
    expected_psnr = 10.0 * math.log10((255.0**2) / 100.0)
    assert compute_psnr(mid, shifted, crop_top=0) == pytest.approx(expected_psnr, abs=1e-3)

    # Stronger distortion lowers both PSNR and SSIM monotonically
    rng = np.random.default_rng(7)
    mild = np.clip(ref_y.astype(np.int16) + rng.integers(-4, 5, size=ref_y.shape), 0, 255).astype(np.uint8)
    heavy = np.clip(ref_y.astype(np.int16) + rng.integers(-35, 36, size=ref_y.shape), 0, 255).astype(np.uint8)

    psnr_mild = compute_psnr(ref_y, mild)
    psnr_heavy = compute_psnr(ref_y, heavy)
    ssim_mild = compute_ssim(ref_y, mild)
    ssim_heavy = compute_ssim(ref_y, heavy)

    assert psnr_mild > psnr_heavy
    assert ssim_mild > ssim_heavy
    assert 0.0 < ssim_heavy < ssim_mild < 1.0


def test_psnr_and_ssim_ignore_top_tag_band_by_default() -> None:
    gen = StreamingSceneGenerator(width=320, height=180, pool_size=8, seed=273)
    ref_y, _, _ = gen.get_reference_planes(frame_id=5, session_slot=0)
    dist_y = ref_y.copy()
    # Mutate only the top barcode strip (y < TAG_BAND_HEIGHT)
    dist_y[0:TAG_BAND_HEIGHT, :] = 200
    assert compute_psnr(ref_y, dist_y) == PSNR_IDENTICAL_CAP_DB
    assert compute_ssim(ref_y, dist_y) == pytest.approx(1.0, abs=1e-6)


def test_vmaf_optional_integration_when_libvmaf_present() -> None:
    gen = StreamingSceneGenerator(width=320, height=180, pool_size=8, seed=273)
    ref_yuv = gen.get_reference_planes(frame_id=2, session_slot=0)
    dist_y = np.clip(ref_yuv[0].astype(np.int16) + 3, 0, 255).astype(np.uint8)
    dist_yuv = (dist_y, ref_yuv[1], ref_yuv[2])

    res = compute_vmaf_pairs([(dist_yuv, ref_yuv), (dist_yuv, ref_yuv)], fps=30)
    if is_libvmaf_available():
        assert res.available is True
        assert res.frames_evaluated == 2
        assert res.mean is not None and 50.0 < res.mean <= 100.0
    else:
        assert res.available is False
        assert res.mean is None


def test_quality_attribution_separates_source_vs_pipeline_and_network_delta() -> None:
    gen = StreamingSceneGenerator(width=320, height=180, pool_size=8, seed=273)
    attr = compute_quality_attribution(
        source_stats=gen.stats.to_dict(),
        pipeline_psnr_mean=33.5,
        pipeline_ssim_mean=0.91,
        pipeline_vmaf_mean=81.0,
        clean_baseline={"psnr_y_mean_db": 36.0, "ssim_y_mean": 0.95, "vmaf_mean": 90.0},
    )
    assert attr["source_quality"]["identity_psnr_db"] == 100.0
    assert attr["source_quality"]["identity_ssim"] == 1.0
    assert attr["loss_vs_ideal_source"]["delta_psnr_db"] == pytest.approx(66.5, abs=1e-3)
    assert attr["additional_loss_vs_clean_loopback"]["delta_psnr_db"] == pytest.approx(2.5, abs=1e-3)
    assert attr["additional_loss_vs_clean_loopback"]["delta_ssim"] == pytest.approx(0.04, abs=1e-4)
    assert attr["additional_loss_vs_clean_loopback"]["delta_vmaf"] == pytest.approx(9.0, abs=1e-3)


# ---------------------------------------------------------------------------
# 3. Freeze Detection (>500ms) & Pacing
# ---------------------------------------------------------------------------


def test_freeze_detection_strict_500ms_boundary_and_stalls() -> None:
    # Exact 500.0ms gap is NOT > 500ms; 500.2ms IS a freeze
    no_freeze = detect_freezes([1.000, 1.033, 1.533, 1.566], window_start_s=1.0, window_end_s=1.6)
    assert no_freeze["count"] == 0
    assert no_freeze["max_freeze_ms"] == 0.0

    with_freezes = detect_freezes(
        [1.000, 1.033, 1.650, 1.683, 2.300],
        window_start_s=1.0,
        window_end_s=3.0,  # trailing stall of 700ms!
    )
    assert with_freezes["count"] == 3
    kinds = [e["kind"] for e in with_freezes["events"]]
    assert kinds == ["inter_frame_freeze", "inter_frame_freeze", "trailing_stall"]
    assert with_freezes["max_freeze_ms"] == pytest.approx(700.0, abs=1.0)

    # Complete blackout (zero frames over 2s window) must register total stall
    blackout = detect_freezes([], window_start_s=10.0, window_end_s=12.0)
    assert blackout["count"] == 1
    assert blackout["events"][0]["kind"] == "total_stall_no_frames"
    assert blackout["max_freeze_ms"] == pytest.approx(2000.0, abs=1.0)


def test_pacing_stats_detects_steady_vs_jittery_arrivals() -> None:
    steady = [i / 60.0 for i in range(60)]
    st_res = compute_pacing_stats(steady, target_fps=60)
    assert st_res["target_interval_ms"] == pytest.approx(16.667, abs=0.01)
    assert st_res["intervals_ms"]["p95"] == pytest.approx(16.67, abs=0.05)
    assert st_res["over_1_5x_budget_pct"] == 0.0

    jittery = [0.0, 0.016, 0.050, 0.066, 0.120]
    jt_res = compute_pacing_stats(jittery, target_fps=60)
    assert jt_res["over_1_5x_budget_pct"] > 0.0
    assert jt_res["jitter_std_ms"] > 10.0


# ---------------------------------------------------------------------------
# 4. Isolated QA Network Impairment Simulator
# ---------------------------------------------------------------------------


def test_network_impairment_pipe_loss_rtt_jitter_and_bandwidth() -> None:
    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        # Case A: Packet loss + RTT + jitter (no bandwidth cap)
        delivered_a: list[bytes] = []

        async def send_a(pkt: bytes) -> None:
            delivered_a.append(pkt)

        prof_a = NetworkProfile(
            name="test_loss_rtt",
            packet_loss_pct=15.0,
            burst_loss_prob=0.25,
            jitter_ms=4.0,
            added_rtt_ms=20.0,  # 10ms one-way
            seed=42,
        )
        pipe_a = NetworkImpairmentPipe(prof_a, send_a, direction="forward")
        for i in range(200):
            await pipe_a.send(b"x" * 1000, is_rtcp_pkt=False)
        await asyncio.sleep(0.06)
        sum_a = pipe_a.summary(elapsed_s=1.0)
        await pipe_a.close()

        # Case B: Variable bandwidth shaping causing tail drops under burst
        delivered_b: list[bytes] = []

        async def send_b(pkt: bytes) -> None:
            delivered_b.append(pkt)

        prof_b = NetworkProfile(
            name="test_bw",
            packet_loss_pct=0.0,
            added_rtt_ms=0.0,
            bandwidth_kbps=400.0,  # 50 KB/s
            bandwidth_schedule=(BandwidthStage(0.0, 400.0), BandwidthStage(5.0, 100.0)),
            queue_capacity_bytes=8_000,
            seed=99,
        )
        pipe_b = NetworkImpairmentPipe(prof_b, send_b, direction="forward")
        # Push 30 packets * 1200 bytes = 36 KB instantaneously into 8 KB buffer -> must tail-drop!
        for _ in range(30):
            await pipe_b.send(b"y" * 1200, is_rtcp_pkt=False)
        sum_b = pipe_b.summary(elapsed_s=1.0)
        await pipe_b.close()
        return sum_a, sum_b

    sum_a, sum_b = asyncio.run(_run())
    assert sum_a["packets_dropped_loss"] > 0
    assert 5.0 <= sum_a["effective_loss_pct"] <= 40.0
    assert 6.0 <= sum_a["injected_oneway_p50_ms"] <= 14.0
    assert sum_a["configured_added_rtt_ms"] == 20.0

    assert sum_b["packets_dropped_bandwidth"] > 0
    assert sum_b["queue_delay_p95_ms"] > 0.0


# ---------------------------------------------------------------------------
# 5. Regression Criteria & Physical Hardware Block Registry
# ---------------------------------------------------------------------------


def _sample_scenario(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "scenario_id": "720p60_nvenc_1s_stable",
        "fps": 60,
        "requested_encoder": "nvenc",
        "network_profile": {"name": "stable", "is_stable": True, "packet_loss_pct": 0.0},
        "aggregate": {
            "nvenc_fallback_sessions": 0,
            "encode_p95_ms": 6.5,
            "freezes_gt_500ms_total": 0,
            "effective_loss_pct": 0.0,
            "control_p95_ms": 1.8,
            "fps_received_mean": 59.8,
            "aligned_ratio_mean": 1.0,
            "psnr_y_mean_db": 36.2,
            "ssim_y_mean": 0.94,
        },
        "resources": {
            "cpu_avg_pct": 25.0,
            "ram_avg_pct": 45.0,
            "gpu_util_avg_pct": 20.0,
        },
    }
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            base[k] = {**base[k], **v}
        else:
            base[k] = v
    return base


def test_regression_gate_passes_clean_nvenc_60fps_and_fails_every_violation() -> None:
    ok = evaluate_scenario_regression(_sample_scenario())
    assert ok["passed"] is True
    assert ok["failures"] == []

    # Freeze > 500ms fails
    r_freeze = evaluate_scenario_regression(_sample_scenario(aggregate={"freezes_gt_500ms_total": 1}))
    assert r_freeze["passed"] is False
    assert any("freezes_gt_500ms" in f for f in r_freeze["failures"])

    # Control P95 >= 5ms fails
    r_ctrl = evaluate_scenario_regression(_sample_scenario(aggregate={"control_p95_ms": 5.2}))
    assert r_ctrl["passed"] is False
    assert any("control_p95_ms" in f for f in r_ctrl["failures"])

    # NVENC 60fps encode P95 >= 12ms fails
    r_enc = evaluate_scenario_regression(_sample_scenario(aggregate={"encode_p95_ms": 12.4}))
    assert r_enc["passed"] is False
    assert any("nvenc_encode_p95_ms_60fps" in f for f in r_enc["failures"])

    # Loss >= 0.5% fails on stable network
    r_loss = evaluate_scenario_regression(_sample_scenario(aggregate={"effective_loss_pct": 0.6}))
    assert r_loss["passed"] is False
    assert any("packet_loss_pct" in f for f in r_loss["failures"])

    # Critical resource >= 80% fails
    r_res = evaluate_scenario_regression(_sample_scenario(resources={"cpu_avg_pct": 82.5}))
    assert r_res["passed"] is False
    assert any("cpu_sustained_pct" in f for f in r_res["failures"])

    # Silent NVENC fallback to libx264 MUST fail (no masking!)
    r_fb = evaluate_scenario_regression(_sample_scenario(aggregate={"nvenc_fallback_sessions": 1}))
    assert r_fb["passed"] is False
    assert any("nvenc_no_silent_fallback" in f for f in r_fb["failures"])


def test_physical_hardware_scenarios_are_explicitly_blocked() -> None:
    blocked = physical_hardware_blocked_scenarios()
    assert len(blocked) >= 4
    for item in blocked:
        assert item["status"] == PHYSICAL_HARDWARE_BLOCKED_LABEL
        assert item["approved_by_mock"] is False


# ---------------------------------------------------------------------------
# 6. Fail-Closed Safety Guards
# ---------------------------------------------------------------------------


def test_safety_guards_block_missing_opt_in_external_ice_prod_dir_and_hardware(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    with pytest.raises(SafetyError):
        assert_streaming_lab_safe(sessions=1, duration_s=5, warmup_s=1, fps=30, bitrate_kbps=4000)

    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    with pytest.raises(SafetyError):
        assert_loopback_ice_only(["stun:stun.l.google.com:19302"])

    with pytest.raises(SafetyError):
        assert_no_physical_hardware_target(use_physical_ps5=True)

    with pytest.raises(SafetyError):
        assert_no_physical_hardware_target(use_hdmi_capture=True)

    with pytest.raises(SafetyError):
        assert_no_physical_hardware_target(client_network_target="189.10.20.30")

    with pytest.raises(SafetyError):
        assert_not_in_production_tree(r"E:\LocadoraOnline\locaplay")

    # Worktree directory is explicitly allowed
    assert_not_in_production_tree(r"E:\LocadoraOnline\_worktrees\qa-273-streaming-lab")

    with pytest.raises(SafetyError):
        assert_valid_lab_params(
            sessions=ABSOLUTE_MAX_SESSIONS + 1,
            duration_s=5,
            warmup_s=1,
            fps=30,
            bitrate_kbps=4000,
        )

    with pytest.raises(SafetyError):
        assert_valid_lab_params(
            sessions=1,
            duration_s=ABSOLUTE_MAX_DURATION_S + 1,
            warmup_s=1,
            fps=30,
            bitrate_kbps=4000,
        )

    with pytest.raises(SafetyError):
        normalize_encoder_mode("unknown_codec")


def _clean_host_guard_stub(**_kw: Any) -> dict[str, Any]:
    return {
        "cpu_pct": 12.0,
        "ram_pct": 45.0,
        "gpu_util_pct": 3.0,
        "nvenc_sessions": 0,
        "max_cpu_pct": 80.0,
        "max_ram_pct": 85.0,
        "max_gpu_util_pct": 50.0,
        "nvidia_smi_checked": True,
        "active_console_processes": [],
    }


def test_r1_host_guard_allows_clean_host_with_and_without_gpu() -> None:
    snap_gpu = assert_host_ready_for_streaming_lab(
        cpu_sampler=lambda: 18.5,
        ram_sampler=lambda: 48.0,
        gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 12.0},
        nvidia_smi_available=lambda: True,
        process_iter=lambda: [{"pid": 999, "name": "explorer.exe", "cmdline": ["explorer.exe"]}],
        current_pid=100,
    )
    assert snap_gpu["cpu_pct"] == 18.5
    assert snap_gpu["ram_pct"] == 48.0
    assert snap_gpu["gpu_util_pct"] == 12.0
    assert snap_gpu["nvenc_sessions"] == 0
    assert snap_gpu["nvidia_smi_checked"] is True

    snap_no_gpu = assert_host_ready_for_streaming_lab(
        cpu_sampler=lambda: 15.0,
        ram_sampler=lambda: 40.0,
        gpu_sampler=lambda: None,
        nvidia_smi_available=lambda: False,
        process_iter=lambda: [],
        current_pid=100,
    )
    assert snap_no_gpu["nvidia_smi_checked"] is False
    assert snap_no_gpu["nvenc_sessions"] == 0
    assert snap_no_gpu["gpu_util_pct"] is None


def test_r1_host_guard_blocks_active_nvenc_and_unreadable_gpu_telemetry() -> None:
    with pytest.raises(SafetyError, match="NVENC"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 1, "gpu_util_pct": 10.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="nvidia-smi"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: None,
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="nvenc_sessions"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"gpu_util_pct": 10.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="gpu_util_pct"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )


def test_r1_host_guard_blocks_high_gpu_cpu_ram_and_invalid_ceilings() -> None:
    with pytest.raises(SafetyError, match="GPU"):
        assert_host_ready_for_streaming_lab(
            max_gpu_util_pct=50.0,
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 55.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="CPU"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 85.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="RAM"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 88.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="max_gpu_util_pct"):
        assert_host_ready_for_streaming_lab(max_gpu_util_pct=ABSOLUTE_PRELOAD_MAX_GPU_UTIL_PCT + 1.0)


@pytest.mark.parametrize(
    "proc_entry",
    [
        {"pid": 501, "name": "chiaki-ng.exe", "cmdline": ["C:\\chiaki\\chiaki-ng.exe"]},
        {"pid": 502, "name": "chiaki.exe", "cmdline": ["chiaki.exe"]},
        {"pid": 503, "name": "consoleagent.exe", "cmdline": ["consoleagent.exe"]},
        {"pid": 504, "name": "python.exe", "cmdline": ["python.exe", "-m", "consoleagent", "--config", "config.json"]},
        {"pid": 505, "name": "python.exe", "cmdline": ["python.exe", "-m", "consoleagent.server"]},
        {"pid": 506, "name": "powershell.exe", "cmdline": ["powershell.exe", "-File", "iniciar-agente.ps1"]},
    ],
)
def test_r1_host_guard_blocks_active_consoleagent_or_chiaki(proc_entry: dict[str, Any]) -> None:
    with pytest.raises(SafetyError, match="ConsoleAgent/Chiaki"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [proc_entry],
            current_pid=100,
        )


@pytest.mark.parametrize(
    "proc_entry,expected_match",
    [
        (
            {
                "pid": 601,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python.exe", "-m", "consoleagent", "--config", "C:\\worktrees\\streaming_lab\\config.json"],
            },
            "ConsoleAgent/Chiaki",
        ),
        (
            {
                "pid": 602,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python.exe", "-m", "consoleagent.server", "--workdir", "C:\\tmp\\pytest\\run"],
            },
            "ConsoleAgent/Chiaki",
        ),
        (
            {
                "pid": 603,
                "ppid": 1,
                "name": "powershell.exe",
                "cmdline": ["powershell.exe", "-File", "C:\\pytest\\streaming_lab\\iniciar-agente.ps1"],
            },
            "ConsoleAgent/Chiaki",
        ),
        (
            {
                "pid": 604,
                "ppid": 50,
                "name": "python.exe",
                "cmdline": ["python.exe", "-m", "streaming_lab", "--baseline"],
            },
            "concorrente|Streaming Lab",
        ),
        (
            {
                "pid": 605,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python.exe", "tests\\performance\\streaming_lab\\runner.py", "--profile", "720p60"],
            },
            "concorrente|Streaming Lab",
        ),
        (
            {
                "pid": 606,
                "ppid": 1,
                "name": "python.exe",
                "cmdline": ["python.exe", "-m", "streaming_lab.runner"],
            },
            "concorrente|Streaming Lab",
        ),
    ],
)
def test_r1_host_guard_does_not_ignore_other_pid_with_pytest_or_streaming_lab_in_cmdline(
    proc_entry: dict[str, Any],
    expected_match: str,
) -> None:
    tree = [
        {"pid": 10, "ppid": 1, "name": "powershell.exe", "cmdline": ["powershell.exe"]},
        {"pid": 50, "ppid": 10, "name": "python.exe", "cmdline": ["python.exe", "-m", "pytest"]},
        {"pid": 100, "ppid": 50, "name": "python.exe", "cmdline": ["python.exe", "-m", "pytest"]},
        proc_entry,
    ]
    with pytest.raises(SafetyError, match=expected_match):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: tree,
            current_pid=100,
        )


def test_r1_host_guard_excludes_only_self_pid_and_ancestors_in_process_tree() -> None:
    ancestors_and_self = [
        {
            "pid": 10,
            "ppid": 1,
            "name": "powershell.exe",
            "cmdline": ["powershell.exe", "-Command", "python -m streaming_lab --baseline; # consoleagent.server"],
        },
        {
            "pid": 50,
            "ppid": 10,
            "name": "python.exe",
            "cmdline": ["python.exe", "-m", "streaming_lab", "--baseline"],
        },
        {
            "pid": 100,
            "ppid": 50,
            "name": "python.exe",
            "cmdline": ["python.exe", "-m", "pytest", "-k", "consoleagent.server or iniciar-agente"],
        },
        {"pid": 700, "ppid": 1, "name": "explorer.exe", "cmdline": ["explorer.exe"]},
    ]
    snap = assert_host_ready_for_streaming_lab(
        cpu_sampler=lambda: 15.0,
        ram_sampler=lambda: 40.0,
        gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
        nvidia_smi_available=lambda: True,
        process_iter=lambda: ancestors_and_self,
        current_pid=100,
    )
    assert snap["active_console_processes"] == []

    # Cycle in ppid graph must terminate cleanly without hanging
    cyclic = [
        {"pid": 50, "ppid": 100, "name": "python.exe", "cmdline": ["python.exe", "-m", "streaming_lab"]},
        {"pid": 100, "ppid": 50, "name": "python.exe", "cmdline": ["python.exe", "-m", "pytest"]},
    ]
    snap_cycle = assert_host_ready_for_streaming_lab(
        cpu_sampler=lambda: 15.0,
        ram_sampler=lambda: 40.0,
        gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
        nvidia_smi_available=lambda: True,
        process_iter=lambda: cyclic,
        current_pid=100,
    )
    assert snap_cycle["active_console_processes"] == []

    # Sibling sharing the exact same parent (ppid=50) must NOT be excluded
    with_sibling_agent = [
        *ancestors_and_self,
        {
            "pid": 101,
            "ppid": 50,
            "name": "python.exe",
            "cmdline": ["python.exe", "-m", "consoleagent", "--tag", "pytest"],
        },
    ]
    with pytest.raises(SafetyError, match="ConsoleAgent/Chiaki"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: with_sibling_agent,
            current_pid=100,
        )


def test_r1_host_guard_os_process_tree_excludes_real_self_and_ancestors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psutil
    from types import SimpleNamespace

    self_pid = os.getpid()
    parent_pid = self_pid + 10000
    grandparent_pid = self_pid + 20000
    other_pid = self_pid + 30000

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def parent(self) -> Any:
            if self.pid == self_pid:
                return _FakeProc(parent_pid)
            if self.pid == parent_pid:
                return _FakeProc(grandparent_pid)
            if self.pid == grandparent_pid:
                raise psutil.AccessDenied(self.pid)
            return None

    fake_entries = [
        SimpleNamespace(
            info={
                "pid": grandparent_pid,
                "ppid": 1,
                "name": "powershell.exe",
                "cmdline": ["powershell.exe", "-Command", "python -m streaming_lab --baseline"],
            }
        ),
        SimpleNamespace(
            info={
                "pid": parent_pid,
                "ppid": grandparent_pid,
                "name": "python.exe",
                "cmdline": ["python.exe", "-m", "pytest", "-k", "consoleagent.server"],
            }
        ),
        SimpleNamespace(
            info={
                "pid": self_pid,
                "ppid": parent_pid,
                "name": "python.exe",
                "cmdline": ["python.exe", "-m", "streaming_lab", "--profile", "720p60"],
            }
        ),
    ]

    monkeypatch.setattr(psutil, "Process", _FakeProc)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: list(fake_entries))

    snap = assert_host_ready_for_streaming_lab(
        cpu_sampler=lambda: 15.0,
        ram_sampler=lambda: 40.0,
        gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
        nvidia_smi_available=lambda: True,
    )
    assert snap["active_console_processes"] == []

    # Add an unrelated PID whose cmdline includes pytest/streaming_lab + consoleagent -> MUST block
    fake_entries_with_other = [
        *fake_entries,
        SimpleNamespace(
            info={
                "pid": other_pid,
                "ppid": parent_pid,
                "name": "python.exe",
                "cmdline": ["python.exe", "-m", "consoleagent", "--dir", "pytest/streaming_lab"],
            }
        ),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: list(fake_entries_with_other))
    with pytest.raises(SafetyError, match="ConsoleAgent/Chiaki"):
        assert_host_ready_for_streaming_lab(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
            nvidia_smi_available=lambda: True,
        )


@pytest.mark.parametrize(
    "block_reason",
    [
        "[BLOQUEADO POR SEGURANÇA] Sessão NVENC ativa detectada no host (nvenc_sessions=1).",
        "[BLOQUEADO POR SEGURANÇA] Utilização de GPU acima do teto antes da execução (gpu_util_pct=70.0% >= 50.0%).",
        "[BLOQUEADO POR SEGURANÇA] Processo ativo de ConsoleAgent/Chiaki detectado no host (pid=1234, name='python.exe').",
    ],
)
def test_r1_run_scenario_and_baseline_refuse_before_starting_when_host_busy(
    monkeypatch: pytest.MonkeyPatch,
    block_reason: str,
) -> None:
    import streaming_lab.runner as lab_runner
    import streaming_lab.safety_guards as lab_guards
    from helpers.metrics import EXIT_SAFETY_BLOCKED

    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)

    def _block(**_kw: Any) -> dict[str, Any]:
        raise SafetyError(block_reason)

    monkeypatch.setattr(lab_guards, "assert_host_ready_for_streaming_lab", _block)
    monkeypatch.setattr(lab_runner, "assert_host_ready_for_streaming_lab", _block)

    def _must_not_run(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Cenário/probe não deve iniciar quando o guard pré-execução bloqueia.")

    monkeypatch.setattr(lab_runner, "StreamingSceneGenerator", _must_not_run)
    monkeypatch.setattr(lab_runner, "LoopbackStreamingSession", _must_not_run)
    monkeypatch.setattr(lab_runner, "probe_nvenc_support", _must_not_run)

    with pytest.raises(SafetyError, match="BLOQUEADO POR SEGURANÇA"):
        asyncio.run(
            lab_runner.run_scenario(
                profile_name="720p30",
                sessions_count=1,
                encoder_mode="libx264",
                network_profile=builtin_network_profiles()["stable"],
                duration_s=1.0,
                warmup_s=0.2,
                cooldown_s=0.0,
            )
        )

    with pytest.raises(SafetyError, match="BLOQUEADO POR SEGURANÇA"):
        asyncio.run(lab_runner.run_default_baseline(duration_s=1.0, warmup_s=0.2, cooldown_s=0.0))

    assert lab_runner.main(["--profile", "720p30", "--sessions", "1", "--encoder", "libx264"]) == EXIT_SAFETY_BLOCKED
    assert lab_runner.main(["--baseline"]) == EXIT_SAFETY_BLOCKED


# ---------------------------------------------------------------------------
# 7. Real aiortc Loopback End-to-End Functional Smoke Test
# ---------------------------------------------------------------------------


def test_loopback_streaming_lab_end_to_end_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercises real aiortc H.264 encode -> SRTP loopback -> decode -> visual tag -> PSNR/SSIM -> DataChannel."""
    import streaming_lab.safety_guards as lab_guards
    from streaming_lab.runner import run_scenario

    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    # Isola o smoke leve 1-sessao CPU (libx264) do estado de daemons/GPU do host; o guard real e testado em test_r1_*.
    monkeypatch.setattr(lab_guards, "assert_host_ready_for_streaming_lab", _clean_host_guard_stub)

    res = asyncio.run(
        run_scenario(
            profile_name="720p30",
            sessions_count=1,
            encoder_mode="libx264",
            network_profile=builtin_network_profiles()["stable"],
            duration_s=2.0,
            warmup_s=0.8,
            cooldown_s=0.1,
            max_quality_samples=8,
            max_vmaf_samples=4,
            compute_vmaf=True,
        )
    )

    agg = res["aggregate"]
    assert res["error"] is None
    assert agg["effective_encoders"] == ["libx264"]
    assert agg["fps_produced_mean"] > 20.0
    assert agg["fps_received_mean"] > 20.0
    assert agg["aligned_ratio_mean"] >= 0.90
    assert agg["psnr_y_mean_db"] is not None and agg["psnr_y_mean_db"] >= 28.0
    assert agg["ssim_y_mean"] is not None and agg["ssim_y_mean"] >= 0.85
    assert agg["encode_p95_ms"] is not None and agg["encode_p95_ms"] > 0.0
    assert agg["pipeline_e2e_p95_ms"] is not None and agg["pipeline_e2e_p95_ms"] > 0.0
    assert agg["control_p95_ms"] is not None and agg["control_p95_ms"] < 15.0
    assert agg["freezes_gt_500ms_total"] == 0

    sess0 = res["sessions"][0]
    assert sess0["latency"]["input_to_photon_hardware_ms"] is None
    assert sess0["latency"]["input_to_photon_status"] == PHYSICAL_HARDWARE_BLOCKED_LABEL
    assert "encode_p95_ms" in sess0["consoleagent_telemetry_aligned"]
    assert "fps_enviado" in sess0["consoleagent_telemetry_aligned"]


def test_loopback_network_impairment_adds_rtt_and_loss_without_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    """Validates isolated QA network impairment separates injected RTT/loss from local encode latency."""
    import streaming_lab.safety_guards as lab_guards
    from streaming_lab.runner import run_scenario

    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.setattr(lab_guards, "assert_host_ready_for_streaming_lab", _clean_host_guard_stub)

    imp = NetworkProfile(
        name="smoke_impaired",
        packet_loss_pct=3.0,
        jitter_ms=8.0,
        added_rtt_ms=50.0,  # +25ms one-way
        seed=2739,
    )
    res = asyncio.run(
        run_scenario(
            profile_name="720p30",
            sessions_count=1,
            encoder_mode="libx264",
            network_profile=imp,
            duration_s=2.0,
            warmup_s=0.6,
            cooldown_s=0.1,
            max_quality_samples=6,
            max_vmaf_samples=2,
            compute_vmaf=False,
        )
    )
    agg = res["aggregate"]
    assert res["error"] is None
    assert res["regression"]["mode"] == "network_impairment_observation"
    assert agg["effective_loss_pct"] > 0.0
    # Total E2E latency must exceed local latency due to ~25ms injected one-way network delay
    assert agg["pipeline_e2e_p95_ms"] is not None
    assert agg["pipeline_local_p95_ms"] is not None
    assert agg["pipeline_e2e_p95_ms"] > agg["pipeline_local_p95_ms"] + 10.0


def test_report_generation_writes_json_svg_and_markdown_with_blocked_section(tmp_path: Path) -> None:
    from streaming_lab.runner import write_lab_reports

    sc = _sample_scenario()
    sc.update(
        {
            "profile": "720p60",
            "resolution": [1280, 720],
            "bitrate_target_kbps": 5000,
            "sessions_count": 1,
            "quality_attribution": {"additional_loss_vs_clean_loopback": None},
            "regression": evaluate_scenario_regression(sc),
            "sessions": [
                {
                    "session_idx": 0,
                    "effective_encoder": "h264_nvenc",
                    "fps": {"received": 59.8},
                    "frames": {"aligned_ratio": 1.0},
                    "latency": {
                        "encode_ms": {"p95": 6.5},
                        "pipeline_e2e_loopback_ms": {"p95": 14.2},
                    },
                    "pacing": {"intervals_ms": {"p95": 17.1}},
                    "quality": {
                        "psnr_y_db": {"mean": 36.2},
                        "ssim_y": {"mean": 0.94},
                        "vmaf": {"mean": 91.5},
                    },
                    "freezes": {"count": 0},
                    "queues": {"depth_max": 0},
                }
            ],
        }
    )
    sc["aggregate"].update(
        {
            "effective_encoders": ["h264_nvenc"],
            "fps_produced_mean": 60.0,
            "fps_encoded_mean": 60.0,
            "fps_sent_mean": 60.0,
            "encode_p50_ms": 5.1,
            "encode_p99_ms": 7.2,
            "pipeline_e2e_p95_ms": 14.2,
            "vmaf_mean": 91.5,
        }
    )
    baseline = {
        "generated_at_utc": "2026-12-11T00:00:00Z",
        "environment": {
            "platform": "Windows",
            "cpu_logical_cores": 8,
            "ram_total_gb": 16.0,
            "gpu_name": "Test GPU",
            "aiortc_version": "1.17.0",
            "av_version": "19.0.2",
            "libvmaf_available": True,
        },
        "nvenc_probe": {"available": True, "supports_720p60": True, "supports_1080p60_level42": True},
        "scenarios": [sc],
        "physical_hardware_blocked": physical_hardware_blocked_scenarios(),
    }
    paths = write_lab_reports(baseline, report_dir=tmp_path)
    assert paths["json"].exists()
    assert paths["markdown"].exists()
    assert paths["quality_svg"].exists()
    assert paths["latency_svg"].exists()
    assert paths["fps_svg"].exists()
    md_text = paths["markdown"].read_text(encoding="utf-8")
    assert PHYSICAL_HARDWARE_BLOCKED_LABEL in md_text
    assert "video_encoder.py:123-131" in md_text
    assert "hipótese/inferência provável" in md_text
    assert "level='32'" in md_text
    assert "QSV/AMF" in md_text


def test_r2_encoder_proxy_captures_real_open_hardware_exception_and_warning() -> None:
    import logging
    from types import SimpleNamespace

    from streaming_lab.runner import LabEncoderProxy, SessionRecorder

    enc_logger = logging.getLogger("consoleagent.video_encoder")

    class _FakeHardwareEncoder:
        def __init__(self) -> None:
            self.hardware: str | None = "nvenc"
            self.codec: Any = None
            self.target_bitrate = 8_000_000

        def _open_hardware(self, frame: Any, bitrate: int) -> Any:
            raise ValueError("Invalid argument: level 3.2 unsupported for 1920x1080@60")

        def encode(self, frame: Any, force_keyframe: bool = False) -> tuple[list[bytes], int]:
            try:
                self._open_hardware(frame, self.target_bitrate)
            except ValueError as err:
                enc_logger.warning(
                    "Encoder %s falhou (%s). Ativando fallback libx264 nesta sessão.",
                    self.hardware,
                    type(err).__name__,
                )
                self.hardware = None
                self.codec = SimpleNamespace(name="libx264")
                return [b"\x00\x00\x00\x01"], 1234
            return [b"\x00\x00\x00\x01"], 1234

        def pack(self, packet: Any) -> tuple[list[bytes], int]:
            return [], 0

    recorder = SessionRecorder(
        session_idx=0,
        requested_encoder="nvenc",
        target_fps=60,
        bitrate_kbps=8000,
    )
    proxy = LabEncoderProxy(_FakeHardwareEncoder(), recorder)
    fake_frame = SimpleNamespace(width=1920, height=1080)

    payloads, ts = proxy.encode(fake_frame)
    assert payloads and ts == 1234
    assert recorder.nvenc_fallback_detected is True
    assert recorder.effective_encoder == "libx264"
    assert recorder.nvenc_fallback_error is not None
    assert recorder.nvenc_fallback_error["stage"] == "_open_hardware"
    assert recorder.nvenc_fallback_error["exception_type"] == "ValueError"
    assert "level 3.2 unsupported" in recorder.nvenc_fallback_error["message"]
    assert recorder.nvenc_fallback_error["resolution"] == [1920, 1080]
    assert "Ativando fallback libx264" in recorder.nvenc_fallback_error.get("log_warning", "")
    assert len(recorder.encoder_errors) == 1


def test_r2_markdown_report_distinguishes_captured_error_vs_probable_hypothesis() -> None:
    from streaming_lab.runner import render_markdown_report

    sc_no_err = _sample_scenario(scenario_id="1080p60_nvenc_1s_stable")
    sc_no_err.update(
        {
            "profile": "1080p60",
            "resolution": [1920, 1080],
            "bitrate_target_kbps": 8000,
            "sessions_count": 1,
            "quality_attribution": {"additional_loss_vs_clean_loopback": None},
            "regression": evaluate_scenario_regression(sc_no_err),
            "sessions": [],
        }
    )
    sc_no_err["aggregate"].update(
        {
            "effective_encoders": ["libx264"],
            "nvenc_fallback_sessions": 1,
            "fps_produced_mean": 60.0,
            "fps_encoded_mean": 60.0,
            "fps_sent_mean": 60.0,
            "encode_p50_ms": 8.0,
            "encode_p99_ms": 14.0,
            "pipeline_e2e_p95_ms": 30.0,
            "vmaf_mean": 77.0,
        }
    )

    base_no_err = {
        "generated_at_utc": "2026-12-12T00:00:00Z",
        "environment": {
            "platform": "Windows",
            "cpu_logical_cores": 8,
            "ram_total_gb": 16.0,
            "gpu_name": "Test GPU",
            "aiortc_version": "1.17.0",
            "av_version": "19.0.2",
            "libvmaf_available": True,
        },
        "nvenc_probe": {"available": True, "supports_720p60": True, "supports_1080p60_level42": True},
        "scenarios": [sc_no_err],
        "physical_hardware_blocked": physical_hardware_blocked_scenarios(),
    }
    md_hyp = render_markdown_report(base_no_err)
    assert "hipótese/inferência provável" in md_hyp
    assert "nenhuma exceção/mensagem de erro do encoder foi capturada em runtime" in md_hyp
    assert "video_encoder.py:123-131" in md_hyp
    assert "level='32'" in md_hyp and "QSV/AMF" in md_hyp
    assert "evidência de erro capturada em runtime" not in md_hyp

    sc_with_err = {
        **sc_no_err,
        "aggregate": {
            **sc_no_err["aggregate"],
            "nvenc_fallback_errors": [
                {
                    "session_idx": 0,
                    "stage": "_open_hardware",
                    "exception_type": "ValueError",
                    "message": "Invalid argument: level 3.2 rejected by h264_nvenc",
                }
            ],
        },
    }
    md_evid = render_markdown_report({**base_no_err, "scenarios": [sc_with_err]})
    assert "evidência de erro capturada em runtime" in md_evid
    assert "1080p60_nvenc_1s_stable" in md_evid
    assert "ValueError" in md_evid
    assert "Invalid argument: level 3.2 rejected by h264_nvenc" in md_evid
    assert "level='32'" in md_evid and "QSV/AMF" in md_evid

    committed_md = (_PERF_DIR / "reports" / "RELATORIO_STREAMING_LAB.md").read_text(encoding="utf-8")
    assert "hipótese/inferência provável" in committed_md
    assert "video_encoder.py:123-131" in committed_md
    assert "level='32'" in committed_md and "QSV/AMF" in committed_md

