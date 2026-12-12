"""Card #270: deterministic, offline fault injection; no real media or sockets."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from streaming_lab.session_isolation import Injection, run_scenario, compare_scenarios


@pytest.mark.parametrize("target", range(5))
@pytest.mark.parametrize("kind", ["slow", "failure", "reconnect"])
def test_local_fault_does_not_cascade(target, kind):
    result = compare_scenarios(Injection(kind, target=target))
    assert result["unaffected_sessions_unchanged"]
    assert len(result["bystanders"]) == 4
    assert result["hardware_validated"] is False
    affected = result["injected"]["sessions"][target]
    assert affected["injections"] == 1
    if kind == "failure":
        assert affected["errors"] == 1
    elif kind == "reconnect":
        assert affected["generation"] == 2
        assert affected["frames"] < result["baseline"]["sessions"][target]["frames"]
    else:
        assert affected["latency_ms"]["max"] >= 600


def test_detector_rejects_shared_loop_stall_even_without_exceptions():
    result = compare_scenarios(Injection("loop_block"))
    assert not result["unaffected_sessions_unchanged"]
    for peer in result["bystanders"]:
        assert peer["delta_p99_ms"] > 0
        assert peer["freeze_count"] > 0
        assert peer["errors"] == 0
        assert peer["max_loop_lag_ms"] >= 600


def test_shared_executor_saturation_is_distinct_from_loop_stall():
    result = compare_scenarios(Injection("executor_slow"), executor_workers=1)
    assert not result["unaffected_sessions_unchanged"]
    assert all(p["max_executor_wait_ms"] > 500 for p in result["bystanders"])
    assert all(p["max_loop_lag_ms"] == 0 for p in result["bystanders"])


def test_spare_executor_capacity_contains_one_slow_job():
    result = compare_scenarios(Injection("executor_slow"), executor_workers=5)
    assert result["unaffected_sessions_unchanged"]


def test_report_is_repeatable_and_json_serializable():
    first = compare_scenarios(Injection("reconnect", target=3))
    assert first == compare_scenarios(Injection("reconnect", target=3))
    assert json.loads(json.dumps(first)) == first
    assert first["measurement_kind"] == "virtual_time_model"
    assert first["resource_measurements"] is None


def test_total_outage_includes_trailing_freeze_and_lost_frames():
    result = run_scenario(Injection("reconnect", at_ms=0, duration_ms=2000))
    target = result["sessions"][0]
    assert target["frames"] == 0
    assert target["loss_pct"] == 100
    assert target["freezes"]["count"] == 1
    assert target["latency_ms"]["p99"] is None


@pytest.mark.parametrize("kwargs", [
    {"kind": "unknown"}, {"kind": "slow", "target": -1},
    {"kind": "slow", "target": 5}, {"kind": "slow", "duration_ms": -1},
    {"kind": "slow", "at_ms": float("nan")},
    {"kind": "slow", "duration_ms": float("inf")},
])
def test_invalid_injection_rejected(kwargs):
    with pytest.raises(ValueError):
        Injection(**kwargs)


@pytest.mark.parametrize("kwargs", [
    {"executor_workers": 0}, {"executor_workers": 33},
    {"window_ms": 0}, {"window_ms": 10001}, {"period_ms": 0},
    {"window_ms": float("inf")}, {"period_ms": float("nan")},
])
def test_unbounded_or_invalid_runs_rejected(kwargs):
    with pytest.raises(ValueError):
        run_scenario(**kwargs)


def test_injection_outside_window_is_not_silently_accepted():
    with pytest.raises(ValueError):
        run_scenario(Injection("slow", at_ms=2000))


def test_injection_never_reached_by_a_frame_fails_closed():
    with pytest.raises(ValueError, match="not reached"):
        compare_scenarios(Injection("slow", at_ms=1999))


def test_no_frames_on_bystanders_never_reports_containment():
    result = compare_scenarios(Injection("loop_block", at_ms=0, duration_ms=2000))
    assert not result["unaffected_sessions_unchanged"]
    assert all(p["delta_p99_ms"] is None for p in result["bystanders"])
    assert all(p["freeze_count"] == 1 for p in result["bystanders"])


def test_offline_harness_cannot_open_real_resources(monkeypatch):
    import socket
    import subprocess
    import threading

    def forbidden(*args, **kwargs):
        raise AssertionError("offline harness attempted a real resource")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(threading.Thread, "start", forbidden)
    for kind in ["slow", "failure", "reconnect", "loop_block", "executor_slow"]:
        compare_scenarios(Injection(kind))
