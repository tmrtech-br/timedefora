"""Synthetic report and CLI limit tests for load, stress, spike, and soak runners.

Covers nominal latency/error breaches, intentional stress vs recovery, abort handling,
missing/invalid metrics, invalid/unexpandable CLI limits, and success cases without
generating any real load.
"""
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
from load import run_load  # noqa: E402
from soak import run_soak  # noqa: E402
from spike import run_spike  # noqa: E402
from stress import run_stress  # noqa: E402


def _stage(
    name: str,
    *,
    vus: int = 10,
    p50_ms: float = 25.0,
    p95_ms: float = 120.0,
    p99_ms: float = 250.0,
    err_pct: float = 0.0,
    http_500: int = 0,
    total_requests: int = 200,
    cpu_peak_pct: float = 45.0,
    ram_peak_pct: float = 60.0,
    interrupted: bool = False,
) -> dict[str, Any]:
    return {
        "stage": name,
        "vus": vus,
        "configured_duration_s": 15,
        "ramp_up_s": 0,
        "think_ms": 200,
        "duration_s": 15.0,
        "interrupted": interrupted,
        "overall": {
            "total_requests": total_requests,
            "rps": round(total_requests / 15.0, 2),
            "unexpected_error_rate_pct": err_pct,
            "http_500": http_500,
            "p50_ms": p50_ms,
            "p95_ms": p95_ms,
            "p99_ms": p99_ms,
        },
        "sys_metrics": {
            "cpu_peak_pct": cpu_peak_pct,
            "ram_peak_pct": ram_peak_pct,
        },
        "db_metrics": {"delta_deadlocks": 0},
    }


def _report(
    suite: str,
    stages: list[dict[str, Any]],
    *,
    aborted_reasons: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "suite": suite,
        "base_url": "http://127.0.0.1:8019",
        "frontend_url": "http://127.0.0.1:3019",
        "safety_verified": True,
        "aborted_reasons": [] if aborted_reasons is None else aborted_reasons,
        "stages": stages,
    }


def _mock_runner(
    monkeypatch: pytest.MonkeyPatch,
    runner_mod: Any,
    argv: list[str],
    report: dict[str, Any],
) -> int:
    async def fake_run_suite(**_kwargs: Any) -> dict[str, Any]:
        return report

    monkeypatch.setattr(runner_mod, "run_suite", fake_run_suite)
    monkeypatch.setattr(sys, "argv", argv)
    return runner_mod.main()


@pytest.fixture(autouse=True)
def _clean_limit_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "PERF_MAX_VUS",
        "PERF_MAX_RPS",
        "PERF_MAX_DURATION_S",
        "PERF_MAX_REQUESTS",
        "PERF_MAX_VU_SECONDS",
        "PERF_MAX_COST_BRL",
    ):
        monkeypatch.delenv(var, raising=False)


# ---------------------------------------------------------------------------
# 1. Sucesso (exit code 0) em todos os executores
# ---------------------------------------------------------------------------
def test_load_success_returns_0(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "load",
        [
            _stage("baseline", vus=1, p95_ms=90.0, p99_ms=180.0),
            _stage("aquecimento", vus=5, p95_ms=150.0, p99_ms=320.0),
            _stage("carga_inicial", vus=10, p95_ms=260.0, p99_ms=540.0),
            _stage("carga_moderada", vus=20, p95_ms=420.0, p99_ms=890.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], rep) == 0


def test_stress_intentional_stress_within_stop_and_nominal_recovery_returns_0(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rep = _report(
        "stress",
        [
            _stage("stress_10", vus=10, p95_ms=650.0, p99_ms=1300.0, err_pct=0.5),
            _stage("stress_20", vus=20, p95_ms=1800.0, p99_ms=3200.0, err_pct=2.0),
            _stage("recovery_post_stress", vus=5, p95_ms=140.0, p99_ms=300.0, err_pct=0.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_stress, ["run_stress.py"], rep) == 0


def test_spike_intentional_burst_and_nominal_recovery_returns_0(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rep = _report(
        "spike",
        [
            _stage("pre_spike", vus=5, p95_ms=110.0, p99_ms=220.0, err_pct=0.0),
            _stage("spike_peak", vus=20, p95_ms=1400.0, p99_ms=2800.0, err_pct=2.5),
            _stage("recovery", vus=5, p95_ms=130.0, p99_ms=280.0, err_pct=0.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_spike, ["run_spike.py"], rep) == 0


def test_soak_all_windows_within_nominal_returns_0(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "soak",
        [
            _stage("soak_window_1", vus=10, p95_ms=110.0, p99_ms=240.0),
            _stage("soak_window_2", vus=10, p95_ms=125.0, p99_ms=270.0),
            _stage("soak_window_3", vus=10, p95_ms=130.0, p99_ms=290.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_soak, ["run_soak.py"], rep) == 0


# ---------------------------------------------------------------------------
# 2. Latência fora da meta (exit code 1, sem falso verde)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad_p95,bad_p99", [(500.1, 800.0), (300.0, 1000.1)])
def test_load_latency_breach_returns_1(
    monkeypatch: pytest.MonkeyPatch, bad_p95: float, bad_p99: float
) -> None:
    rep = _report(
        "load",
        [
            _stage("baseline", vus=1, p95_ms=90.0, p99_ms=180.0),
            _stage("carga_moderada", vus=20, p95_ms=bad_p95, p99_ms=bad_p99, err_pct=0.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], rep) == 1


def test_soak_latency_breach_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "soak",
        [
            _stage("soak_window_1", vus=10, p95_ms=120.0, p99_ms=250.0),
            _stage("soak_window_2", vus=10, p95_ms=550.0, p99_ms=900.0),
            _stage("soak_window_3", vus=10, p95_ms=150.0, p99_ms=300.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_soak, ["run_soak.py"], rep) == 1


def test_stress_recovery_latency_breach_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "stress",
        [
            _stage("stress_10", vus=10, p95_ms=900.0, p99_ms=1800.0),
            _stage("recovery_post_stress", vus=5, p95_ms=650.0, p99_ms=1200.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_stress, ["run_stress.py"], rep) == 1


@pytest.mark.parametrize("failing_stage", ["pre_spike", "recovery"])
def test_spike_nominal_or_recovery_latency_breach_returns_1(
    monkeypatch: pytest.MonkeyPatch, failing_stage: str
) -> None:
    stages = [
        _stage(
            "pre_spike",
            vus=5,
            p95_ms=620.0 if failing_stage == "pre_spike" else 100.0,
            p99_ms=1100.0 if failing_stage == "pre_spike" else 200.0,
        ),
        _stage("spike_peak", vus=20, p95_ms=1200.0, p99_ms=2500.0, err_pct=1.0),
        _stage(
            "recovery",
            vus=5,
            p95_ms=650.0 if failing_stage == "recovery" else 110.0,
            p99_ms=1300.0 if failing_stage == "recovery" else 220.0,
        ),
    ]
    rep = _report("spike", stages)
    assert _mock_runner(monkeypatch, run_spike, ["run_spike.py"], rep) == 1


def test_spike_peak_exceeding_stop_criteria_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "spike",
        [
            _stage("pre_spike", vus=5, p95_ms=100.0, p99_ms=200.0),
            _stage("spike_peak", vus=20, p95_ms=6500.0, p99_ms=9000.0, err_pct=15.0),
            _stage("recovery", vus=5, p95_ms=110.0, p99_ms=220.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_spike, ["run_spike.py"], rep) == 1


# ---------------------------------------------------------------------------
# 3. Erros acima da meta (exit code 1)
# ---------------------------------------------------------------------------
def test_load_error_rate_above_target_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report("load", [_stage("baseline", vus=1, err_pct=0.25)])
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], rep) == 1


def test_soak_error_rate_above_target_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "soak",
        [
            _stage("soak_window_1", vus=10, err_pct=0.0),
            _stage("soak_window_2", vus=10, err_pct=0.5),
            _stage("soak_window_3", vus=10, err_pct=0.0),
        ],
    )
    assert _mock_runner(monkeypatch, run_soak, ["run_soak.py"], rep) == 1


def test_stress_recovery_errors_above_target_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "stress",
        [
            _stage("stress_10", vus=10, p95_ms=900.0, p99_ms=1500.0, err_pct=1.0),
            _stage("recovery_post_stress", vus=5, err_pct=0.2),
        ],
    )
    assert _mock_runner(monkeypatch, run_stress, ["run_stress.py"], rep) == 1


def test_spike_recovery_errors_above_nominal_target_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report(
        "spike",
        [
            _stage("pre_spike", vus=5, err_pct=0.0),
            _stage("spike_peak", vus=20, p95_ms=800.0, p99_ms=1200.0, err_pct=0.5),
            _stage("recovery", vus=5, err_pct=0.5),
        ],
    )
    assert _mock_runner(monkeypatch, run_spike, ["run_spike.py"], rep) == 1


# ---------------------------------------------------------------------------
# 4. Abort (exit code 2) em todos os executores
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "runner_mod,suite,argv",
    [
        (run_load, "load", ["run_load.py"]),
        (run_stress, "stress", ["run_stress.py"]),
        (run_spike, "spike", ["run_spike.py"]),
        (run_soak, "soak", ["run_soak.py"]),
    ],
)
def test_all_runners_abort_returns_2(
    monkeypatch: pytest.MonkeyPatch, runner_mod: Any, suite: str, argv: list[str]
) -> None:
    rep = _report(
        suite,
        [_stage("s1", p95_ms=6200.0, p99_ms=8000.0, err_pct=12.0)],
        aborted_reasons=["P95 geral 6200.0ms > 5000.0ms"],
    )
    assert _mock_runner(monkeypatch, runner_mod, argv, rep) == 2


def test_spike_abort_with_empty_stages_returns_2(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report("spike", [], aborted_reasons=["Interrupção solicitada (SIGINT/SIGTERM/timeout)."])
    assert _mock_runner(monkeypatch, run_spike, ["run_spike.py"], rep) == 2


# ---------------------------------------------------------------------------
# 5. Métricas ausentes / inválidas (exit code 1, nunca falso verde)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "runner_mod,suite,argv",
    [
        (run_load, "load", ["run_load.py"]),
        (run_stress, "stress", ["run_stress.py"]),
        (run_spike, "spike", ["run_spike.py"]),
        (run_soak, "soak", ["run_soak.py"]),
    ],
)
def test_empty_stages_without_abort_returns_1(
    monkeypatch: pytest.MonkeyPatch, runner_mod: Any, suite: str, argv: list[str]
) -> None:
    rep = _report(suite, [], aborted_reasons=[])
    assert _mock_runner(monkeypatch, runner_mod, argv, rep) == 1


@pytest.mark.parametrize("missing_key", ["p95_ms", "p99_ms", "unexpected_error_rate_pct", "total_requests"])
def test_missing_overall_metric_returns_1(
    monkeypatch: pytest.MonkeyPatch, missing_key: str
) -> None:
    st = _stage("baseline")
    del st["overall"][missing_key]
    rep = _report("load", [st])
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], rep) == 1


@pytest.mark.parametrize("bad_val", [None, float("nan"), float("inf"), -1.0, True])
def test_invalid_metric_value_returns_1(monkeypatch: pytest.MonkeyPatch, bad_val: Any) -> None:
    st = _stage("baseline")
    st["overall"]["p95_ms"] = bad_val
    rep = _report("load", [st])
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], rep) == 1


def test_zero_requests_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report("load", [_stage("baseline", total_requests=0)])
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], rep) == 1


def test_stress_missing_recovery_stage_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep = _report("stress", [_stage("stress_10", p95_ms=800.0, p99_ms=1500.0)])
    assert _mock_runner(monkeypatch, run_stress, ["run_stress.py"], rep) == 1


def test_spike_missing_recovery_or_prespike_returns_1(monkeypatch: pytest.MonkeyPatch) -> None:
    rep_no_rec = _report("spike", [_stage("pre_spike"), _stage("spike_peak", p95_ms=800.0)])
    assert _mock_runner(monkeypatch, run_spike, ["run_spike.py"], rep_no_rec) == 1

    rep_no_pre = _report("spike", [_stage("spike_peak", p95_ms=800.0), _stage("recovery")])
    assert _mock_runner(monkeypatch, run_spike, ["run_spike.py"], rep_no_pre) == 1


# ---------------------------------------------------------------------------
# 6. Limites inválidos e teto independente não ampliável por CLI (exit code 3)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "runner_mod,argv",
    [
        (run_load, ["run_load.py", "--max-vus", "0"]),
        (run_load, ["run_load.py", "--max-vus", "-5"]),
        (run_load, ["run_load.py", "--max-vus", "50"]),
        (run_load, ["run_load.py", "--scale", "0"]),
        (run_load, ["run_load.py", "--scale", "-1"]),
        (run_load, ["run_load.py", "--scale", "nan"]),
        (run_load, ["run_load.py", "--scale", "5"]),
        (run_load, ["run_load.py", "--think-ms", "-1"]),
        (run_load, ["run_load.py", "--max-rps", "0"]),
        (run_load, ["run_load.py", "--max-rps", "51"]),
        (run_stress, ["run_stress.py", "--max-vus", "0"]),
        (run_stress, ["run_stress.py", "--max-vus", "50"]),
        (run_stress, ["run_stress.py", "--duration", "0"]),
        (run_stress, ["run_stress.py", "--duration", "40"]),
        (run_stress, ["run_stress.py", "--think-ms", "-1"]),
        (run_stress, ["run_stress.py", "--max-rps", "51"]),
        (run_spike, ["run_spike.py", "--peak-vus", "0"]),
        (run_spike, ["run_spike.py", "--peak-vus", "50"]),
        (run_spike, ["run_spike.py", "--scale", "0"]),
        (run_spike, ["run_spike.py", "--scale", "-2"]),
        (run_spike, ["run_spike.py", "--scale", "inf"]),
        (run_spike, ["run_spike.py", "--scale", "3"]),
        (run_spike, ["run_spike.py", "--max-rps", "51"]),
        (run_soak, ["run_soak.py", "--vus", "0"]),
        (run_soak, ["run_soak.py", "--vus", "25"]),
        (run_soak, ["run_soak.py", "--duration-s", "0"]),
        (run_soak, ["run_soak.py", "--duration-s", "-30"]),
        (run_soak, ["run_soak.py", "--duration-s", "121"]),
        (run_soak, ["run_soak.py", "--max-rps", "51"]),
    ],
)
def test_cli_invalid_or_exceeded_limits_never_run_suite_and_return_3(
    monkeypatch: pytest.MonkeyPatch, runner_mod: Any, argv: list[str]
) -> None:
    called = False

    async def fail_if_called(**_kwargs: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(runner_mod, "run_suite", fail_if_called)
    monkeypatch.setattr(sys, "argv", argv)
    assert runner_mod.main() == 3
    assert called is False


def test_absolute_hard_ceilings_cannot_be_expanded_even_by_config() -> None:
    with pytest.raises(SafetyError):
        safety.assert_safe_load_limits(
            [{"name": "s1", "vus": 1, "duration_s": 5}],
            PerfConfig(max_vus_limit=safety.ABSOLUTE_MAX_VUS + 1),
        )
    with pytest.raises(SafetyError):
        safety.assert_safe_load_limits(
            [{"name": "s1", "vus": 1, "duration_s": 5}],
            PerfConfig(max_rps_limit=safety.ABSOLUTE_MAX_RPS + 1),
        )
    with pytest.raises(SafetyError):
        safety.assert_safe_load_limits(
            [{"name": "s1", "vus": 1, "duration_s": 5}],
            PerfConfig(max_duration_s_limit=safety.ABSOLUTE_MAX_DURATION_S + 1),
        )


def test_cli_rps_ceiling_not_expanded_and_valid_rps_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PERF_MAX_RPS", "10")
    rep = _report("load", [_stage("baseline", vus=1, p95_ms=80.0, p99_ms=150.0)])
    assert _mock_runner(monkeypatch, run_load, ["run_load.py", "--max-vus", "1", "--max-rps", "10"], rep) == 0
    assert _mock_runner(monkeypatch, run_load, ["run_load.py", "--max-vus", "1", "--max-rps", "10.1"], rep) == 3

    monkeypatch.setenv("PERF_MAX_VUS", "not-an-int")
    assert _mock_runner(monkeypatch, run_load, ["run_load.py"], rep) == 3


def test_stage_roles_and_global_evaluation_details() -> None:
    cfg = PerfConfig()
    stress_rep = _report(
        "stress",
        [
            _stage("stress_10", vus=10, p95_ms=200.0, p99_ms=400.0, err_pct=0.0),
            _stage("stress_20", vus=20, p95_ms=1500.0, p99_ms=3000.0, err_pct=2.0),
            _stage("recovery_post_stress", vus=5, p95_ms=180.0, p99_ms=350.0, err_pct=0.0),
        ],
    )
    ev = metrics.evaluate_suite_report("stress", stress_rep, cfg)
    assert ev["status"] == "passed"
    assert ev["exit_code"] == 0
    assert [s["status"] for s in ev["stages"]] == ["passed", "intentional_stress", "passed"]
    assert [s["role"] for s in ev["stages"]] == ["intentional_stress", "intentional_stress", "recovery"]

    # Stop limit exceeded on intentional stress without aborted_reasons still fails (no false green)
    stress_stop_breach = _report(
        "stress",
        [
            _stage("stress_20", vus=20, p95_ms=6000.0, p99_ms=8000.0, err_pct=15.0),
            _stage("recovery_post_stress", vus=5, p95_ms=100.0, p99_ms=200.0, err_pct=0.0),
        ],
    )
    ev_breach = metrics.evaluate_suite_report("stress", stress_stop_breach, cfg)
    assert ev_breach["status"] == "failed"
    assert ev_breach["exit_code"] == 1
    assert ev_breach["stages"][0]["status"] == "stop_limit_exceeded"

    # Soak drift & HTTP 500 check
    soak_rep = _report(
        "soak",
        [
            _stage("soak_window_1", p95_ms=100.0, p99_ms=200.0),
            _stage("soak_window_2", p95_ms=140.0, p99_ms=280.0),
        ],
    )
    ev_soak = metrics.evaluate_suite_report("soak", soak_rep, cfg)
    assert ev_soak["exit_code"] == 0
    assert ev_soak["drift"] == {"p95_delta_ms": 40.0, "p99_delta_ms": 80.0}

    http500_rep = _report("load", [_stage("baseline", err_pct=0.05, http_500=1)])
    assert metrics.evaluate_suite_report("load", http500_rep, cfg)["exit_code"] == 1

    interrupted_rep = _report("load", [_stage("baseline", interrupted=True)])
    assert metrics.evaluate_suite_report("load", interrupted_rep, cfg)["exit_code"] == 2

    malformed_rep = {"suite": "load", "stages": [_stage("baseline")]}  # missing aborted_reasons
    assert metrics.evaluate_suite_report("load", malformed_rep, cfg)["exit_code"] == 1


def test_run_suite_persists_evaluation_with_mock_transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for var in (*safety.PROXY_ENV_VARS, *safety.FORBIDDEN_CREDENTIAL_ENV_VARS, *safety.SECRET_KEY_ENV_VARS):
        monkeypatch.delenv(var, raising=False)
    for k, v in {
        "PERF_QA_OPT_IN": "1",
        "APP_ENV": "development",
        "PAYMENT_PROVIDER": "simulated",
        "EMAIL_PROVIDER": "dev",
        "PERF_BASE_URL": "http://127.0.0.1:8019",
        "PERF_FRONTEND_URL": "http://127.0.0.1:3019",
        "PERF_DATABASE_URL": "postgresql://postgres@127.0.0.1:5439/locaplay_perf_test",
    }.items():
        monkeypatch.setenv(k, v)

    manifest_file = tmp_path / "seed_manifest.json"
    manifest_file.write_text(json.dumps({"users": [], "games": [], "agent_token": ""}), encoding="utf-8")

    def health_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "database": True,
                "env": "development",
                "payment_provider": "simulated",
                "payments_simulated": True,
                "email_provider": "dev",
                "real_consoles_validated": False,
            },
        )

    def load_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    cfg = PerfConfig(max_vus_limit=2, max_rps_limit=20.0, max_duration_s_limit=5)
    report = asyncio.run(
        load_engine.run_suite(
            suite_name="load",
            stages=[
                {"name": "baseline", "vus": 1, "duration_s": 1, "target_rps": 10},
                {"name": "aquecimento", "vus": 2, "duration_s": 1, "target_rps": 10},
            ],
            cfg=cfg,
            manifest_path=manifest_file,
            report_dir=tmp_path,
            think_ms=50,
            health_transport=httpx.MockTransport(health_handler),
            load_transport=httpx.MockTransport(load_handler),
        )
    )
    saved = json.loads((tmp_path / "load_report.json").read_text(encoding="utf-8"))
    assert report["evaluation"]["status"] == "passed"
    assert saved["evaluation"]["exit_code"] == 0
    assert [s["stage"] for s in saved["evaluation"]["stages"]] == ["baseline", "aquecimento"]
    assert all(s["status"] == "passed" for s in saved["evaluation"]["stages"])
