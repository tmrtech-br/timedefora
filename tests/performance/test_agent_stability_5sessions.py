"""Automated QA tests for Card #274: 5-session PS5 ConsoleAgent stability & resource recovery.

Covers:
- Fail-closed guards: PERF_QA_OPT_IN=1, helpers.agent_bench.assert_host_ready_for_benchmark,
  and PERF_STABILITY_LONG_AUTH gate for 30m/2h/4h/physical_5ps5 stages.
- Resource telemetry & leak detection: peers, _closing, asyncio tasks, threads, sockets/FDs,
  buffers, encoder instances, RSS/RAM, VRAM and NVENC sessions.
- 5-session rotation (open, active traffic, mid-session reconnect, close, reopen) verifying
  full post-cleanup recovery without unbounded growth.
- Stuck close / timeout failure simulations ensuring active references are not discarded
  prematurely and leaks/defects are detected and surfaced.
- 5-session privacy & audio isolation regression (spectral cross-talk, revocation, rotation,
  and multi-console loopback fallback risk characterization).
- Report generator & governance invariants (30min/2h/4h + 5-PS5 bench strictly BLOCKED).
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

PERF_DIR = Path(__file__).resolve().parent
REPO_ROOT = PERF_DIR.parent.parent
AGENT_DIR = REPO_ROOT / "agent"
for _p in (str(PERF_DIR), str(AGENT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent_stability import (  # noqa: E402
    BLOCKED_LONG_STAGE_STATUS,
    DEFAULT_JSON_REPORT_NAME,
    DEFAULT_MD_REPORT_NAME,
    LONG_STAGE_AUTH_ENV,
    PHYSICAL_BENCH_AUTH_ENV,
    ROTATION_PASS_QUALIFIER,
    ResourceBudget,
    ResourceSnapshot,
    assert_long_stage_authorized,
    assert_stability_opt_in,
    build_blocked_long_stages_matrix,
    check_host_readiness_for_stability,
    evaluate_resource_recovery,
    render_markdown_report,
    run_controlled_loopback_5sessions,
    run_five_session_audio_privacy_isolation_scenario,
    run_five_session_rotation_scenario,
    run_stability_suite,
    run_stuck_close_failure_scenario,
    sanitize_host_guard_reason,
    validate_stability_report,
)
from agent_stability import runner as stability_runner  # noqa: E402
from helpers.agent_bench import assert_host_ready_for_benchmark  # noqa: E402
from helpers.safety import SafetyError  # noqa: E402

_PERF_QA_OPT_IN_ENABLED = os.getenv("PERF_QA_OPT_IN", "").strip() == "1"


# ---------------------------------------------------------------------------
# 1. Fail-closed guards (PERF_QA_OPT_IN, host readiness, PERF_STABILITY_LONG_AUTH)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_val", [None, "", "0", "false", "true", "yes"])
def test_stability_opt_in_blocks_by_default(bad_val: str | None) -> None:
    env: dict[str, str] = {} if bad_val is None else {"PERF_QA_OPT_IN": bad_val}
    with pytest.raises(SafetyError, match="PERF_QA_OPT_IN=1"):
        assert_stability_opt_in(env)


def test_host_ready_guard_imported_from_helpers_agent_bench() -> None:
    snap = assert_host_ready_for_benchmark(
        cpu_sampler=lambda: 18.0,
        ram_sampler=lambda: 45.0,
        gpu_sampler=lambda: {"nvenc_sessions": 0, "gpu_util_pct": 0.0},
        nvidia_smi_available=lambda: True,
        process_iter=lambda: [{"pid": 9999, "name": "explorer.exe", "cmdline": ["explorer.exe"]}],
        current_pid=100,
    )
    assert snap["cpu_pct"] == 18.0
    assert snap["nvenc_sessions"] == 0

    with pytest.raises(SafetyError, match="ConsoleAgent"):
        assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 18.0,
            ram_sampler=lambda: 45.0,
            gpu_sampler=lambda: {"nvenc_sessions": 0},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [
                {"pid": 2000, "name": "python.exe", "cmdline": ["python.exe", "-m", "consoleagent"]}
            ],
            current_pid=100,
        )

    with pytest.raises(SafetyError, match="NVENC"):
        assert_host_ready_for_benchmark(
            cpu_sampler=lambda: 18.0,
            ram_sampler=lambda: 45.0,
            gpu_sampler=lambda: {"nvenc_sessions": 1},
            nvidia_smi_available=lambda: True,
            process_iter=lambda: [],
            current_pid=100,
        )


@pytest.mark.parametrize("stage", ["30m", "30min", "2h", "4h", "physical_5ps5"])
def test_long_stages_blocked_without_explicit_auth(stage: str) -> None:
    # Missing both opt-in and long auth
    with pytest.raises(SafetyError):
        assert_long_stage_authorized(stage, env={})

    # Opt-in present, but PERF_STABILITY_LONG_AUTH absent/false
    with pytest.raises(SafetyError, match=LONG_STAGE_AUTH_ENV):
        assert_long_stage_authorized(stage, env={"PERF_QA_OPT_IN": "1"})

    with pytest.raises(SafetyError, match=LONG_STAGE_AUTH_ENV):
        assert_long_stage_authorized(
            stage,
            env={"PERF_QA_OPT_IN": "1", LONG_STAGE_AUTH_ENV: "false"},
        )


def test_long_stage_duration_over_120s_also_requires_gate() -> None:
    with pytest.raises(SafetyError, match=LONG_STAGE_AUTH_ENV):
        assert_long_stage_authorized("short", duration_s=180, env={"PERF_QA_OPT_IN": "1"})

    ok = assert_long_stage_authorized(
        "30m",
        env={"PERF_QA_OPT_IN": "1", LONG_STAGE_AUTH_ENV: "30m"},
    )
    assert ok["authorized"] is True
    assert ok["duration_s"] == 1800

    # Wrong stage token must NOT authorize a longer stage
    with pytest.raises(SafetyError, match=LONG_STAGE_AUTH_ENV):
        assert_long_stage_authorized(
            "4h",
            env={"PERF_QA_OPT_IN": "1", LONG_STAGE_AUTH_ENV: "30m"},
        )

    # physical_5ps5 also requires PHYSICAL_BENCH_AUTH_ENV=1
    with pytest.raises(SafetyError, match=PHYSICAL_BENCH_AUTH_ENV):
        assert_long_stage_authorized(
            "physical_5ps5",
            env={"PERF_QA_OPT_IN": "1", LONG_STAGE_AUTH_ENV: "1"},
        )

    hw_ok = assert_long_stage_authorized(
        "physical_5ps5",
        env={"PERF_QA_OPT_IN": "1", LONG_STAGE_AUTH_ENV: "1", PHYSICAL_BENCH_AUTH_ENV: "1"},
    )
    assert hw_ok["authorized"] is True


@pytest.mark.parametrize("stage", ["30min", "30m", "2h", "4h", "physical_5ps5"])
def test_runner_cli_fails_closed_for_unauthorized_long_stages(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    async def _forbid_short_suite(**_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("Suíte curta não pode ser executada para etapa longa/física.")

    monkeypatch.setattr(stability_runner, "run_stability_suite", _forbid_short_suite)
    monkeypatch.delenv(LONG_STAGE_AUTH_ENV, raising=False)
    monkeypatch.delenv(PHYSICAL_BENCH_AUTH_ENV, raising=False)
    monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    assert stability_runner.main(["--stage", stage, "--no-write"]) == 3

    # Opt-in present, but PERF_STABILITY_LONG_AUTH still absent -> must also refuse fail-closed
    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    assert stability_runner.main(["--stage", stage, "--no-write"]) == 3


@pytest.mark.parametrize(
    "stage,auth_token,needs_hw",
    [
        ("30min", "30min", False),
        ("30m", "30m", False),
        ("2h", "2h", False),
        ("4h", "4h", False),
        ("physical_5ps5", "1", True),
    ],
)
def test_runner_cli_refuses_long_stages_without_running_short_suite_even_with_auth(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stage: str,
    auth_token: str,
    needs_hw: bool,
) -> None:
    called = False

    async def _forbid_short_suite(**_kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        raise AssertionError("Suíte curta não pode substituir etapa longa/física.")

    monkeypatch.setattr(stability_runner, "run_stability_suite", _forbid_short_suite)
    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    monkeypatch.setenv(LONG_STAGE_AUTH_ENV, auth_token)
    if needs_hw:
        monkeypatch.setenv(PHYSICAL_BENCH_AUTH_ENV, "1")
    else:
        monkeypatch.delenv(PHYSICAL_BENCH_AUTH_ENV, raising=False)

    rc = stability_runner.main(["--stage", stage, "--no-write"])
    err = capsys.readouterr().err
    assert rc == 4
    assert called is False
    assert "suíte curta" in err.lower()
    assert "BLOQUEADO" in err.upper()


# ---------------------------------------------------------------------------
# 2. Telemetry & leak detector unit assertions
# ---------------------------------------------------------------------------
def _snap(label: str, **overrides: Any) -> ResourceSnapshot:
    base = dict(
        label=label,
        ts_monotonic=100.0,
        peers_active=0,
        peers_closing=0,
        asyncio_tasks_total=1,
        threads_python=2,
        threads_os=6,
        open_sockets_inet=0,
        process_handles_or_fds=120,
        buffers_pending_frames=0,
        encoder_instances_alive=0,
        rss_mb=150.0,
        vram_used_mib=0.0,
        nvenc_sessions=0,
    )
    base.update(overrides)
    return ResourceSnapshot(**base)


def test_resource_recovery_passes_when_resources_return_to_baseline() -> None:
    baseline = _snap("baseline")
    post = [
        _snap("c1", rss_mb=154.0, process_handles_or_fds=124),
        _snap("c2", rss_mb=155.0, process_handles_or_fds=125),
        _snap("c3", rss_mb=155.2, process_handles_or_fds=124),
    ]
    res = evaluate_resource_recovery(baseline, post)
    assert res["passed"] is True
    assert res["violations"] == []


@pytest.mark.parametrize(
    "leak_kwargs,expected_match",
    [
        ({"peers_active": 1}, "peers_active"),
        ({"peers_closing": 1}, "peers_closing"),
        ({"asyncio_tasks_total": 3}, "tasks asyncio"),
        ({"threads_python": 4}, "threads Python"),
        ({"threads_os": 12}, "threads do SO"),
        ({"open_sockets_inet": 6}, "sockets inet"),
        ({"process_handles_or_fds": 250}, "handles/FDs"),
        ({"buffers_pending_frames": 3}, "buffers pendentes"),
        ({"encoder_instances_alive": 1}, "encoder"),
        ({"rss_mb": 220.0}, "RSS"),
        ({"vram_used_mib": 72.0}, "VRAM"),
        ({"nvenc_sessions": 1}, "NVENC"),
    ],
)
def test_resource_recovery_rejects_every_leak_category(
    leak_kwargs: dict[str, Any], expected_match: str
) -> None:
    baseline = _snap("baseline")
    leaked = _snap("after_close", **leak_kwargs)
    res = evaluate_resource_recovery(baseline, [leaked])
    assert res["passed"] is False
    assert any(expected_match in v for v in res["violations"])


def test_resource_recovery_flags_monotonic_rss_leak_slope() -> None:
    baseline = _snap("baseline", rss_mb=150.0)
    # Each cycle retains +10 MB -> slope +10 MB/cycle exceeds default 6 MB/cycle budget
    post = [
        _snap("c1", rss_mb=160.0),
        _snap("c2", rss_mb=170.0),
        _snap("c3", rss_mb=180.0),
    ]
    res = evaluate_resource_recovery(
        baseline,
        post,
        budget=ResourceBudget(max_rss_growth_mb=50.0, max_rss_slope_mb_per_cycle=6.0),
    )
    assert res["passed"] is False
    assert any("tendência monotônica" in v for v in res["violations"])


# ---------------------------------------------------------------------------
# 3. 5-session rotation scenario (real WebRtcHub + FrameReceiver + PresetH264 CPU)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_val", [None, "", "0", "false", "true"])
def test_five_session_rotation_blocks_without_opt_in(
    monkeypatch: pytest.MonkeyPatch, bad_val: str | None
) -> None:
    if bad_val is None:
        monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    else:
        monkeypatch.setenv("PERF_QA_OPT_IN", bad_val)
    with pytest.raises(SafetyError, match="PERF_QA_OPT_IN=1"):
        asyncio.run(run_five_session_rotation_scenario(num_sessions=5, cycles=1))


def test_five_session_rotation_blocks_when_host_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    with pytest.raises(SafetyError, match="ConsoleAgent"):
        asyncio.run(
            run_five_session_rotation_scenario(
                num_sessions=5,
                cycles=1,
                host_guard_kwargs={
                    "cpu_sampler": lambda: 12.0,
                    "ram_sampler": lambda: 40.0,
                    "gpu_sampler": lambda: {"nvenc_sessions": 0},
                    "nvidia_smi_available": lambda: True,
                    "process_iter": lambda: [
                        {"pid": 5555, "name": "python.exe", "cmdline": ["python.exe", "-m", "consoleagent"]}
                    ],
                    "current_pid": 100,
                },
            )
        )

    with pytest.raises(SafetyError, match="NVENC"):
        asyncio.run(
            run_five_session_rotation_scenario(
                num_sessions=5,
                cycles=1,
                host_guard_kwargs={
                    "cpu_sampler": lambda: 12.0,
                    "ram_sampler": lambda: 40.0,
                    "gpu_sampler": lambda: {"nvenc_sessions": 1},
                    "nvidia_smi_available": lambda: True,
                    "process_iter": lambda: [],
                    "current_pid": 100,
                },
            )
        )


@pytest.mark.skipif(
    not _PERF_QA_OPT_IN_ENABLED,
    reason="Cenário real/loopback de rotação exige PERF_QA_OPT_IN=1 e host livre (fail-closed).",
)
def test_five_session_rotation_recovers_all_resources() -> None:
    res = asyncio.run(
        run_five_session_rotation_scenario(
            num_sessions=5,
            cycles=3,
            include_mid_reconnect=True,
        )
    )
    assert res["num_sessions"] == 5
    assert res["cycles"] == 3
    assert res["sessions_opened_total"] == 18  # 3*5 + 3 reconnects
    assert res["reconnects_completed"] == 3
    assert res["passed"] is True, f"Violações de recuperação: {res['violations']}"

    final = res["recovery"]["final"]
    assert final["peers_active"] == 0
    assert final["peers_closing"] == 0
    assert final["buffers_pending_frames"] == 0
    assert final["encoder_instances_alive"] == 0
    assert res["reference_cycle_observation"]["senders_alive_after_final_gc"] == 0
    # Confirm real observe_sender cycle behavior was observed prior to GC
    assert res["reference_cycle_observation"]["senders_retained_before_gc_cumulative"] > 0


# ---------------------------------------------------------------------------
# 4. Stuck close / timeout failure scenario (reference preservation & bug repro)
# ---------------------------------------------------------------------------
def test_stuck_close_preserves_references_and_detects_leaks_and_disposal_bug() -> None:
    res = asyncio.run(run_stuck_close_failure_scenario())
    assert res["passed"] is True

    b2 = res["cases"]["b2_stuck_close_preserves_reference"]
    assert b2["confirm_closed_raised"] is True
    assert b2["reference_retained_in_closing"] is True
    assert b2["peers_closing_count"] == 1
    assert b2["leak_detector_flagged_violation"] is True

    # Real product defect in agent/consoleagent/webrtc.py:839-858 reproduced & recorded
    b3 = res["cases"]["b3_cached_failed_disposal_defect_repro"]
    assert b3["defect_reproduced"] is True
    assert b3["location"] == "agent/consoleagent/webrtc.py:839-858"
    assert b3["still_stuck_in_closing"] is True

    b5 = res["cases"]["b5_stuck_control_stop_preserves_peer"]
    assert b5["timeout_raised"] is True
    assert b5["peer_preserved_in_peers"] is True

    b6 = res["cases"]["b6_link_stop_preserves_device_and_connection_on_failure"]
    assert b6["direct_link_device_preserved"] is True
    assert b6["psn_link_connection_preserved"] is True


# ---------------------------------------------------------------------------
# 5. 5-session privacy & audio isolation regression
# ---------------------------------------------------------------------------
def test_five_session_audio_privacy_isolation_zero_crosstalk_and_revocation() -> None:
    res = asyncio.run(run_five_session_audio_privacy_isolation_scenario(num_sessions=5))
    assert res["passed"] is True, f"Violações de isolamento: {res['cross_talk_violations']}"
    assert len(res["per_session"]) == 5
    assert all(item["isolated"] for item in res["per_session"])
    assert res["revocation_guard"]["audio_track_blocked_on_revoke"] is True
    assert res["revocation_guard"]["rtp_transport_blocked_on_revoke"] is True
    assert res["revocation_guard"]["packets_sent_after_revoke"] == 0
    assert res["rotation_zero_bleed"]["passed"] is True
    assert res["rotation_zero_bleed"]["player2_initial_rms"] == 0.0
    # Real multi-console fallback risk in webrtc.py:755-764 characterized
    assert res["multi_console_fallback_risk"]["risk_confirmed"] is True


# ---------------------------------------------------------------------------
# 6. Controlled loopback fail-closed behavior when host is busy / ConsoleAgent active
# ---------------------------------------------------------------------------
def test_controlled_loopback_blocks_without_opt_in_or_when_consoleagent_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    with pytest.raises(SafetyError, match="PERF_QA_OPT_IN=1"):
        asyncio.run(run_controlled_loopback_5sessions(cycles=1))

    monkeypatch.setenv("PERF_QA_OPT_IN", "1")
    blocked = asyncio.run(
        run_controlled_loopback_5sessions(
            cycles=1,
            host_guard_kwargs={
                "cpu_sampler": lambda: 15.0,
                "ram_sampler": lambda: 40.0,
                "gpu_sampler": lambda: {"nvenc_sessions": 0},
                "nvidia_smi_available": lambda: True,
                "process_iter": lambda: [
                    {"pid": 5555, "name": "python.exe", "cmdline": ["python.exe", "-m", "consoleagent"]}
                ],
                "current_pid": 100,
            },
        )
    )
    assert blocked["status"] == "BLOCKED"
    assert blocked["gpu_load_executed"] is False
    assert "ConsoleAgent" in blocked["blocked_reason"]
    assert "5555" not in blocked["blocked_reason"]
    assert "pid=<anonimizado>" in blocked["blocked_reason"]


def test_host_guard_reason_anonymizes_numeric_pid() -> None:
    raw = "[BLOQUEADO POR SEGURANÇA] Processo ativo de console/ConsoleAgent detectado no host (pid=16064, name='python.exe')."
    sanitized = sanitize_host_guard_reason(raw)
    assert sanitized is not None
    assert "16064" not in sanitized
    assert "pid=<anonimizado>" in sanitized
    assert sanitize_host_guard_reason(None) is None


def test_check_host_readiness_helper_returns_blocked_dict_without_raising() -> None:
    probe = check_host_readiness_for_stability(
        raise_on_blocked=False,
        cpu_sampler=lambda: 90.0,
        ram_sampler=lambda: 40.0,
        gpu_sampler=lambda: {"nvenc_sessions": 0},
        nvidia_smi_available=lambda: True,
        process_iter=lambda: [],
    )
    assert probe["ready"] is False
    assert probe["status"] == "BLOCKED"
    assert "CPU" in probe["reason"]


# ---------------------------------------------------------------------------
# 7. Report generation & governance validator (30min/2h/4h/5-PS5 strictly BLOCKED)
# ---------------------------------------------------------------------------
def test_report_generation_and_blocked_stage_invariants(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    report = asyncio.run(
        run_stability_suite(
            cycles=2,
            num_sessions=5,
            attempt_controlled_loopback=True,
            report_dir=tmp_path,
            write_reports=True,
            host_guard_kwargs={
                "cpu_sampler": lambda: 12.0,
                "ram_sampler": lambda: 40.0,
                "gpu_sampler": lambda: {"nvenc_sessions": 0},
                "nvidia_smi_available": lambda: True,
                "process_iter": lambda: [],
                "current_pid": 100,
            },
        )
    )
    assert report["automated_scenarios_passed"] is True
    assert report["scenarios"]["five_session_rotation"]["status"] == "BLOCKED"
    assert report["scenarios"]["five_session_rotation"]["passed"] is None
    assert "PERF_QA_OPT_IN=1" in report["scenarios"]["five_session_rotation"]["blocked_reason"]
    assert report["report_violations"] == []

    json_file = tmp_path / DEFAULT_JSON_REPORT_NAME
    md_file = tmp_path / DEFAULT_MD_REPORT_NAME
    assert json_file.is_file()
    assert md_file.is_file()

    saved = json.loads(json_file.read_text(encoding="utf-8"))
    assert validate_stability_report(saved) == []
    md_text = md_file.read_text(encoding="utf-8")
    assert BLOCKED_LONG_STAGE_STATUS in md_text
    assert "30min" in md_text and "2h" in md_text and "4h" in md_text
    assert "bancada_fisica_5_ps5" in md_text
    assert "Comentário Pronto para o Trello" in md_text
    assert "agent/consoleagent/webrtc.py:836-862" in md_text

    # Governance check: validator MUST reject any report that fakes approval of blocked stages
    tampered = copy.deepcopy(saved)
    tampered["long_and_hardware_stages"][0]["approved"] = True
    tampered["long_and_hardware_stages"][0]["mock_approved"] = True
    violations = validate_stability_report(tampered)
    assert any("mock_approved" in v for v in violations)
    assert any("aprovada" in v for v in violations)
    assert len(build_blocked_long_stages_matrix()) == 4
    assert render_markdown_report(saved) == md_text


def test_committed_stability_reports_pass_strict_validator() -> None:
    reports_dir = PERF_DIR / "reports"
    json_path = reports_dir / DEFAULT_JSON_REPORT_NAME
    md_path = reports_dir / DEFAULT_MD_REPORT_NAME
    assert json_path.is_file(), f"Relatório JSON ausente: {json_path}"
    assert md_path.is_file(), f"Relatório Markdown ausente: {md_path}"

    data_text = json_path.read_text(encoding="utf-8")
    data = json.loads(data_text)
    assert validate_stability_report(data) == []
    assert data["automated_scenarios_passed"] is True
    assert data["consoleagent_readonly_audit"]["product_code_modified"] is False
    assert re.search(r"\bpid=\d+\b", data_text, re.IGNORECASE) is None

    # Governance validator must reject raw host PIDs in any report field
    leaked_pid = copy.deepcopy(data)
    leaked_pid["scenarios"]["controlled_loopback_5sessions"]["blocked_reason"] = (
        "[BLOQUEADO POR SEGURANÇA] ConsoleAgent detectado (pid=16064, name='python.exe')."
    )
    assert any("PID" in v for v in validate_stability_report(leaked_pid))

    md_text = md_path.read_text(encoding="utf-8")
    assert re.search(r"\bpid=\d+\b", md_text, re.IGNORECASE) is None
    assert BLOCKED_LONG_STAGE_STATUS in md_text
    assert "30min" in md_text and "2h" in md_text and "4h" in md_text
    assert "bancada_fisica_5_ps5" in md_text

    # R4: every rotation PASSOU/PASSED occurrence must carry explicit synthetic loopback qualifier
    rot = data["scenarios"]["five_session_rotation"]
    assert rot["status"] == f"PASSED ({ROTATION_PASS_QUALIFIER})"
    assert rot["result_qualifier"] == ROTATION_PASS_QUALIFIER
    assert f"**PASSOU ({ROTATION_PASS_QUALIFIER})**" in data["trello_comment_ready"]
    assert md_text.count(f"**PASSOU ({ROTATION_PASS_QUALIFIER})**") == 3
    for line in md_text.splitlines():
        if "Rotação 5 sessões" in line or "Status da rotação" in line:
            assert ROTATION_PASS_QUALIFIER in line
            assert "**PASSOU**" not in line

    # Validator must reject rotation report missing the synthetic loopback qualifier
    unqualified = copy.deepcopy(data)
    unqualified["scenarios"]["five_session_rotation"]["status"] = "PASSED"
    unqualified["scenarios"]["five_session_rotation"]["result_qualifier"] = ""
    assert any(ROTATION_PASS_QUALIFIER in v for v in validate_stability_report(unqualified))

    # Markdown report must stay 100% consistent with JSON rendering
    assert render_markdown_report(data).replace("\r\n", "\n") == md_text.replace("\r\n", "\n")
    assert stability_runner.build_trello_comment(data) == data["trello_comment_ready"]

    # R5: 30min, 2h, 4h and physical 5-PS5 bench must stay explicitly BLOCKED (never approved)
    assert data["hardware_validated"] is False
    assert data["long_windows_validated"] is False
    stages_by_name = {item["stage"]: item for item in data["long_and_hardware_stages"]}
    assert set(stages_by_name.keys()) == {"30min", "2h", "4h", "bancada_fisica_5_ps5"}
    for stage_name in ("30min", "2h", "4h", "bancada_fisica_5_ps5"):
        item = stages_by_name[stage_name]
        assert item["approved"] is False
        assert item["mock_approved"] is False
        assert item["status"] == BLOCKED_LONG_STAGE_STATUS

    # Validator must reject tampering of ANY of the 4 blocked stages or top-level validation flags
    for idx in range(4):
        tampered_stage = copy.deepcopy(data)
        tampered_stage["long_and_hardware_stages"][idx]["approved"] = True
        assert any("aprovada" in v for v in validate_stability_report(tampered_stage))
        tampered_status = copy.deepcopy(data)
        tampered_status["long_and_hardware_stages"][idx]["status"] = "PASSOU"
        assert any("BLOQUEADO" in v for v in validate_stability_report(tampered_status))

    tampered_hw = copy.deepcopy(data)
    tampered_hw["hardware_validated"] = True
    tampered_hw["long_windows_validated"] = True
    hw_violations = validate_stability_report(tampered_hw)
    assert any("hardware_validated" in v for v in hw_violations)
    assert any("long_windows_validated" in v for v in hw_violations)

