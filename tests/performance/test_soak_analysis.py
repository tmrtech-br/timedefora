"""Unit and functional tests for progressive soak criteria, budgets, leak classification, integrity, and guards."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

PERF_DIR = Path(__file__).resolve().parent
if str(PERF_DIR) not in sys.path:
    sys.path.insert(0, str(PERF_DIR))

from config.settings import PerfConfig  # noqa: E402
from helpers import load_engine, metrics, safety  # noqa: E402
from helpers.safety import SafetyError  # noqa: E402
from helpers.soak_analysis import (  # noqa: E402
    MEASURED_STABLE_VUS_LIMIT,
    SOAK_PROFILES,
    analyze_soak_report,
    build_progressive_schedule_status,
    build_progressive_soak_stages,
    build_soak_budget,
    check_live_soak_early_stop,
    check_soak_window_stop_criteria,
    evaluate_db_integrity,
    snapshot_db_integrity,
)
from helpers.sys_monitor import SysMonitor  # noqa: E402
from soak import run_soak  # noqa: E402


def _soak_stage(
    name: str,
    *,
    vus: int = 15,
    duration_s: float = 300.0,
    p50_ms: float = 20.0,
    p95_ms: float = 70.0,
    p99_ms: float = 180.0,
    rps: float = 30.0,
    err_pct: float = 0.0,
    http_5xx: int = 0,
    total_requests: int = 9000,
    cpu_avg_pct: float = 40.0,
    cpu_peak_pct: float = 55.0,
    ram_peak_pct: float = 65.0,
    rss_start: float = 95.0,
    rss_end: float = 95.5,
    rss_peak: float = 96.0,
    priv_start: float = 80.0,
    priv_end: float = 80.5,
    threads_end: int = 24,
    handles_end: int = 450,
    close_wait: int = 0,
    disk_used_pct: float = 55.0,
    disk_free_gb: float = 80.0,
    watched_growth_mb: float = 0.2,
    db_end_conns: int = 10,
    db_peak_conns: int = 11,
    db_active_avg: float = 0.2,
    db_active_peak: int = 2,
    db_idle_in_tx: int = 0,
    db_waiting_lock: int = 0,
    db_deadlocks: int = 0,
    db_max_query_ms: float = 15.0,
    db_srv_util_pct: float = 7.5,
    db_active_pool_util_pct: float = 16.7,
    lag_p95_ms: float = 8.0,
    ping_p95_ms: float = 14.0,
    home_p95_ms: float = 80.0,
    home_p99_ms: float = 190.0,
) -> dict[str, Any]:
    return {
        "stage": name,
        "role": "recovery" if name.startswith("recovery") else "nominal",
        "vus": vus,
        "configured_duration_s": int(duration_s),
        "duration_s": duration_s,
        "interrupted": False,
        "overall": {
            "total_requests": total_requests,
            "rps": rps,
            "unexpected_error_rate_pct": err_pct,
            "http_500": http_5xx,
            "http_5xx_total": http_5xx,
            "p50_ms": p50_ms,
            "p95_ms": p95_ms,
            "p99_ms": p99_ms,
        },
        "endpoints": {
            "GET /net/ping": {"p95_ms": ping_p95_ms, "p99_ms": ping_p95_ms * 1.5},
            "GET /catalog/home": {"p95_ms": home_p95_ms, "p99_ms": home_p99_ms},
        },
        "sys_metrics": {
            "cpu_avg_pct": cpu_avg_pct,
            "cpu_peak_pct": cpu_peak_pct,
            "ram_peak_pct": ram_peak_pct,
            "proc_rss_start_mb": rss_start,
            "proc_rss_end_mb": rss_end,
            "proc_rss_delta_mb": round(rss_end - rss_start, 2),
            "proc_rss_peak_mb": rss_peak,
            "proc_private_start_mb": priv_start,
            "proc_private_end_mb": priv_end,
            "proc_threads_start": threads_end,
            "proc_threads_end": threads_end,
            "proc_threads_peak": threads_end,
            "proc_handles_start": handles_end,
            "proc_handles_end": handles_end,
            "proc_tcp_close_wait_peak": close_wait,
            "disk_used_peak_pct": disk_used_pct,
            "disk_free_min_gb": disk_free_gb,
            "watched_growth_mb": watched_growth_mb,
        },
        "db_metrics": {
            "max_connections": 150,
            "app_pool_size": 12,
            "start_total_connections": db_end_conns,
            "end_total_connections": db_end_conns,
            "peak_total_connections": db_peak_conns,
            "avg_active_connections": db_active_avg,
            "peak_active_connections": db_active_peak,
            "peak_idle_in_tx": db_idle_in_tx,
            "peak_waiting_lock": db_waiting_lock,
            "delta_deadlocks": db_deadlocks,
            "max_active_query_ms": db_max_query_ms,
            "server_conn_utilization_peak_pct": db_srv_util_pct,
            "active_pool_utilization_peak_pct": db_active_pool_util_pct,
        },
        "loop_metrics": {
            "samples_count": 500,
            "event_loop_lag_avg_ms": round(lag_p95_ms * 0.4, 2),
            "event_loop_lag_p95_ms": lag_p95_ms,
            "event_loop_lag_p99_ms": round(lag_p95_ms * 1.4, 2),
            "event_loop_lag_max_ms": round(lag_p95_ms * 2.0, 2),
            "in_flight_peak": 6,
            "in_flight_avg": 1.8,
        },
    }


@pytest.fixture
def clean_soak_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        *safety.PROXY_ENV_VARS,
        *safety.FORBIDDEN_CREDENTIAL_ENV_VARS,
        *safety.SECRET_KEY_ENV_VARS,
        "PERF_MAX_VUS",
        "PERF_MAX_RPS",
        "PERF_MAX_DURATION_S",
        "PERF_MAX_REQUESTS",
        "PERF_MAX_VU_SECONDS",
        "PERF_MAX_COST_BRL",
        "PERF_SOAK_LONG_AUTH",
    ):
        monkeypatch.delenv(var, raising=False)
    for k, v in {
        "PERF_QA_OPT_IN": "1",
        "APP_ENV": "test",
        "PAYMENT_PROVIDER": "simulated",
        "EMAIL_PROVIDER": "dev",
        "PERF_BASE_URL": "http://127.0.0.1:8019",
        "PERF_FRONTEND_URL": "http://127.0.0.1:3019",
        "PERF_DATABASE_URL": "postgresql://postgres@127.0.0.1:5439/locaplay_perf_test",
    }.items():
        monkeypatch.setenv(k, v)


# ---------------------------------------------------------------------------
# 1. Perfis progressivos, orçamento pré-execução e fail-closed CLI guards
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("profile", ["30m", "2h", "4h"])
def test_progressive_profiles_structure_and_budget_fit_absolute_caps(profile: str) -> None:
    spec = SOAK_PROFILES[profile]
    stages = build_progressive_soak_stages(profile)
    assert len(stages) == spec["windows"] + 1
    assert stages[-1]["name"] == "recovery_post_soak"
    assert stages[-1]["role"] == "recovery"
    assert stages[0]["vus"] < MEASURED_STABLE_VUS_LIMIT

    ceilings = spec["required_env_ceilings"]
    cfg = PerfConfig(
        max_vus_limit=ceilings["PERF_MAX_VUS"],
        max_rps_limit=float(ceilings["PERF_MAX_RPS"]),
        max_duration_s_limit=ceilings["PERF_MAX_DURATION_S"],
        max_vu_seconds_limit=ceilings["PERF_MAX_VU_SECONDS"],
        max_requests_limit=ceilings["PERF_MAX_REQUESTS"],
    )
    limits = safety.assert_safe_load_limits(stages, cfg)
    assert limits["total_duration_s"] <= safety.ABSOLUTE_MAX_DURATION_S

    budget = build_soak_budget(stages, cfg, profile=profile, app_pool_size=12, cooldown_s=spec["cooldown_s"])
    assert budget["profile"] == profile
    assert budget["load_below_stable_limit"] is True
    assert budget["has_recovery_stage"] is True
    assert budget["stop_criteria"]["db_deadlocks_max"] == 0
    assert budget["stop_criteria"]["rss_growth_per_window_mb"] > 0
    assert budget["stop_criteria"]["disk_free_min_gb"] > 0
    assert budget["stop_criteria_role"] == "emergency_circuit_breaker"
    assert budget["post_run_classifier_thresholds"]["memory_suspected_leak"]["exit_code"] == 1
    assert budget["post_run_classifier_thresholds"]["profile_missing_telemetry_status"] == "INCONCLUSIVO"


@pytest.mark.parametrize("profile", ["30m", "2h", "4h"])
def test_profile_cli_blocked_under_default_low_ceilings(
    clean_soak_env: None, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    called = False

    async def fail_if_called(**_kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(run_soak, "run_suite", fail_if_called)
    monkeypatch.setattr(sys, "argv", ["run_soak.py", "--profile", profile])
    assert run_soak.main() == 3
    assert called is False


def test_progressive_schedule_never_marks_unexecuted_windows_approved() -> None:
    sched = build_progressive_schedule_status(
        "30m", executed_status="passed", overall_classification="ESTAVEL"
    )
    assert sched["30m"]["status"] == "EXECUTADO"
    assert sched["30m"]["approved"] is True
    for pending_key in ("2h", "4h"):
        assert sched[pending_key]["status"] == "PENDENTE / AGUARDANDO JANELA AUTORIZADA"
        assert sched[pending_key]["approved"] is False
        assert sched[pending_key]["evaluation_status"] == "not_executed"


# ---------------------------------------------------------------------------
# 2. Critérios de parada por janela e early-stop intra-janela
# ---------------------------------------------------------------------------
def test_window_stop_criteria_triggers_all_dimensions() -> None:
    cfg = PerfConfig()
    w1 = _soak_stage("soak_window_1", p95_ms=110.0, p99_ms=220.0, rss_start=95.0, rss_end=96.0)

    # Healthy window -> zero stop reasons
    w2_ok = _soak_stage("soak_window_2", p95_ms=120.0, p99_ms=250.0, rss_start=96.0, rss_end=97.0)
    assert check_soak_window_stop_criteria(w2_ok, [w1], cfg) == []

    # Fast baseline below degradation floor should NOT false-trigger even if ratio >= 2.5x
    w1_fast = _soak_stage("soak_window_1", p95_ms=20.0, p99_ms=40.0)
    w2_still_fast = _soak_stage("soak_window_2", p95_ms=60.0, p99_ms=150.0)
    assert check_soak_window_stop_criteria(w2_still_fast, [w1_fast], cfg) == []

    # Trigger each critical criterion independently
    breach_cases = [
        ("erro", _soak_stage("soak_window_2", err_pct=1.5), "Taxa de erro inesperado"),
        ("5xx", _soak_stage("soak_window_2", http_5xx=6), "HTTP 5xx"),
        ("p95_deg", _soak_stage("soak_window_2", p95_ms=320.0), "Degradação P95"),
        ("p99_deg", _soak_stage("soak_window_2", p99_ms=700.0), "Degradação P99"),
        ("rss_win", _soak_stage("soak_window_2", rss_start=96.0, rss_end=155.0), "Crescimento de RSS na janela"),
        ("rss_cum", _soak_stage("soak_window_2", rss_start=340.0, rss_end=355.0), "Crescimento acumulado de RSS"),
        ("rss_peak", _soak_stage("soak_window_2", rss_peak=1100.0), "RSS pico"),
        ("deadlock", _soak_stage("soak_window_2", db_deadlocks=1), "Deadlocks"),
        ("idle_tx", _soak_stage("soak_window_2", db_idle_in_tx=4), "idle in transaction"),
        ("lock", _soak_stage("soak_window_2", db_waiting_lock=6), "aguardando lock"),
        ("pool_srv", _soak_stage("soak_window_2", db_srv_util_pct=96.0), "Esgotamento de conexões"),
        ("pool_act", _soak_stage("soak_window_2", db_active_pool_util_pct=96.0), "Saturação ativa do pool"),
        ("lag", _soak_stage("soak_window_2", lag_p95_ms=300.0), "Event loop lag P95"),
        ("ping", _soak_stage("soak_window_2", ping_p95_ms=600.0), "/net/ping P95"),
        ("cw", _soak_stage("soak_window_2", close_wait=60), "CLOSE_WAIT"),
        ("disk_pct", _soak_stage("soak_window_2", disk_used_pct=95.0), "Uso de disco"),
        ("disk_free", _soak_stage("soak_window_2", disk_free_gb=1.2), "Espaço livre em disco"),
        ("log_win", _soak_stage("soak_window_2", watched_growth_mb=220.0), "Crescimento de logs/disco na janela"),
        ("cpu_avg", _soak_stage("soak_window_2", cpu_avg_pct=91.0), "CPU média sustentada"),
        ("ram", _soak_stage("soak_window_2", ram_peak_pct=94.0), "RAM pico"),
    ]
    for label, stage_bad, expected_substr in breach_cases:
        reasons = check_soak_window_stop_criteria(stage_bad, [w1], cfg)
        assert any(expected_substr in r for r in reasons), f"{label} expected {expected_substr!r}, got {reasons}"

    # Cumulative log growth check
    reasons_cum_log = check_soak_window_stop_criteria(
        _soak_stage("soak_window_2", watched_growth_mb=60.0),
        [w1],
        cfg,
        cumulative_log_growth_mb=460.0,
    )
    assert any("Crescimento acumulado de logs/disco" in r for r in reasons_cum_log)


def test_live_early_stop_anti_flapping_and_immediate_triggers() -> None:
    cfg = PerfConfig()
    # Single transient host CPU/RAM spike should NOT abort
    single_spike = check_live_soak_early_stop(
        sys_samples=[{"cpu_pct": 98.0, "ram_pct": 95.0, "disk_free_gb": 50.0, "disk_used_pct": 50.0}],
        db_samples=[],
        total_requests=100,
        unexpected_errors=0,
        http_5xx=0,
        loop_lag_samples_ms=[5.0] * 25,
        cfg=cfg,
    )
    assert single_spike == []

    # 3 consecutive host CPU spikes DO abort
    sustained_spike = check_live_soak_early_stop(
        sys_samples=[
            {"cpu_pct": 97.0, "ram_pct": 70.0, "disk_free_gb": 50.0, "disk_used_pct": 50.0},
            {"cpu_pct": 98.0, "ram_pct": 70.0, "disk_free_gb": 50.0, "disk_used_pct": 50.0},
            {"cpu_pct": 99.0, "ram_pct": 70.0, "disk_free_gb": 50.0, "disk_used_pct": 50.0},
        ],
        db_samples=[],
        total_requests=100,
        unexpected_errors=0,
        http_5xx=0,
        loop_lag_samples_ms=[5.0] * 25,
        cfg=cfg,
    )
    assert any("CPU do host" in r for r in sustained_spike)

    # Deadlock + critical disk free abort immediately on 1st sample
    immediate = check_live_soak_early_stop(
        sys_samples=[{"cpu_pct": 40.0, "ram_pct": 60.0, "disk_free_gb": 0.9, "disk_used_pct": 96.0}],
        db_samples=[{"delta_deadlocks": 1, "idle_in_tx": 0, "server_conn_utilization_pct": 10.0}],
        total_requests=50,
        unexpected_errors=6,
        http_5xx=6,
        loop_lag_samples_ms=[],
        cfg=cfg,
    )
    assert any("Deadlock" in r for r in immediate)
    assert any("Espaço livre em disco" in r for r in immediate)
    assert any("HTTP 5xx" in r for r in immediate)

    # Transient sub-second in-flight idle_in_tx (stuck_idle_in_tx=0) must NOT false-trigger early-stop
    transient_tx = check_live_soak_early_stop(
        sys_samples=[{"cpu_pct": 30.0, "ram_pct": 60.0, "disk_free_gb": 50.0, "disk_used_pct": 50.0}],
        db_samples=[{"delta_deadlocks": 0, "idle_in_tx": 7, "stuck_idle_in_tx": 0, "server_conn_utilization_pct": 10.0}],
        total_requests=100,
        unexpected_errors=0,
        http_5xx=0,
        loop_lag_samples_ms=[5.0] * 25,
        cfg=cfg,
    )
    assert transient_tx == []

    # Genuine stuck (>5s) idle_in_tx MUST abort immediately
    stuck_tx = check_live_soak_early_stop(
        sys_samples=[{"cpu_pct": 30.0, "ram_pct": 60.0, "disk_free_gb": 50.0, "disk_used_pct": 50.0}],
        db_samples=[{"delta_deadlocks": 0, "idle_in_tx": 5, "stuck_idle_in_tx": 4, "server_conn_utilization_pct": 10.0}],
        total_requests=100,
        unexpected_errors=0,
        http_5xx=0,
        loop_lag_samples_ms=[5.0] * 25,
        cfg=cfg,
    )
    assert any("stuck_idle_in_tx" in r for r in stuck_tx)


# ---------------------------------------------------------------------------
# 3. Classificação objetiva de vazamentos, estabilidade, recuperação e integridade
# ---------------------------------------------------------------------------
def test_soak_analysis_classifies_stable_run_with_recovery_and_integrity() -> None:
    cfg = PerfConfig()
    stages = [
        _soak_stage(f"soak_window_{i}", rss_start=95.0, rss_end=95.5 + i * 0.2, priv_end=80.0 + i * 0.2)
        for i in range(1, 7)
    ]
    stages.append(_soak_stage("recovery_post_soak", vus=5, duration_s=60.0, p95_ms=55.0, p99_ms=130.0))
    integrity = {"passed": True, "checks": [], "anomalies": []}

    sa = analyze_soak_report(stages, cfg, integrity=integrity)
    assert sa["overall_classification"] == "ESTAVEL"
    assert sa["classifications"]["memory_leak"]["status"] == "NO_LEAK"
    assert sa["classifications"]["db_connection_leak"]["status"] == "NO_LEAK"
    assert sa["classifications"]["resource_handle_leak"]["status"] == "NO_LEAK"
    assert sa["classifications"]["latency_stability"]["status"] == "STABLE"
    assert sa["classifications"]["event_loop_stability"]["status"] == "STABLE"
    assert sa["classifications"]["disk_log_stability"]["status"] == "STABLE"
    assert sa["classifications"]["recovery_post_load"]["status"] == "PASSED"
    assert sa["classifications"]["data_integrity"]["status"] == "PASSED"
    assert sa["bug_0093_signal"]["detected"] is False


def test_soak_analysis_detects_confirmed_memory_leak_and_fails_evaluation() -> None:
    cfg = PerfConfig()
    # Monotonic RSS leak: +15 MB every window (+75 MB total across 5 windows)
    stages = [
        _soak_stage(
            f"soak_window_{i}",
            rss_start=100.0 + (i - 1) * 15.0,
            rss_end=100.0 + i * 15.0,
            rss_peak=102.0 + i * 15.0,
            priv_start=85.0 + (i - 1) * 14.0,
            priv_end=85.0 + i * 14.0,
        )
        for i in range(1, 6)
    ]
    report = {
        "suite": "soak",
        "aborted_reasons": [],
        "stages": stages,
    }
    ev = metrics.evaluate_suite_report("soak", report, cfg)
    assert ev["soak_analysis"]["classifications"]["memory_leak"]["status"] == "CONFIRMED_LEAK"
    assert ev["soak_analysis"]["overall_classification"] == "VAZAMENTO_CONFIRMADO"
    # Confirmed leak MUST NOT produce false green
    assert ev["exit_code"] == 1
    assert ev["status"] == "failed"


def test_soak_analysis_detects_watch_drift_and_bug_0093_signal() -> None:
    cfg = PerfConfig()
    # Mild RSS drift (+7 MB total) -> WATCH / ESTAVEL_COM_OBSERVACOES
    mild_stages = [
        _soak_stage(f"soak_window_{i}", rss_start=95.0 + (i - 1) * 1.4, rss_end=95.0 + i * 1.4)
        for i in range(1, 6)
    ]
    sa_mild = analyze_soak_report(mild_stages, cfg)
    assert sa_mild["classifications"]["memory_leak"]["status"] == "WATCH"
    assert sa_mild["overall_classification"] == "ESTAVEL_COM_OBSERVACOES"

    # Web catalog latency degradation -> BUG-0093 signal
    deg_stages = [
        _soak_stage("soak_window_1", p95_ms=100.0, home_p95_ms=120.0),
        _soak_stage("soak_window_2", p95_ms=260.0, home_p95_ms=340.0),
        _soak_stage("soak_window_3", p95_ms=540.0, home_p95_ms=610.0),
    ]
    sa_deg = analyze_soak_report(deg_stages, cfg)
    assert sa_deg["classifications"]["latency_stability"]["status"] == "DEGRADED"
    assert sa_deg["bug_0093_signal"]["detected"] is True
    assert sa_deg["bug_0093_signal"]["web_catalog_p95_peak_ms"] == 610.0


def test_soak_analysis_detects_handle_and_db_leaks_and_recovery_failure() -> None:
    cfg = PerfConfig()
    stages = [
        _soak_stage("soak_window_1", handles_end=400, close_wait=0),
        _soak_stage("soak_window_2", handles_end=500, close_wait=5),
        _soak_stage("soak_window_3", handles_end=620, close_wait=15),
        _soak_stage("recovery_post_soak", vus=5, p95_ms=620.0, rss_start=110.0, rss_end=130.0),
    ]
    sa = analyze_soak_report(stages, cfg)
    assert sa["classifications"]["resource_handle_leak"]["status"] == "CONFIRMED_LEAK"
    assert sa["classifications"]["recovery_post_load"]["status"] == "FAILED"
    assert sa["overall_classification"] == "VAZAMENTO_CONFIRMADO"


def test_r1_fail_closed_for_not_measured_and_not_executed_under_profile() -> None:
    cfg = PerfConfig()
    full_stages = [
        _soak_stage(f"soak_window_{i}", rss_start=95.0, rss_end=95.2, priv_end=80.2)
        for i in range(1, 4)
    ] + [_soak_stage("recovery_post_soak", vus=5, duration_s=60.0, p95_ms=55.0, p99_ms=130.0)]
    integrity_ok = {"passed": True, "checks": [], "anomalies": []}

    # Complete telemetry under --profile 30m -> ESTAVEL + exit 0
    rep_ok = {
        "suite": "soak",
        "aborted_reasons": [],
        "soak_budget": {"profile": "30m"},
        "stages": full_stages,
        "integrity": integrity_ok,
    }
    ev_ok = metrics.evaluate_suite_report("soak", rep_ok, cfg)
    assert ev_ok["soak_analysis"]["overall_classification"] == "ESTAVEL"
    assert ev_ok["exit_code"] == 0
    assert ev_ok["status"] == "passed"

    # 1) memory NOT_MEASURED (e.g. missing --target-pid) -> INCONCLUSIVO + exit 1
    no_mem_stages = [dict(st, sys_metrics={k: v for k, v in st["sys_metrics"].items() if not k.startswith("proc_rss") and not k.startswith("proc_private")}) for st in full_stages]
    rep_no_mem = {**rep_ok, "stages": no_mem_stages}
    ev_no_mem = metrics.evaluate_suite_report("soak", rep_no_mem, cfg)
    assert ev_no_mem["soak_analysis"]["classifications"]["memory_leak"]["status"] == "NOT_MEASURED"
    assert ev_no_mem["soak_analysis"]["overall_classification"] == "INCONCLUSIVO"
    assert ev_no_mem["status"] == "inconclusive"
    assert ev_no_mem["passed"] is False
    assert ev_no_mem["exit_code"] == 1

    # 2) resource/handles NOT_MEASURED -> INCONCLUSIVO + exit 1
    no_res_stages = [dict(st, sys_metrics={k: v for k, v in st["sys_metrics"].items() if not k.startswith("proc_threads") and not k.startswith("proc_handles")}) for st in full_stages]
    ev_no_res = metrics.evaluate_suite_report("soak", {**rep_ok, "stages": no_res_stages}, cfg)
    assert ev_no_res["soak_analysis"]["classifications"]["resource_handle_leak"]["status"] == "NOT_MEASURED"
    assert ev_no_res["soak_analysis"]["overall_classification"] == "INCONCLUSIVO"
    assert ev_no_res["exit_code"] == 1

    # 3) integrity NOT_EXECUTED (e.g. --skip-integrity) -> INCONCLUSIVO + exit 1
    rep_no_int = {k: v for k, v in rep_ok.items() if k != "integrity"}
    ev_no_int = metrics.evaluate_suite_report("soak", rep_no_int, cfg)
    assert ev_no_int["soak_analysis"]["classifications"]["data_integrity"]["status"] == "NOT_EXECUTED"
    assert ev_no_int["soak_analysis"]["overall_classification"] == "INCONCLUSIVO"
    assert ev_no_int["exit_code"] == 1

    # 4) recovery NOT_EXECUTED (e.g. --no-recovery) -> INCONCLUSIVO + exit 1
    no_rec_stages = [st for st in full_stages if not st["stage"].startswith("recovery")]
    ev_no_rec = metrics.evaluate_suite_report("soak", {**rep_ok, "stages": no_rec_stages}, cfg)
    assert ev_no_rec["soak_analysis"]["classifications"]["recovery_post_load"]["status"] == "NOT_EXECUTED"
    assert ev_no_rec["soak_analysis"]["overall_classification"] == "INCONCLUSIVO"
    assert ev_no_rec["exit_code"] == 1


def test_r1_fail_closed_for_recovery_failed_suspected_leak_and_degradation() -> None:
    cfg = PerfConfig()
    integrity_ok = {"passed": True, "checks": [], "anomalies": []}

    # 1) recovery FAILED even when P95/P99 are within nominal limits (e.g. RSS keeps rising >15 MB in recovery)
    rec_fail_stages = [
        _soak_stage(f"soak_window_{i}", rss_start=95.0, rss_end=95.2) for i in range(1, 4)
    ] + [_soak_stage("recovery_post_soak", vus=5, p95_ms=80.0, p99_ms=150.0, rss_start=95.2, rss_end=115.0)]
    ev_rec_fail = metrics.evaluate_suite_report(
        "soak",
        {"suite": "soak", "aborted_reasons": [], "soak_budget": {"profile": "30m"}, "stages": rec_fail_stages, "integrity": integrity_ok},
        cfg,
    )
    assert ev_rec_fail["soak_analysis"]["classifications"]["recovery_post_load"]["status"] == "FAILED"
    assert ev_rec_fail["soak_analysis"]["overall_classification"] == "DEGRADACAO_DETECTADA"
    assert ev_rec_fail["status"] == "failed"
    assert ev_rec_fail["exit_code"] == 1

    # 2) SUSPECTED_LEAK (slope >= 2 MB/window and delta >= 15 MB, below CONFIRMED_LEAK threshold) -> exit 1
    suspected_stages = [
        _soak_stage(
            f"soak_window_{i}",
            rss_start=100.0 + (i - 1) * 4.0,
            rss_end=100.0 + i * 4.0,
            rss_peak=101.0 + i * 4.0,
            priv_start=85.0 + (i - 1) * 4.0,
            priv_end=85.0 + i * 4.0,
        )
        for i in range(1, 6)
    ] + [_soak_stage("recovery_post_soak", vus=5, rss_start=120.0, rss_end=120.5)]
    ev_suspect = metrics.evaluate_suite_report(
        "soak",
        {"suite": "soak", "aborted_reasons": [], "soak_budget": {"profile": "30m"}, "stages": suspected_stages, "integrity": integrity_ok},
        cfg,
    )
    assert ev_suspect["soak_analysis"]["classifications"]["memory_leak"]["status"] == "SUSPECTED_LEAK"
    assert ev_suspect["soak_analysis"]["overall_classification"] == "DEGRADACAO_DETECTADA"
    assert ev_suspect["status"] == "failed"
    assert ev_suspect["exit_code"] == 1

    # 3) DEGRADACAO_DETECTADA via latency drift (P95 ratio >= 1.5x and > 150ms, still below 500ms nominal cap) -> exit 1
    deg_stages = [
        _soak_stage("soak_window_1", p95_ms=80.0, p99_ms=160.0),
        _soak_stage("soak_window_2", p95_ms=130.0, p99_ms=260.0),
        _soak_stage("soak_window_3", p95_ms=180.0, p99_ms=340.0),
        _soak_stage("recovery_post_soak", vus=5, p95_ms=80.0, p99_ms=160.0),
    ]
    ev_deg = metrics.evaluate_suite_report(
        "soak",
        {"suite": "soak", "aborted_reasons": [], "soak_budget": {"profile": "30m"}, "stages": deg_stages, "integrity": integrity_ok},
        cfg,
    )
    assert ev_deg["soak_analysis"]["classifications"]["latency_stability"]["status"] == "DEGRADED"
    assert ev_deg["soak_analysis"]["overall_classification"] == "DEGRADACAO_DETECTADA"
    assert ev_deg["status"] == "failed"
    assert ev_deg["exit_code"] == 1


def test_r2_short_window_no_leak_reports_statistical_sensitivity_caveat() -> None:
    cfg = PerfConfig()
    stages_30m = [_soak_stage(f"soak_window_{i}", duration_s=300.0, rss_start=86.0, rss_end=85.8) for i in range(1, 7)]
    stages_30m.append(_soak_stage("recovery_post_soak", vus=5, duration_s=60.0))
    sa_30m = analyze_soak_report(stages_30m, cfg, integrity={"passed": True}, profile="30m")
    mem_30m = sa_30m["classifications"]["memory_leak"]
    assert mem_30m["status"] == "NO_LEAK"
    assert "sem vazamento detectável acima do limiar estatístico" in mem_30m["reason"].lower()
    assert "2h/4h" in mem_30m["reason"]
    assert "10 mb/h" in mem_30m["reason"].lower()
    assert mem_30m["sensitivity_mb_per_hour"]["statistical_power"] == "limited_short_window"
    assert mem_30m["sensitivity_mb_per_hour"]["suspected_leak_min_mb_per_hour"] == pytest.approx(30.0, abs=0.5)

    stages_2h = [_soak_stage(f"soak_window_{i}", duration_s=600.0, rss_start=86.0, rss_end=86.1) for i in range(1, 13)]
    stages_2h.append(_soak_stage("recovery_post_soak", vus=5, duration_s=120.0))
    sa_2h = analyze_soak_report(stages_2h, cfg, integrity={"passed": True}, profile="2h")
    mem_2h = sa_2h["classifications"]["memory_leak"]
    assert mem_2h["status"] == "NO_LEAK"
    assert mem_2h["sensitivity_mb_per_hour"]["statistical_power"] == "adequate"
    assert mem_2h["sensitivity_mb_per_hour"]["suspected_leak_min_mb_per_hour"] == pytest.approx(7.5, abs=0.5)


def test_r3_login_pool_reads_lp_csrf_and_vu_loop_executes_put_favorites(
    clean_soak_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_puts: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/auth/login":
            return httpx.Response(
                200,
                json={"ok": True},
                headers=[
                    ("set-cookie", "lp_session=sess-token-123; Path=/; HttpOnly"),
                    ("set-cookie", "lp_csrf=csrf-token-xyz; Path=/"),
                ],
            )
        if request.method == "PUT" and request.url.path.startswith("/me/favorites/"):
            hdr_csrf = request.headers.get("x-csrf-token")
            cookie_hdr = request.headers.get("cookie", "")
            seen_puts.append({"path": request.url.path, "x_csrf": hdr_csrf, "cookie": cookie_hdr})
            if hdr_csrf == "csrf-token-xyz" and "lp_csrf=csrf-token-xyz" in cookie_hdr:
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(403, json={"code": "csrf"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    manifest = {
        "password": "qa-password-123",
        "users": [{"email": "player1@qa.local"}],
        "games": [{"id": "game-42", "slug": "astro-bot"}],
    }

    async def _run() -> tuple[list[dict[str, Any]], dict[str, metrics.EndpointStats]]:
        sessions = await load_engine._login_pool(
            "http://127.0.0.1:8019", manifest, max_sessions=5, transport=transport
        )
        assert len(sessions) == 1
        assert sessions[0]["csrf"] == "csrf-token-xyz"
        assert sessions[0]["cookies"].get("lp_csrf") == "csrf-token-xyz"

        stats: dict[str, metrics.EndpointStats] = {
            "PUT /me/favorites/{id}": metrics.EndpointStats()
        }
        stop_event = asyncio.Event()
        req_counter = [0]
        rps_limiter = load_engine._AsyncRpsLimiter(100.0)
        # Force roll=0.99 to select the PUT /me/favorites/{id} branch
        monkeypatch.setattr(load_engine.random, "random", lambda: 0.99)
        await load_engine._vu_loop(
            vu_id=0,
            stop_at=load_engine.time.perf_counter() + 2.0,
            ramp_delay_s=0.0,
            base_url="http://127.0.0.1:8019",
            manifest=manifest,
            auth_sessions=sessions,
            stats=stats,
            think_ms=0,
            req_counter=req_counter,
            max_requests=2,
            stop_event=stop_event,
            rps_limiter=rps_limiter,
            transport=transport,
        )
        return sessions, stats

    _sessions, stats = asyncio.run(_run())
    assert len(seen_puts) == 2
    assert all(p["path"] == "/me/favorites/game-42" for p in seen_puts)
    assert all(p["x_csrf"] == "csrf-token-xyz" for p in seen_puts)
    assert stats["PUT /me/favorites/{id}"].statuses[200] == 2
    assert stats["PUT /me/favorites/{id}"].statuses[403] == 0


def test_r4_hung_request_detection_in_window_live_and_analysis() -> None:
    cfg = PerfConfig()
    w1 = _soak_stage("soak_window_1")

    # 1) Window stop criteria triggers on max_ms > ceiling, in_flight_max_age_ms > ceiling, and timeouts >= limit
    w_max = _soak_stage("soak_window_2")
    w_max["overall"]["max_ms"] = 12500.0
    assert any("Latência máxima de requisição" in r for r in check_soak_window_stop_criteria(w_max, [w1], cfg))

    w_age = _soak_stage("soak_window_2")
    w_age["loop_metrics"]["in_flight_max_age_ms"] = 11200.0
    assert any("Idade máxima de requisição in-flight" in r for r in check_soak_window_stop_criteria(w_age, [w1], cfg))

    w_to = _soak_stage("soak_window_2")
    w_to["overall"]["timeouts"] = 3
    assert any("Timeouts/requisições penduradas" in r for r in check_soak_window_stop_criteria(w_to, [w1], cfg))

    # 2) Live early-stop detects hung in-flight age, critical max_ms, timeouts, and monotonic in-flight climb
    live_hung = check_live_soak_early_stop(
        sys_samples=[],
        db_samples=[],
        total_requests=50,
        unexpected_errors=0,
        http_5xx=0,
        loop_lag_samples_ms=[],
        cfg=cfg,
        in_flight_samples=[1] * 10 + [4] * 10 + [8] * 10 + [14] * 10,
        max_in_flight_age_ms=10500.0,
        max_request_ms=10800.0,
        timeouts=3,
    )
    assert any("Requisição pendurada in-flight" in r for r in live_hung)
    assert any("Latência máxima de requisição" in r for r in live_hung)
    assert any("Timeouts/requisições penduradas" in r for r in live_hung)
    assert any("Acúmulo crescente de requisições in-flight" in r for r in live_hung)

    # 3) Post-run classifier flags recurring 1.8-2.1s outliers as WATCH (not DEGRADED)
    integrity_ok = {"passed": True, "checks": [], "anomalies": []}
    watch_stages = []
    for i in range(1, 5):
        st = _soak_stage(f"soak_window_{i}", rss_start=95.0, rss_end=95.1)
        st["overall"]["max_ms"] = 2050.0
        watch_stages.append(st)
    watch_stages.append(_soak_stage("recovery_post_soak", vus=5, duration_s=60.0))
    ev_watch = metrics.evaluate_suite_report(
        "soak",
        {"suite": "soak", "aborted_reasons": [], "soak_budget": {"profile": "30m"}, "stages": watch_stages, "integrity": integrity_ok},
        cfg,
    )
    assert ev_watch["soak_analysis"]["classifications"]["hung_request_stability"]["status"] == "WATCH"
    assert ev_watch["soak_analysis"]["overall_classification"] == "ESTAVEL_COM_OBSERVACOES"
    assert ev_watch["exit_code"] == 0

    # 4) Growing in_flight_avg across windows -> hung_request_stability DEGRADED -> exit_code 1
    growing_stages = []
    for i, avg_if in enumerate((1.0, 3.0, 5.5, 8.5), start=1):
        st = _soak_stage(f"soak_window_{i}", rss_start=95.0, rss_end=95.1)
        st["loop_metrics"]["in_flight_avg"] = avg_if
        growing_stages.append(st)
    growing_stages.append(_soak_stage("recovery_post_soak", vus=5, duration_s=60.0))
    ev_grow = metrics.evaluate_suite_report(
        "soak",
        {"suite": "soak", "aborted_reasons": [], "soak_budget": {"profile": "30m"}, "stages": growing_stages, "integrity": integrity_ok},
        cfg,
    )
    assert ev_grow["soak_analysis"]["classifications"]["hung_request_stability"]["status"] == "DEGRADED"
    assert ev_grow["soak_analysis"]["overall_classification"] == "DEGRADACAO_DETECTADA"
    assert ev_grow["exit_code"] == 1


@pytest.mark.parametrize("profile", ["2h", "4h"])
def test_r7_long_soak_profiles_blocked_without_dedicated_auth_even_with_ceilings(
    clean_soak_env: None, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    for env_key, env_val in SOAK_PROFILES[profile]["required_env_ceilings"].items():
        monkeypatch.setenv(env_key, str(env_val))

    called = False

    async def fail_if_called(**_kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(run_soak, "run_suite", fail_if_called)
    monkeypatch.setattr(sys, "argv", ["run_soak.py", "--profile", profile])

    # Missing PERF_SOAK_LONG_AUTH -> blocked (exit 3)
    assert run_soak.main() == 3
    assert called is False

    # Trivial / malformed values are also rejected fail-closed
    for bad_auth in ("", "   ", "1", "true", "ok", "bad id with spaces!"):
        monkeypatch.setenv("PERF_SOAK_LONG_AUTH", bad_auth)
        assert run_soak.main() == 3
        assert called is False

    # Valid window authorization ID allows stage build and passes safety gate
    monkeypatch.setenv("PERF_SOAK_LONG_AUTH", f"janela-265-{profile}")
    auth_id = safety.assert_long_soak_authorization(profile=profile)
    assert auth_id == f"janela-265-{profile}"

    # 30m does NOT require PERF_SOAK_LONG_AUTH
    monkeypatch.delenv("PERF_SOAK_LONG_AUTH", raising=False)
    assert safety.assert_long_soak_authorization(profile="30m", total_duration_s=1860) is None

    # Custom soak >= 7200s ALSO requires PERF_SOAK_LONG_AUTH
    with pytest.raises(SafetyError, match="PERF_SOAK_LONG_AUTH"):
        safety.assert_long_soak_authorization(profile=None, total_duration_s=7200)


def test_db_integrity_fail_closed_and_evaluation() -> None:
    with pytest.raises(SafetyError):
        snapshot_db_integrity("postgresql://postgres:pw@db.prod.supabase.co:5432/postgres")

    before = {
        "database": "locaplay_perf_test",
        "counts": {"users_count": 52, "games_count": 12, "consoles_count": 6, "agents_count": 1, "favorites_count": 0},
        "overlapping_active_reservations": 0,
        "duplicate_approved_payments": 0,
        "idle_in_tx": 0,
        "waiting_lock": 0,
        "deadlocks_cumulative": 0,
        "db_size_mb": 12.0,
    }
    after_ok = {
        **before,
        "counts": {**before["counts"], "favorites_count": 14},
        "db_size_mb": 12.4,
    }
    res_ok = evaluate_db_integrity(before, after_ok, post_health={"status": "ok", "database": True})
    assert res_ok["passed"] is True
    assert res_ok["favorites_delta"] == 14

    after_bad = {
        **after_ok,
        "overlapping_active_reservations": 1,
        "deadlocks_cumulative": 2,
        "idle_in_tx": 1,
    }
    res_bad = evaluate_db_integrity(before, after_bad, post_health={"status": "degraded", "database": False})
    assert res_bad["passed"] is False
    assert len(res_bad["anomalies"]) >= 4

    # Failed integrity must cause soak evaluation to fail (exit_code == 1)
    cfg = PerfConfig()
    rep = {
        "suite": "soak",
        "aborted_reasons": [],
        "stages": [_soak_stage("soak_window_1"), _soak_stage("soak_window_2")],
        "integrity": res_bad,
    }
    ev = metrics.evaluate_suite_report("soak", rep, cfg)
    assert ev["exit_code"] == 1
    assert any("Integridade de dados falhou" in r for r in ev["reasons"])


# ---------------------------------------------------------------------------
# 4. Testes funcionais de monitoramento de logs/disco, loop_metrics e early-stop real
# ---------------------------------------------------------------------------
def test_sys_monitor_tracks_watched_log_growth(tmp_path: Path) -> None:
    log_file = tmp_path / "qa_api.log"
    log_file.write_bytes(b"a" * (1024 * 1024))  # 1 MB
    mon = SysMonitor(disk_path=tmp_path, watch_paths=[log_file])
    mon.sample_once()
    with log_file.open("ab") as fh:
        fh.write(b"b" * (512 * 1024))  # +0.5 MB
    mon.sample_once()
    summary = mon.summary()
    assert summary["watched_start_mb"] == pytest.approx(1.0, abs=0.01)
    assert summary["watched_end_mb"] == pytest.approx(1.5, abs=0.01)
    assert summary["watched_growth_mb"] == pytest.approx(0.5, abs=0.01)
    assert summary["disk_free_min_gb"] > 0


def test_functional_soak_suite_live_early_stop_aborts_with_code_2(
    clean_soak_env: None, tmp_path: Path
) -> None:
    manifest_file = tmp_path / "seed_manifest.json"
    manifest_file.write_text(json.dumps({"users": [], "games": [], "agent_token": ""}), encoding="utf-8")

    def health_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "database": True,
                "env": "test",
                "payment_provider": "simulated",
                "payments_simulated": True,
                "email_provider": "dev",
                "real_consoles_validated": False,
            },
        )

    def failing_load_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "simulated failure"})

    cfg = PerfConfig(
        max_vus_limit=2,
        max_rps_limit=25.0,
        max_duration_s_limit=20,
        soak_stop_http_5xx_per_window=3,
    )
    stages = [
        {"name": "soak_window_1", "role": "nominal", "vus": 2, "duration_s": 8, "target_rps": 20},
        {"name": "soak_window_2", "role": "nominal", "vus": 2, "duration_s": 8, "target_rps": 20},
    ]
    report = asyncio.run(
        load_engine.run_suite(
            suite_name="soak",
            stages=stages,
            cfg=cfg,
            manifest_path=manifest_file,
            report_dir=tmp_path,
            think_ms=10,
            stop_on_saturation=True,
            health_transport=httpx.MockTransport(health_handler),
            load_transport=httpx.MockTransport(failing_load_handler),
            live_stop_checker=check_live_soak_early_stop,
            window_stop_checker=lambda res, prev, c: check_soak_window_stop_criteria(res, prev, c),
        )
    )
    assert report["evaluation"]["exit_code"] == 2
    assert report["evaluation"]["status"] == "aborted"
    assert len(report["stages"]) == 1  # Stopped before soak_window_2!
    assert report["stages"][0]["loop_metrics"]["samples_count"] >= 1
    assert any("HTTP 5xx" in r for r in report["aborted_reasons"])
    assert (tmp_path / "soak_report.json").exists()
    assert (tmp_path / "soak_resources.svg").exists()
