"""Unit and functional tests for the Card #264 ConsoleAgent video benchmark methodology.

Validates:
- Strict monotonic pacing (30/60 FPS) without catch-up bursts and accurate effective-duration denominators.
- Explicit separation of produced, encoded, sent, received frames and per-stage drops.
- Bounded queue drop/wait instrumentation, warm-up exclusion, and post-level cleanup.
- Realistic procedural gameplay frame entropy and determinism.
- Fail-closed NVENC probing, BLOCKED reporting when unavailable, and silent libx264 fallback detection.
- Separation of encode latency (vs 33.33ms / 16.67ms frame budget) from pipeline throughput.
- Safety guards (opt-in, ceilings, invalid CLI args, production directory block).
- Real local aiortc loopback functional tests (libx264 @ 30 FPS and NVENC @ 60 FPS when available).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

PERF_DIR = Path(__file__).resolve().parent
REPO_ROOT = PERF_DIR.parent.parent
AGENT_DIR = REPO_ROOT / "agent"
for p in (str(PERF_DIR), str(AGENT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from agent import test_agent_capacity_sim as bench  # noqa: E402
from helpers.agent_bench import (  # noqa: E402
    PHYSICAL_PS5_DISCLAIMER,
    BoundedFrameQueue,
    GameplayFramePool,
    QueuedFrame,
    SessionCounters,
    StrictFramePacer,
    aggregate_level_repetitions,
    frame_budget_ms,
    normalize_hardware,
    probe_nvenc_availability,
    summarize_session,
    validate_benchmark_report,
)
from helpers.safety import SafetyError, assert_perf_opt_in  # noqa: E402

_PERF_QA_OPT_IN_ENABLED = os.getenv("PERF_QA_OPT_IN", "").strip() == "1"
_SKIP_WITHOUT_OPT_IN = pytest.mark.skipif(
    not _PERF_QA_OPT_IN_ENABLED,
    reason="Teste funcional de loopback real/NVENC bloqueado sem PERF_QA_OPT_IN=1.",
)


# ---------------------------------------------------------------------------
# 1. Strict pacing & FPS denominators (30 / 60 FPS)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fps,duration_s", [(30, 5.0), (60, 5.0)])
def test_strict_pacer_never_exceeds_target_fps_ceiling(fps: int, duration_s: float) -> None:
    now = [100.0]
    emitted_slots: list[int] = []

    def fake_clock() -> float:
        return now[0]

    async def fake_sleep(dt: float) -> None:
        now[0] += max(0.0, dt)

    pacer = StrictFramePacer(fps, clock=fake_clock, sleeper=fake_sleep)
    res = asyncio.run(pacer.run_window(duration_s, lambda idx, _t: emitted_slots.append(idx)))

    assert res.frames_emitted == int(fps * duration_s)
    assert res.frames_dropped_pacer == 0
    assert res.effective_duration_s == pytest.approx(duration_s, abs=1e-3)
    assert res.produced_fps <= float(fps)
    assert res.produced_fps == pytest.approx(float(fps), abs=0.05)


def test_strict_pacer_skips_missed_slots_instead_of_bursting() -> None:
    now = [0.0]
    emitted: list[tuple[int, float]] = []

    def fake_clock() -> float:
        return now[0]

    async def fake_sleep(dt: float) -> None:
        now[0] += max(0.0, dt)

    def on_slot(slot_idx: int, ts: float) -> None:
        emitted.append((slot_idx, ts))
        # Simulate a 120ms stall during slot 2 (3.6 frames at 30 FPS)
        if slot_idx == 2:
            now[0] += 0.120

    pacer = StrictFramePacer(30, clock=fake_clock, sleeper=fake_sleep)
    res = asyncio.run(pacer.run_window(1.0, on_slot))

    # Slot 2 starts at 66.7ms and stalls 120ms -> clock jumps to 186.7ms.
    # Slots 3 (100ms) and 4 (133.3ms) are skipped; slot 5 (166.7ms..200ms) is current.
    assert res.frames_dropped_pacer == 2
    assert res.frames_emitted == 28
    assert res.frames_emitted + res.frames_dropped_pacer == res.target_slots
    assert res.produced_fps <= 30.0
    emitted_indices = [idx for idx, _ in emitted]
    assert 3 not in emitted_indices and 4 not in emitted_indices and 5 in emitted_indices
    # Ensure no two emitted frames occurred in a zero-delay catch-up burst
    deltas = [emitted[i][1] - emitted[i - 1][1] for i in range(1, len(emitted))]
    assert all(d > 0.005 for d in deltas)


def test_fps_denominator_uses_effective_duration_not_configured() -> None:
    c = SessionCounters(
        session_idx=1,
        hardware_requested="libx264",
        target_fps=30,
        bitrate_kbps_requested=4000,
        queue_maxsize=2,
        warmup_s=2.0,
        configured_duration_s=10.0,
        effective_duration_s=12.5,
        frames_produced=300,
        frames_encoded=295,
        frames_sent=294,
        frames_received=290,
        bytes_encoded=5_000_000,
        bytes_sent=5_100_000,
        encode_latencies_ms=[5.0] * 295,
        codecs_seen=["libx264"],
    )
    summary = summarize_session(c)
    # 300 / 12.5 = 24.0 FPS (NOT 300 / 10.0 = 30.0 FPS!)
    assert summary["throughput"]["produced_fps"] == 24.0
    assert summary["throughput"]["encoded_fps"] == round(295 / 12.5, 2)
    assert summary["throughput"]["sent_fps"] == round(294 / 12.5, 2)
    assert summary["throughput"]["received_fps"] == round(290 / 12.5, 2)
    assert summary["drops"]["transport_or_rx"] == 4


# ---------------------------------------------------------------------------
# 2. Bounded queue instrumentation & pipeline stage separation
# ---------------------------------------------------------------------------
def test_bounded_frame_queue_latest_wins_drops_and_wait_metrics() -> None:
    q = BoundedFrameQueue(maxsize=2)
    # Warm-up overflow drop should NOT count as a measured drop
    q.put_frame(QueuedFrame(frame="w0", pts=0, phase="warmup", produced_at=1.0, seq=0))
    q.put_frame(QueuedFrame(frame="w1", pts=1, phase="warmup", produced_at=1.01, seq=1))
    evicted_w = q.put_frame(QueuedFrame(frame="m0", pts=2, phase="measure", produced_at=2.00, seq=2))
    assert evicted_w is not None and evicted_w.frame == "w0"
    assert q.drops_total == 1
    assert q.drops_measure == 0

    # Measure overflow drops m0 (latest-wins)
    q.put_frame(QueuedFrame(frame="m1", pts=3, phase="measure", produced_at=2.03, seq=3))
    evicted_m = q.put_frame(QueuedFrame(frame="m2", pts=4, phase="measure", produced_at=2.06, seq=4))
    assert evicted_m is not None and evicted_m.frame == "m0"
    assert q.drops_measure == 1
    assert q.depth_max_measure == 2

    item = asyncio.run(q.get_frame(clock=lambda: 2.08))
    assert item is not None and item.frame == "m1"
    assert q.wait_ms_measure == [pytest.approx(50.0, abs=1e-3)]

    drained = q.close()
    assert drained == 1
    assert asyncio.run(q.get_frame()) is None


# ---------------------------------------------------------------------------
# 3. Frame budgets & separation of encode latency vs throughput
# ---------------------------------------------------------------------------
def test_frame_budget_30fps_and_60fps() -> None:
    assert frame_budget_ms(30) == 33.33
    assert frame_budget_ms(60) == 16.67


def test_encode_latency_metrics_separate_from_throughput() -> None:
    # 60 FPS budget is 16.67ms; 5 out of 20 frames exceed budget even though throughput looks close to 60 FPS
    latencies = [6.0] * 15 + [18.0, 20.0, 22.0, 25.0, 30.0]
    c = SessionCounters(
        session_idx=1,
        hardware_requested="libx264",
        target_fps=60,
        bitrate_kbps_requested=4000,
        queue_maxsize=2,
        warmup_s=1.0,
        configured_duration_s=1.0,
        effective_duration_s=1.0,
        frames_produced=60,
        frames_encoded=20,
        frames_sent=20,
        frames_received=20,
        frames_dropped_queue=40,
        bytes_encoded=400_000,
        bytes_sent=420_000,
        encode_latencies_ms=latencies,
        codecs_seen=["libx264"],
    )
    s = summarize_session(c)
    assert s["frame_budget_ms"] == 16.67
    assert s["encode_latency"]["over_budget_frames"] == 5
    assert s["encode_latency"]["over_budget_pct"] == 25.0
    assert s["encode_latency"]["p95_ms"] > 16.67
    assert s["throughput"]["produced_fps"] == 60.0
    assert s["throughput"]["encoded_fps"] == 20.0
    assert s["drops"]["queue"] == 40
    assert s["drops"]["total"] == 40


# ---------------------------------------------------------------------------
# 4. Realistic gameplay frame generator determinism & entropy
# ---------------------------------------------------------------------------
def test_gameplay_frame_pool_is_deterministic_and_high_entropy() -> None:
    p1 = GameplayFramePool(width=320, height=180, pool_size=12, seed=264)
    p2 = GameplayFramePool(width=320, height=180, pool_size=12, seed=264)

    assert p1.profile.to_dict()["luma_mean"] == p2.profile.to_dict()["luma_mean"]
    assert p1.profile.to_dict()["temporal_mad_mean"] == p2.profile.to_dict()["temporal_mad_mean"]
    f1 = p1.build_video_frame(3, pts=9000, time_base=Fraction(1, 90000))
    f2 = p2.build_video_frame(3, pts=9000, time_base=Fraction(1, 90000))
    assert [bytes(pl) for pl in f1.planes] == [bytes(pl) for pl in f2.planes]

    # Non-trivial spatial & temporal entropy (unlike flat static rectangle!)
    assert p1.profile.luma_std >= 25.0
    assert p1.profile.temporal_mad_mean >= 15.0
    assert p1.profile.temporal_mad_max >= p1.profile.temporal_mad_mean


# ---------------------------------------------------------------------------
# 5. NVENC probe, BLOCKED reporting, and silent fallback detection
# ---------------------------------------------------------------------------
def test_probe_nvenc_reports_blocked_when_codec_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import av

    monkeypatch.setattr(av, "codecs_available", {"libx264"})
    res = probe_nvenc_availability(encoder_for_fn=lambda *a, **k: None, width=320, height=180, fps=30)
    assert res["available"] is False
    assert res["status"] == "BLOCKED_UNAVAILABLE"
    assert "h264_nvenc" in res["reason"]


def test_probe_nvenc_detects_silent_fallback_to_libx264() -> None:
    class FakeFallbackEncoder:
        def __init__(self) -> None:
            self.hardware = "nvenc"
            self.codec = None
            self.target_bitrate = 4_000_000

        def encode(self, _frame: Any, _force_kf: bool = False):
            # Simulate HardwareH264 catching FFmpegError and silently falling back to libx264
            self.hardware = None
            self.codec = SimpleNamespace(name="libx264", framerate=Fraction(30))
            return [b"\x00\x00\x00\x01\x67fake"], 0

        def reset(self) -> None:
            self.codec = None

    res = probe_nvenc_availability(
        encoder_for_fn=lambda *a, **k: FakeFallbackEncoder(),
        width=320,
        height=180,
        fps=30,
    )
    assert res["available"] is False
    assert res["status"] == "BLOCKED_UNAVAILABLE"
    assert res["codec_name"] == "libx264"
    assert "fallback" in res["reason"].lower()


def test_observed_encoder_flags_runtime_nvenc_fallback() -> None:
    class FakeInner:
        def __init__(self) -> None:
            self.hardware = None
            self.codec = SimpleNamespace(name="libx264", framerate=Fraction(30), bit_rate=4_000_000)

        def encode(self, frame: Any, _force_kf: bool = False):
            return [b"nal"], frame.pts

    counters = SessionCounters(
        session_idx=1,
        hardware_requested="nvenc",
        target_fps=30,
        bitrate_kbps_requested=4000,
        queue_maxsize=2,
        warmup_s=1.0,
        configured_duration_s=5.0,
        effective_duration_s=5.0,
        frames_produced=1,
    )
    obs = bench.ObservedBenchEncoder(
        FakeInner(),
        counters=counters,
        hardware_requested="nvenc",
        pts_phase_map={3000: "measure"},
    )
    obs.encode(SimpleNamespace(pts=3000), True)
    counters.frames_sent = 1
    counters.frames_received = 1

    sess = summarize_session(counters)
    assert sess["codec_used"] == "libx264"
    assert sess["nvenc_fallback_to_software"] is True
    assert sess["nvenc_effective"] is False


def test_run_profile_benchmark_writes_blocked_nvenc_report_without_simulating_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        bench,
        "assert_host_ready_for_benchmark",
        lambda **_kw: {
            "cpu_pct": 12.0,
            "ram_pct": 40.0,
            "max_cpu_pct": 75.0,
            "max_ram_pct": 85.0,
            "nvenc_sessions": 0,
            "nvidia_smi_checked": True,
            "active_console_processes": [],
        },
    )
    monkeypatch.setattr(
        bench,
        "probe_nvenc_availability",
        lambda **_kw: {
            "available": False,
            "status": "BLOCKED_UNAVAILABLE",
            "codec_name": None,
            "reason": "GPU NVIDIA / NVENC indisponível neste host.",
        },
    )
    pool = GameplayFramePool(width=320, height=180, pool_size=8, seed=7)
    rep = bench.run_profile_benchmark(
        hardware_mode="nvenc",
        fps=30,
        max_sessions=2,
        duration_s=2.0,
        warmup_s=0.5,
        cooldown_s=0.1,
        repeats=2,
        bitrate_kbps=4000,
        preset="veryfast",
        queue_maxsize=2,
        seed=7,
        frame_pool=pool,
        report_dir=tmp_path,
        write_charts=False,
    )
    assert rep["status"] == "BLOCKED"
    assert rep["levels"] == []
    assert rep["hardware_effective"] is None
    assert rep["methodology_violations"] == []
    saved = json.loads((tmp_path / "agent_capacity_nvenc_30fps.json").read_text(encoding="utf-8"))
    assert saved["status"] == "BLOCKED"
    assert "NVENC" in saved["blocked_reason"]


# ---------------------------------------------------------------------------
# 6. Repetitions aggregation & report validator
# ---------------------------------------------------------------------------
def test_aggregate_level_repetitions_and_validator() -> None:
    def _rep(idx: int, p95: float, p99: float, rx_fps: float, drops: int) -> dict[str, Any]:
        return {
            "repetition_idx": idx,
            "effective_duration_s": 10.0,
            "avg_produced_fps": 30.0,
            "avg_encoded_fps": 30.0,
            "avg_sent_fps": 30.0,
            "avg_received_fps": rx_fps,
            "worst_encode_p95_ms": p95,
            "worst_encode_p99_ms": p99,
            "encode_over_budget_pct": 0.0,
            "total_drops": drops,
            "total_sent_mbps": 4.1,
            "cpu_host_avg_pct": 25.0,
            "proc_ram_peak_mb": 220.0,
            "ram_retained_delta_mb": 2.0,
            "loop_lag_p95_ms": 5.0,
            "nvenc_fallback_sessions": 0,
            "nvenc_effective_all_sessions": None,
            "sessions": [
                {
                    "session_idx": 1,
                    "codec_used": "libx264",
                    "nvenc_effective": False,
                    "nvenc_fallback_to_software": False,
                    "frames": {"produced": 300, "encoded": 300, "sent": 300, "received": int(rx_fps * 10)},
                    "throughput": {
                        "produced_fps": 30.0,
                        "encoded_fps": 30.0,
                        "sent_fps": 30.0,
                        "received_fps": rx_fps,
                    },
                }
            ],
        }

    lvl = aggregate_level_repetitions(
        1,
        30,
        "libx264",
        [_rep(1, 6.0, 9.0, 29.8, 2), _rep(2, 8.0, 12.0, 30.0, 0), _rep(3, 7.0, 10.0, 29.9, 1)],
    )
    assert lvl["median_worst_encode_p95_ms"] == 7.0
    assert lvl["min_worst_encode_p95_ms"] == 6.0
    assert lvl["max_worst_encode_p95_ms"] == 8.0
    assert lvl["min_received_fps"] == 29.8
    assert lvl["max_received_fps"] == 30.0
    assert lvl["min_total_drops"] == 0.0
    assert lvl["max_total_drops"] == 2.0
    assert lvl["statistical_confidence"] == "low_indicative"
    assert lvl["recommended_min_repeats"] == 5
    assert "indicativos" in lvl["statistical_note"]
    assert lvl["summary"]["worst_encode_p95_ms"]["min"] == 6.0
    assert lvl["summary"]["worst_encode_p95_ms"]["max"] == 8.0
    assert lvl["summary"]["worst_encode_p95_ms"]["stdev"] == pytest.approx(1.0, abs=1e-3)
    assert lvl["within_budget_p95"] is True
    assert lvl["within_budget_p99"] is True

    lvl_n5 = aggregate_level_repetitions(
        1,
        30,
        "libx264",
        [_rep(i, 6.0 + i * 0.2, 9.0 + i * 0.2, 29.9, 0) for i in range(1, 6)],
    )
    assert lvl_n5["statistical_confidence"] == "standard"
    assert lvl_n5["repeats_count"] == 5

    valid_report = {
        "simulated": True,
        "status": "COMPLETED",
        "disclaimer": PHYSICAL_PS5_DISCLAIMER,
        "hardware_requested": "libx264",
        "target_fps": 30,
        "frame_budget_ms": 33.33,
        "levels": [lvl],
    }
    assert validate_benchmark_report(valid_report) == []

    # Catch broken old methodology (FPS 54.33 > 30 ceiling)
    bad_report = json.loads(json.dumps(valid_report))
    bad_report["levels"][0]["repetitions"][0]["sessions"][0]["throughput"]["encoded_fps"] = 54.33
    violations = validate_benchmark_report(bad_report)
    assert any("excede teto" in v for v in violations)


def test_r3_summarize_session_does_not_mask_rx_gt_sent_and_validator_flags_it() -> None:
    c = SessionCounters(
        session_idx=1,
        hardware_requested="libx264",
        target_fps=30,
        bitrate_kbps_requested=4000,
        queue_maxsize=2,
        warmup_s=1.0,
        configured_duration_s=10.0,
        effective_duration_s=10.0,
        frames_produced=300,
        frames_encoded=300,
        frames_sent=290,
        frames_received=295,  # anomaly: rx > sent
        bytes_encoded=5_000_000,
        bytes_sent=5_000_000,
        encode_latencies_ms=[5.0] * 300,
        codecs_seen=["libx264"],
    )
    sess = summarize_session(c)
    # Must NOT clamp received down to sent
    assert sess["frames"]["received"] == 295
    assert sess["frames"]["sent"] == 290
    assert sess["throughput"]["received_fps"] == 29.5

    rep = {
        "simulated": True,
        "status": "COMPLETED",
        "disclaimer": PHYSICAL_PS5_DISCLAIMER,
        "hardware_requested": "libx264",
        "target_fps": 30,
        "frame_budget_ms": 33.33,
        "levels": [
            {
                "n_sessions": 1,
                "repetitions": [
                    {
                        "repetition_idx": 1,
                        "effective_duration_s": 10.0,
                        "sessions": [sess],
                    }
                ],
            }
        ],
    }
    violations = validate_benchmark_report(rep)
    assert any("received > sent" in v for v in violations)


def test_r3_validator_flags_window_fallback_rx_match_mode() -> None:
    c = SessionCounters(
        session_idx=1,
        hardware_requested="libx264",
        target_fps=30,
        bitrate_kbps_requested=4000,
        queue_maxsize=2,
        warmup_s=1.0,
        configured_duration_s=10.0,
        effective_duration_s=10.0,
        frames_produced=300,
        frames_encoded=300,
        frames_sent=300,
        frames_received=300,
        bytes_encoded=5_000_000,
        bytes_sent=5_000_000,
        encode_latencies_ms=[5.0] * 300,
        codecs_seen=["libx264"],
        rx_match_mode="window_fallback",
    )
    sess = summarize_session(c)
    rep = {
        "simulated": True,
        "status": "COMPLETED",
        "disclaimer": PHYSICAL_PS5_DISCLAIMER,
        "hardware_requested": "libx264",
        "target_fps": 30,
        "frame_budget_ms": 33.33,
        "levels": [
            {
                "n_sessions": 1,
                "repetitions": [
                    {
                        "repetition_idx": 1,
                        "effective_duration_s": 10.0,
                        "sessions": [sess],
                    }
                ],
            }
        ],
    }
    violations = validate_benchmark_report(rep)
    assert any("window_fallback" in v for v in violations)


def test_r3_committed_v2_reports_pass_strict_validator() -> None:
    reports_dir = PERF_DIR / "reports"
    report_files = sorted(reports_dir.glob("agent_capacity_*fps.json"))
    assert len(report_files) == 4
    for path in report_files:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert validate_benchmark_report(data) == [], f"Violações inesperadas em {path.name}"


# ---------------------------------------------------------------------------
# 6b. R2: Fail-closed exit codes in main() (never false green)
# ---------------------------------------------------------------------------
def _fake_pool_cls(*_args: Any, **_kwargs: Any) -> Any:
    return SimpleNamespace(
        width=320,
        height=180,
        profile=SimpleNamespace(
            width=320,
            height=180,
            pool_size=8,
            luma_std=35.0,
            temporal_mad_mean=30.0,
            pool_ram_mb=1.0,
            generation_time_s=0.01,
            to_dict=lambda: {"profile_name": "mock"},
        ),
    )


def _ok_host_guard(**_kw: Any) -> dict[str, Any]:
    return {
        "cpu_pct": 10.0,
        "ram_pct": 40.0,
        "max_cpu_pct": 75.0,
        "max_ram_pct": 85.0,
        "nvenc_sessions": 0,
        "nvidia_smi_checked": True,
        "active_console_processes": [],
    }


@pytest.mark.parametrize(
    "report_override,expected_exit",
    [
        ({"status": "COMPLETED", "methodology_violations": [], "levels": []}, 0),
        ({"status": "COMPLETED", "methodology_violations": ["rx > sent"], "levels": []}, 1),
        ({"status": "DEGRADED_FALLBACK", "methodology_violations": [], "levels": []}, 1),
        ({"status": "FAIL", "methodology_violations": [], "levels": []}, 1),
        ({"status": "BLOCKED", "blocked_reason": "NVENC indisponível", "methodology_violations": [], "levels": []}, 2),
        (
            {
                "status": "COMPLETED",
                "methodology_violations": [],
                "levels": [{"n_sessions": 1, "encoder_status": "FALLBACK_TO_SOFTWARE"}],
            },
            1,
        ),
    ],
)
def test_r2_main_exit_code_matches_report_status(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    report_override: dict[str, Any],
    expected_exit: int,
) -> None:
    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.setattr(bench, "assert_host_ready_for_benchmark", _ok_host_guard)
    monkeypatch.setattr(bench, "GameplayFramePool", _fake_pool_cls)

    def fake_run_profile(**kw: Any) -> dict[str, Any]:
        base = {
            "profile_id": f"{kw['hardware_mode']}_{kw['fps']}fps",
            "hardware_requested": kw["hardware_mode"],
            "hardware_effective": kw["hardware_mode"],
            "target_fps": kw["fps"],
            "frame_budget_ms": frame_budget_ms(kw["fps"]),
            "status": "COMPLETED",
            "methodology_violations": [],
            "levels": [],
        }
        base.update(report_override)
        return base

    monkeypatch.setattr(bench, "run_profile_benchmark", fake_run_profile)
    monkeypatch.setattr(
        sys,
        "argv",
        ["test_agent_capacity_sim.py", "--max-sessions", "1", "--report-dir", str(tmp_path)],
    )
    assert bench.main() == expected_exit


def test_r2_main_compare_returns_nonzero_when_nvenc_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.setattr(bench, "assert_host_ready_for_benchmark", _ok_host_guard)
    monkeypatch.setattr(bench, "GameplayFramePool", _fake_pool_cls)

    def fake_run_profile(**kw: Any) -> dict[str, Any]:
        hw = kw["hardware_mode"]
        if hw == "nvenc":
            return {
                "profile_id": f"nvenc_{kw['fps']}fps",
                "hardware_requested": "nvenc",
                "hardware_effective": None,
                "blocked_reason": "Sem GPU",
                "target_fps": kw["fps"],
                "frame_budget_ms": frame_budget_ms(kw["fps"]),
                "status": "BLOCKED",
                "methodology_violations": [],
                "levels": [],
            }
        return {
            "profile_id": f"libx264_{kw['fps']}fps",
            "hardware_requested": "libx264",
            "hardware_effective": "libx264",
            "target_fps": kw["fps"],
            "frame_budget_ms": frame_budget_ms(kw["fps"]),
            "status": "COMPLETED",
            "methodology_violations": [],
            "levels": [],
        }

    monkeypatch.setattr(bench, "run_profile_benchmark", fake_run_profile)
    monkeypatch.setattr(
        sys,
        "argv",
        ["test_agent_capacity_sim.py", "--compare", "--max-sessions", "1", "--report-dir", str(tmp_path)],
    )
    assert bench.main() == 2


# ---------------------------------------------------------------------------
# 6c. R6: Pre-load fail-closed host pressure & active NVENC/console guard
# ---------------------------------------------------------------------------
def test_r6_host_guard_allows_clean_host_with_and_without_gpu() -> None:
    snap_gpu = bench.assert_host_ready_for_benchmark(
        cpu_sampler=lambda: 22.5,
        ram_sampler=lambda: 51.0,
        gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 5.0},
        nvidia_smi_available=lambda: True,
        process_iter=lambda: [{"pid": 999, "name": "explorer.exe", "cmdline": ["explorer.exe"]}],
        current_pid=100,
    )
    assert snap_gpu["cpu_pct"] == 22.5
    assert snap_gpu["ram_pct"] == 51.0
    assert snap_gpu["nvenc_sessions"] == 0
    assert snap_gpu["nvidia_smi_checked"] is True

    snap_cpu_only = bench.assert_host_ready_for_benchmark(
        cpu_sampler=lambda: 15.0,
        ram_sampler=lambda: 40.0,
        gpu_sampler=lambda: None,
        nvidia_smi_available=lambda: False,
        process_iter=lambda: [],
        current_pid=100,
    )
    assert snap_cpu_only["nvidia_smi_checked"] is False
    assert snap_cpu_only["nvenc_sessions"] == 0


def test_r6_host_guard_blocks_high_cpu_or_ram() -> None:
    with pytest.raises(SafetyError, match="CPU"):
        bench.assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 82.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="RAM"):
        bench.assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 20.0,
            ram_sampler=lambda: 90.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )


def test_r6_host_guard_blocks_active_nvenc_or_unreadable_nvidia_smi() -> None:
    with pytest.raises(SafetyError, match="NVENC"):
        bench.assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 1},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="nvidia-smi"):
        bench.assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: None,
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )

    with pytest.raises(SafetyError, match="nvenc_sessions"):
        bench.assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"gpu_util_pct": 10.0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
        )


@pytest.mark.parametrize(
    "proc_entry",
    [
        {"pid": 555, "name": "chiaki-ng.exe", "cmdline": ["C:\\chiaki\\chiaki-ng.exe"]},
        {"pid": 556, "name": "python.exe", "cmdline": ["python.exe", "-m", "consoleagent"]},
        {"pid": 557, "name": "python.exe", "cmdline": ["python.exe", "agent/consoleagent/server.py", "consoleagent.server"]},
    ],
)
def test_r6_host_guard_blocks_active_console_or_agent_process(proc_entry: dict[str, Any]) -> None:
    with pytest.raises(SafetyError, match="ConsoleAgent"):
        bench.assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 15.0,
            ram_sampler=lambda: 40.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [proc_entry],
            current_pid=100,
        )


def test_r6_host_guard_blocks_invalid_ceilings_and_main_returns_3(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(SafetyError, match="max_cpu_pct"):
        bench.assert_host_ready_for_benchmark(max_cpu_pct=99.0)
    with pytest.raises(SafetyError, match="max_ram_pct"):
        bench.assert_host_ready_for_benchmark(max_ram_pct=99.0)

    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    called = {"pool": False, "run": False}

    def fail_guard(**_kw: Any) -> dict[str, Any]:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] Pressão de CPU alta.")

    def fail_if_pool(*_a: Any, **_kw: Any) -> Any:
        called["pool"] = True
        raise AssertionError("GameplayFramePool não deveria ser alocado após bloqueio pré-carga")

    def fail_if_run(*_a: Any, **_kw: Any) -> Any:
        called["run"] = True
        raise AssertionError("run_profile_benchmark não deveria rodar após bloqueio pré-carga")

    monkeypatch.setattr(bench, "assert_host_ready_for_benchmark", fail_guard)
    monkeypatch.setattr(bench, "GameplayFramePool", fail_if_pool)
    monkeypatch.setattr(bench, "run_profile_benchmark", fail_if_run)
    monkeypatch.setattr(
        sys,
        "argv",
        ["test_agent_capacity_sim.py", "--max-sessions", "1", "--report-dir", str(tmp_path)],
    )
    assert bench.main() == 3
    assert called == {"pool": False, "run": False}


def test_r1_real_loopback_tests_have_perf_real_marker_and_opt_in_skip() -> None:
    for fn in (
        test_real_loopback_libx264_30fps_respects_pacing_and_realistic_bitrate,
        test_real_loopback_nvenc_60fps_or_explicitly_blocked,
    ):
        marks = [m.name for m in getattr(fn, "pytestmark", [])]
        assert "perf_real" in marks
        assert "skipif" in marks


# ---------------------------------------------------------------------------
# 7. Fail-closed safety guards
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "argv",
    [
        ["test_agent_capacity_sim.py", "--max-sessions", "0"],
        ["test_agent_capacity_sim.py", "--max-sessions", "99"],
        ["test_agent_capacity_sim.py", "--duration", "0"],
        ["test_agent_capacity_sim.py", "--duration", "999"],
        ["test_agent_capacity_sim.py", "--fps", "0"],
        ["test_agent_capacity_sim.py", "--fps", "240"],
        ["test_agent_capacity_sim.py", "--fps-list", "30,abc"],
        ["test_agent_capacity_sim.py", "--repeats", "0"],
        ["test_agent_capacity_sim.py", "--repeats", "99"],
        ["test_agent_capacity_sim.py", "--warmup", "-1"],
        ["test_agent_capacity_sim.py", "--cooldown", "-1"],
        ["test_agent_capacity_sim.py", "--queue-size", "0"],
        ["test_agent_capacity_sim.py", "--bitrate-kbps", "100"],
        ["test_agent_capacity_sim.py", "--hardware", "fake_gpu"],
    ],
)
def test_agent_cli_safety_guards_fail_closed(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.delenv("PERF_AGENT_MAX_SESSIONS", raising=False)
    monkeypatch.delenv("PERF_MAX_DURATION_S", raising=False)
    monkeypatch.setattr(sys, "argv", argv)
    assert bench.main() == 3


def test_agent_cli_blocks_without_opt_in_and_in_prod_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    monkeypatch.setattr(sys, "argv", ["test_agent_capacity_sim.py", "--max-sessions", "1"])
    assert bench.main() == 3

    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.setattr(bench, "_is_production_directory", lambda _p: True)
    assert bench.main() == 3

    with pytest.raises(SafetyError):
        normalize_hardware("invalid_encoder")


# ---------------------------------------------------------------------------
# 8. Real local aiortc loopback functional tests (explicit opt-in + perf_real)
# ---------------------------------------------------------------------------
@pytest.mark.perf_real
@_SKIP_WITHOUT_OPT_IN
def test_real_loopback_libx264_30fps_respects_pacing_and_realistic_bitrate(tmp_path: Path) -> None:
    assert_perf_opt_in()
    pool = GameplayFramePool(width=1280, height=720, pool_size=30, seed=264)
    rep = bench.run_profile_benchmark(
        hardware_mode="libx264",
        fps=30,
        max_sessions=1,
        duration_s=2.0,
        warmup_s=1.0,
        cooldown_s=0.2,
        repeats=1,
        bitrate_kbps=4000,
        preset="veryfast",
        queue_maxsize=2,
        seed=264,
        frame_pool=pool,
        report_dir=tmp_path,
        write_charts=True,
    )
    assert rep["status"] == "COMPLETED"
    assert rep["methodology_violations"] == []
    assert (tmp_path / "agent_capacity_libx264_30fps.json").exists()
    assert (tmp_path / "agent_fps_libx264_30fps.svg").exists()
    assert (tmp_path / "agent_encode_latency_libx264_30fps.svg").exists()

    lvl = rep["levels"][0]
    run = lvl["repetitions"][0]
    sess = run["sessions"][0]

    assert sess["codec_used"] == "libx264"
    assert sess["encoder_framerate_configured"] == 30.0
    assert sess["warmup_frames"]["produced"] >= 10
    assert sess["warmup_frames"]["encoded"] >= 5
    assert sess["frames"]["produced"] > 0
    assert sess["frames"]["encoded"] > 0
    assert sess["frames"]["sent"] > 0
    assert 0 <= sess["frames"]["received"] <= sess["frames"]["sent"] <= sess["frames"]["encoded"] <= sess["frames"]["produced"]
    assert sess["throughput"]["produced_fps"] <= 30.6
    assert sess["throughput"]["encoded_fps"] <= 30.6
    assert sess["throughput"]["received_fps"] <= 30.6
    assert sess["throughput"]["produced_fps"] >= 10.0
    # Realistic gameplay bitrate: well above the broken 0.051 Mbps static box, tolerant to host load
    assert sess["throughput"]["sent_bitrate_mbps"] >= 0.5
    assert run["ram_retained_delta_mb"] < 350.0


@pytest.mark.perf_real
@_SKIP_WITHOUT_OPT_IN
def test_real_loopback_nvenc_60fps_or_explicitly_blocked(tmp_path: Path) -> None:
    assert_perf_opt_in()
    bench.assert_host_ready_for_benchmark()
    probe = probe_nvenc_availability(
        encoder_for_fn=bench._load_encoder_for(),
        width=1280,
        height=720,
        fps=60,
        bitrate_kbps=4000,
    )
    pool = GameplayFramePool(width=1280, height=720, pool_size=30, seed=264)
    rep = bench.run_profile_benchmark(
        hardware_mode="nvenc",
        fps=60,
        max_sessions=1,
        duration_s=2.0,
        warmup_s=1.0,
        cooldown_s=0.2,
        repeats=1,
        bitrate_kbps=4000,
        preset="veryfast",
        queue_maxsize=2,
        seed=264,
        frame_pool=pool,
        report_dir=tmp_path,
        write_charts=False,
    )
    assert rep["methodology_violations"] == []

    if not probe["available"]:
        assert rep["status"] == "BLOCKED"
        assert rep["levels"] == []
        return

    assert rep["status"] == "COMPLETED"
    assert rep["hardware_effective"] == "h264_nvenc"
    sess = rep["levels"][0]["repetitions"][0]["sessions"][0]
    assert sess["codec_used"] == "h264_nvenc"
    assert sess["nvenc_effective"] is True
    assert sess["nvenc_fallback_to_software"] is False
    assert sess["encoder_framerate_configured"] == 60.0
    assert sess["frame_budget_ms"] == 16.67
    assert sess["frames"]["produced"] > 0
    assert sess["frames"]["encoded"] > 0
    assert sess["frames"]["sent"] > 0
    assert 0 <= sess["frames"]["received"] <= sess["frames"]["sent"] <= sess["frames"]["encoded"] <= sess["frames"]["produced"]
    assert sess["throughput"]["produced_fps"] <= 61.2
    assert sess["throughput"]["received_fps"] <= 61.2
    assert sess["throughput"]["produced_fps"] >= 15.0
    assert sess["throughput"]["sent_bitrate_mbps"] >= 0.5
