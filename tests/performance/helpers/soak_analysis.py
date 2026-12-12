"""Soak testing progressive profiles, budgets, early-stop criteria, leak classification, and integrity checks."""
from __future__ import annotations

import math
import statistics
from typing import Any, Sequence

from helpers.safety import (
    SafetyError,
    assert_safe_database_url,
    verify_live_database_identity,
)

# Measured stable ceiling in RELATORIO_CARGA.md: 25 VUs (P95=119.75ms, P99=424.88ms, 57.64 RPS).
# Progressive soak runs below that ceiling (default 15 VUs, ~60% of stable limit).
MEASURED_STABLE_VUS_LIMIT = 25

SOAK_PROFILES: dict[str, dict[str, Any]] = {
    "30m": {
        "label": "30 minutos (janela inicial progressiva)",
        "requires_long_soak_auth": False,
        "sustained_duration_s": 1800,
        "windows": 6,
        "window_duration_s": 300,
        "recovery_duration_s": 60,
        "cooldown_s": 10,
        "recommended_vus": 15,
        "recommended_max_rps": 35.0,
        "recommended_think_ms": 400,
        "required_env_ceilings": {
            "PERF_MAX_VUS": 20,
            "PERF_MAX_RPS": 50,
            "PERF_MAX_DURATION_S": 1860,
            "PERF_MAX_VU_SECONDS": 30000,
            "PERF_MAX_REQUESTS": 80000,
        },
    },
    "2h": {
        "label": "2 horas (janela intermediaria — requer janela autorizada)",
        "requires_long_soak_auth": True,
        "sustained_duration_s": 7200,
        "windows": 12,
        "window_duration_s": 600,
        "recovery_duration_s": 120,
        "cooldown_s": 15,
        "recommended_vus": 15,
        "recommended_max_rps": 35.0,
        "recommended_think_ms": 400,
        "required_env_ceilings": {
            "PERF_MAX_VUS": 20,
            "PERF_MAX_RPS": 50,
            "PERF_MAX_DURATION_S": 7320,
            "PERF_MAX_VU_SECONDS": 120000,
            "PERF_MAX_REQUESTS": 300000,
        },
    },
    "4h": {
        "label": "4 horas (janela estendida — requer janela autorizada)",
        "requires_long_soak_auth": True,
        "sustained_duration_s": 14160,
        "windows": 16,
        "window_duration_s": 885,
        "recovery_duration_s": 240,
        "cooldown_s": 20,
        "recommended_vus": 15,
        "recommended_max_rps": 30.0,
        "recommended_think_ms": 400,
        "required_env_ceilings": {
            "PERF_MAX_VUS": 20,
            "PERF_MAX_RPS": 50,
            "PERF_MAX_DURATION_S": 14400,
            "PERF_MAX_VU_SECONDS": 230000,
            "PERF_MAX_REQUESTS": 450000,
        },
    },
}


def build_progressive_soak_stages(
    profile: str,
    *,
    vus: int | None = None,
    max_rps: float | None = None,
    include_recovery: bool = True,
    recovery_s: int | None = None,
    recovery_vus: int | None = None,
) -> list[dict[str, Any]]:
    """Build progressive soak windows + optional post-soak recovery stage for 30m/2h/4h profiles."""
    if profile not in SOAK_PROFILES:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Perfil de soak inválido: {profile!r}. "
            f"Use um de: {', '.join(sorted(SOAK_PROFILES))}."
        )
    spec = SOAK_PROFILES[profile]
    eff_vus = int(vus) if vus is not None else int(spec["recommended_vus"])
    eff_rps = float(max_rps) if max_rps is not None else float(spec["recommended_max_rps"])
    rps_extra = {"target_rps": eff_rps} if eff_rps is not None else {}

    stages: list[dict[str, Any]] = []
    for idx in range(1, int(spec["windows"]) + 1):
        stages.append(
            {
                "name": f"soak_window_{idx}",
                "role": "nominal",
                "vus": eff_vus,
                "duration_s": int(spec["window_duration_s"]),
                "ramp_up_s": 2,
                **rps_extra,
            }
        )

    if include_recovery:
        rec_dur = int(recovery_s) if recovery_s is not None else int(spec["recovery_duration_s"])
        if rec_dur > 0:
            rec_vus = int(recovery_vus) if recovery_vus is not None else max(1, min(5, eff_vus))
            stages.append(
                {
                    "name": "recovery_post_soak",
                    "role": "recovery",
                    "vus": rec_vus,
                    "duration_s": rec_dur,
                    **rps_extra,
                }
            )
    return stages


def build_soak_budget(
    stages: Sequence[dict[str, Any]],
    cfg: Any,
    *,
    profile: str | None = None,
    app_pool_size: int | None = None,
    cooldown_s: int = 0,
    long_soak_auth_id: str | None = None,
) -> dict[str, Any]:
    """Build explicit pre-run budget and early-stop criteria contract for soak execution."""
    total_duration_s = sum(int(st.get("duration_s", 0)) for st in stages)
    total_vu_seconds = sum(int(st.get("vus", 0)) * int(st.get("duration_s", 0)) for st in stages)
    peak_vus = max((int(st.get("vus", 0)) for st in stages), default=0)
    est_requests = sum(
        float(st.get("target_rps", cfg.max_rps_limit)) * float(st.get("duration_s", 0))
        for st in stages
    )
    soak_windows = [st for st in stages if not str(st.get("name", "")).startswith("recovery")]
    recovery_stages = [st for st in stages if str(st.get("name", "")).startswith("recovery")]

    return {
        "profile": profile or "custom",
        "long_soak_auth_required": bool((profile in ("2h", "4h")) or total_duration_s >= 7200),
        "long_soak_auth_id": long_soak_auth_id,
        "measured_stable_vus_limit": MEASURED_STABLE_VUS_LIMIT,
        "load_below_stable_limit": peak_vus < MEASURED_STABLE_VUS_LIMIT,
        "windows_count": len(soak_windows),
        "has_recovery_stage": bool(recovery_stages),
        "cooldown_before_recovery_s": int(cooldown_s),
        "budget": {
            "peak_vus": peak_vus,
            "max_vus_limit": int(cfg.max_vus_limit),
            "total_duration_s": total_duration_s,
            "max_duration_s_limit": int(cfg.max_duration_s_limit),
            "total_vu_seconds": total_vu_seconds,
            "max_vu_seconds_limit": int(cfg.max_vu_seconds_limit),
            "estimated_requests": int(est_requests),
            "max_requests_limit": int(cfg.max_requests_limit),
            "max_rps_limit": float(cfg.max_rps_limit),
            "max_cost_brl_limit": float(cfg.max_cost_brl_limit),
            "app_pool_size": app_pool_size,
        },
        "stop_criteria_role": "emergency_circuit_breaker",
        "stop_criteria": {
            "unexpected_error_rate_pct": round(float(cfg.soak_stop_unexpected_error_rate) * 100.0, 3),
            "http_5xx_per_window_max": int(cfg.soak_stop_http_5xx_per_window),
            "p95_abs_ms": float(cfg.stop_p95_ms),
            "p95_degradation_ratio_vs_w1": float(cfg.soak_stop_p95_degradation_ratio),
            "p95_degradation_floor_ms": float(cfg.soak_stop_p95_degradation_floor_ms),
            "p99_abs_ms": float(cfg.soak_stop_p99_ms),
            "p99_degradation_ratio_vs_w1": float(cfg.soak_stop_p99_degradation_ratio),
            "p99_degradation_floor_ms": float(cfg.soak_stop_p99_degradation_floor_ms),
            "rss_growth_per_window_mb": float(cfg.soak_stop_rss_growth_per_window_mb),
            "rss_total_growth_mb": float(cfg.soak_stop_rss_total_growth_mb),
            "rss_peak_mb": float(cfg.soak_stop_rss_peak_mb),
            "db_pool_utilization_pct": float(cfg.soak_stop_db_pool_utilization_pct),
            "db_idle_in_tx_max": int(cfg.soak_stop_db_idle_in_tx),
            "db_waiting_lock_max": int(cfg.soak_stop_db_waiting_lock),
            "db_max_active_query_ms": float(cfg.soak_stop_db_max_active_query_ms),
            "db_deadlocks_max": 0,
            "event_loop_lag_p95_ms": float(cfg.soak_stop_event_loop_lag_p95_ms),
            "backend_ping_p95_ms": float(cfg.soak_stop_backend_ping_p95_ms),
            "max_request_ms": float(cfg.soak_stop_max_request_ms),
            "hung_requests_max": int(cfg.soak_stop_hung_requests),
            "close_wait_conns_max": int(cfg.soak_stop_close_wait_conns),
            "disk_used_pct_max": float(cfg.soak_stop_disk_used_pct),
            "disk_free_min_gb": float(cfg.soak_stop_disk_free_gb),
            "log_growth_per_window_mb": float(cfg.soak_stop_log_growth_per_window_mb),
            "log_growth_total_mb": float(cfg.soak_stop_log_growth_total_mb),
            "host_cpu_avg_pct_max": float(cfg.soak_stop_host_cpu_avg_pct),
            "host_cpu_peak_pct_max": float(cfg.stop_cpu_pct),
            "host_ram_peak_pct_max": float(cfg.stop_ram_pct),
        },
        "post_run_classifier_thresholds": {
            "role": "fine_degradation_and_leak_classifier_fail_closed",
            "memory_watch_delta_mb": 5.0,
            "memory_suspected_leak": {"slope_mb_per_window_min": 2.0, "delta_mb_min": 15.0, "exit_code": 1},
            "memory_confirmed_leak": {
                "slope_mb_per_window_min": 5.0,
                "delta_mb_min": 30.0,
                "monotonic_ratio_min": 0.75,
                "exit_code": 1,
            },
            "latency_drift_watch": {"p95_ratio_min": 1.25, "p95_delta_ms_min": 30.0},
            "latency_degraded": {
                "target_p95_ms": float(cfg.target_api_p95_ms),
                "target_p99_ms": float(cfg.target_api_p99_ms),
                "p95_ratio_min": 1.5,
                "p95_floor_ms": 150.0,
                "rps_drop_pct_max": -20.0,
                "exit_code": 1,
            },
            "hung_request_watch_max_ms": float(cfg.soak_watch_max_request_ms),
            "hung_request_degraded_max_ms": float(cfg.soak_stop_max_request_ms),
            "profile_missing_telemetry_status": "INCONCLUSIVO",
            "profile_missing_telemetry_exit_code": 1,
        },
    }


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _linear_slope(values: Sequence[float]) -> float:
    """Least-squares slope per index step (window)."""
    n = len(values)
    if n < 2:
        return 0.0
    xs = list(range(n))
    mean_x = sum(xs) / n
    mean_y = sum(values) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom == 0:
        return 0.0
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, values))
    return round(num / denom, 4)


def _monotonic_increases(values: Sequence[float], *, min_step: float = 0.0) -> tuple[int, int]:
    """Return (increasing_transitions, total_transitions)."""
    if len(values) < 2:
        return 0, 0
    total = len(values) - 1
    inc = sum(1 for i in range(total) if (values[i + 1] - values[i]) > min_step)
    return inc, total


def check_soak_window_stop_criteria(
    stage_result: dict[str, Any],
    previous_windows: Sequence[dict[str, Any]],
    cfg: Any,
    *,
    cumulative_log_growth_mb: float = 0.0,
) -> list[str]:
    """Evaluate comprehensive fail-closed early-stop criteria at window boundary."""
    reasons: list[str] = []
    ov = stage_result.get("overall") or {}
    sys_m = stage_result.get("sys_metrics") or {}
    db_m = stage_result.get("db_metrics") or {}
    loop_m = stage_result.get("loop_metrics") or {}
    endpoints = stage_result.get("endpoints") or {}

    # 1. Error rate & 5xx
    err_pct = _finite(ov.get("unexpected_error_rate_pct")) or 0.0
    soak_err_cap = float(cfg.soak_stop_unexpected_error_rate) * 100.0
    if err_pct > soak_err_cap:
        reasons.append(f"Taxa de erro inesperado {err_pct}% > limite soak {soak_err_cap}%")
    http_5xx = int(ov.get("http_5xx_total") or ov.get("http_500") or 0)
    if http_5xx > int(cfg.soak_stop_http_5xx_per_window):
        reasons.append(f"HTTP 5xx ({http_5xx}) > limite por janela ({cfg.soak_stop_http_5xx_per_window})")

    # 2. P95 / P99 absolute & relative degradation vs baseline soak_window_1
    p95 = _finite(ov.get("p95_ms")) or 0.0
    p99 = _finite(ov.get("p99_ms")) or 0.0
    if p95 > float(cfg.stop_p95_ms):
        reasons.append(f"P95 geral {p95}ms > limite parada {cfg.stop_p95_ms}ms")
    if p99 > float(cfg.soak_stop_p99_ms):
        reasons.append(f"P99 geral {p99}ms > limite parada {cfg.soak_stop_p99_ms}ms")

    baseline_win = next(
        (w for w in previous_windows if not str(w.get("stage", "")).startswith("recovery")),
        None,
    )
    if baseline_win is not None:
        base_ov = baseline_win.get("overall") or {}
        base_p95 = _finite(base_ov.get("p95_ms")) or 0.0
        base_p99 = _finite(base_ov.get("p99_ms")) or 0.0
        if (
            base_p95 > 0
            and p95 > float(cfg.soak_stop_p95_degradation_floor_ms)
            and (p95 / base_p95) >= float(cfg.soak_stop_p95_degradation_ratio)
        ):
            reasons.append(
                f"Degradação P95 ({p95}ms vs baseline {base_p95}ms = {p95 / base_p95:.2f}x >= "
                f"{cfg.soak_stop_p95_degradation_ratio}x)"
            )
        if (
            base_p99 > 0
            and p99 > float(cfg.soak_stop_p99_degradation_floor_ms)
            and (p99 / base_p99) >= float(cfg.soak_stop_p99_degradation_ratio)
        ):
            reasons.append(
                f"Degradação P99 ({p99}ms vs baseline {base_p99}ms = {p99 / base_p99:.2f}x >= "
                f"{cfg.soak_stop_p99_degradation_ratio}x)"
            )

    # 3. RSS / heap growth per window and cumulative
    rss_start = _finite(sys_m.get("proc_rss_start_mb"))
    rss_end = _finite(sys_m.get("proc_rss_end_mb"))
    rss_peak = _finite(sys_m.get("proc_rss_peak_mb"))
    if rss_start is not None and rss_end is not None:
        win_delta = round(rss_end - rss_start, 2)
        if win_delta > float(cfg.soak_stop_rss_growth_per_window_mb):
            reasons.append(
                f"Crescimento de RSS na janela (+{win_delta} MB) > limite ({cfg.soak_stop_rss_growth_per_window_mb} MB)"
            )
    if rss_peak is not None and rss_peak > float(cfg.soak_stop_rss_peak_mb):
        reasons.append(f"RSS pico ({rss_peak} MB) > teto ({cfg.soak_stop_rss_peak_mb} MB)")
    if baseline_win is not None and rss_end is not None:
        base_rss = _finite((baseline_win.get("sys_metrics") or {}).get("proc_rss_start_mb"))
        if base_rss is not None:
            total_delta = round(rss_end - base_rss, 2)
            if total_delta > float(cfg.soak_stop_rss_total_growth_mb):
                reasons.append(
                    f"Crescimento acumulado de RSS (+{total_delta} MB) > teto ({cfg.soak_stop_rss_total_growth_mb} MB)"
                )

    # 4. DB pool exhaustion, locks, deadlocks, idle in tx
    deadlocks = int(db_m.get("delta_deadlocks") or 0)
    if deadlocks > 0:
        reasons.append(f"Deadlocks no PostgreSQL detectados (delta_deadlocks={deadlocks})")
    # Prefer stuck (>5s) idle_in_tx when available to avoid false positives on normal sub-ms multi-statement tx
    has_stuck_metric = "peak_stuck_idle_in_tx" in db_m
    idle_in_tx = int(db_m.get("peak_stuck_idle_in_tx") if has_stuck_metric else (db_m.get("peak_idle_in_tx") or 0))
    if idle_in_tx > int(cfg.soak_stop_db_idle_in_tx):
        reasons.append(f"Conexões 'idle in transaction' presas ({idle_in_tx}) > limite ({cfg.soak_stop_db_idle_in_tx})")
    waiting_lock = int(db_m.get("peak_waiting_lock") or 0)
    if waiting_lock > int(cfg.soak_stop_db_waiting_lock):
        reasons.append(f"Conexões aguardando lock ({waiting_lock}) > limite ({cfg.soak_stop_db_waiting_lock})")
    max_q_ms = _finite(db_m.get("max_active_query_ms")) or 0.0
    if max_q_ms > float(cfg.soak_stop_db_max_active_query_ms):
        reasons.append(f"Query ativa máxima ({max_q_ms}ms) > limite ({cfg.soak_stop_db_max_active_query_ms}ms)")
    srv_util = _finite(db_m.get("server_conn_utilization_peak_pct"))
    if srv_util is not None and srv_util >= float(cfg.soak_stop_db_pool_utilization_pct):
        reasons.append(
            f"Esgotamento de conexões do PostgreSQL ({srv_util}% >= {cfg.soak_stop_db_pool_utilization_pct}%)"
        )
    active_pool_util = _finite(db_m.get("active_pool_utilization_peak_pct"))
    if active_pool_util is not None and active_pool_util >= float(cfg.soak_stop_db_pool_utilization_pct):
        reasons.append(
            f"Saturação ativa do pool DB ({active_pool_util}% >= {cfg.soak_stop_db_pool_utilization_pct}%)"
        )

    # 5. Event loop lag, backend ping proxy, and CLOSE_WAIT sockets
    lag_p95 = _finite(loop_m.get("event_loop_lag_p95_ms"))
    if lag_p95 is not None and lag_p95 > float(cfg.soak_stop_event_loop_lag_p95_ms):
        reasons.append(
            f"Event loop lag P95 ({lag_p95}ms) > limite ({cfg.soak_stop_event_loop_lag_p95_ms}ms)"
        )
    ping_ep = endpoints.get("GET /net/ping") or {}
    ping_p95 = _finite(ping_ep.get("p95_ms"))
    if ping_p95 is not None and ping_p95 > float(cfg.soak_stop_backend_ping_p95_ms):
        reasons.append(
            f"Latência /net/ping P95 ({ping_p95}ms) > limite ({cfg.soak_stop_backend_ping_p95_ms}ms)"
        )
    cw_peak = int(sys_m.get("proc_tcp_close_wait_peak") or 0)
    if cw_peak > int(cfg.soak_stop_close_wait_conns):
        reasons.append(f"Sockets CLOSE_WAIT ({cw_peak}) > limite ({cfg.soak_stop_close_wait_conns})")

    # 5b. Hung / stalled requests (max_ms, in-flight age, timeouts)
    max_req_ms = _finite(ov.get("max_ms")) or 0.0
    if max_req_ms > float(cfg.soak_stop_max_request_ms):
        reasons.append(
            f"Latência máxima de requisição ({max_req_ms}ms) > teto crítico ({cfg.soak_stop_max_request_ms}ms) — possível requisição pendurada"
        )
    in_flight_age = _finite(loop_m.get("in_flight_max_age_ms")) or 0.0
    if in_flight_age > float(cfg.soak_stop_max_request_ms):
        reasons.append(
            f"Idade máxima de requisição in-flight ({in_flight_age}ms) > teto crítico ({cfg.soak_stop_max_request_ms}ms) — requisição pendurada"
        )
    timeouts = int(ov.get("timeouts") or 0)
    if timeouts >= int(cfg.soak_stop_hung_requests):
        reasons.append(
            f"Timeouts/requisições penduradas na janela ({timeouts}) >= limite ({cfg.soak_stop_hung_requests})"
        )

    # 6. Disk & log growth
    disk_used = _finite(sys_m.get("disk_used_peak_pct"))
    if disk_used is not None and disk_used > float(cfg.soak_stop_disk_used_pct):
        reasons.append(f"Uso de disco ({disk_used}%) > limite ({cfg.soak_stop_disk_used_pct}%)")
    disk_free = _finite(sys_m.get("disk_free_min_gb"))
    if disk_free is not None and disk_free < float(cfg.soak_stop_disk_free_gb):
        reasons.append(f"Espaço livre em disco ({disk_free} GB) < mínimo ({cfg.soak_stop_disk_free_gb} GB)")
    log_win_growth = _finite(sys_m.get("watched_growth_mb")) or 0.0
    if log_win_growth > float(cfg.soak_stop_log_growth_per_window_mb):
        reasons.append(
            f"Crescimento de logs/disco na janela (+{log_win_growth} MB) > limite ({cfg.soak_stop_log_growth_per_window_mb} MB)"
        )
    total_log_growth = cumulative_log_growth_mb + max(log_win_growth, 0.0)
    if total_log_growth > float(cfg.soak_stop_log_growth_total_mb):
        reasons.append(
            f"Crescimento acumulado de logs/disco (+{total_log_growth:.2f} MB) > teto ({cfg.soak_stop_log_growth_total_mb} MB)"
        )

    # 7. Host CPU & RAM pressure
    cpu_peak = _finite(sys_m.get("cpu_peak_pct")) or 0.0
    cpu_avg = _finite(sys_m.get("cpu_avg_pct")) or 0.0
    ram_peak = _finite(sys_m.get("ram_peak_pct")) or 0.0
    if cpu_peak > float(cfg.stop_cpu_pct):
        reasons.append(f"CPU pico do host ({cpu_peak}%) > limite ({cfg.stop_cpu_pct}%)")
    if cpu_avg > float(cfg.soak_stop_host_cpu_avg_pct):
        reasons.append(f"CPU média sustentada do host ({cpu_avg}%) > limite ({cfg.soak_stop_host_cpu_avg_pct}%)")
    if ram_peak > float(cfg.stop_ram_pct):
        reasons.append(f"RAM pico do host ({ram_peak}%) > limite ({cfg.stop_ram_pct}%)")

    return reasons


def check_live_soak_early_stop(
    *,
    sys_samples: Sequence[dict[str, Any]],
    db_samples: Sequence[dict[str, Any]],
    total_requests: int,
    unexpected_errors: int,
    http_5xx: int,
    loop_lag_samples_ms: Sequence[float],
    cfg: Any,
    baseline_rss_mb: float | None = None,
    consecutive_host_samples: int = 3,
    min_requests_for_err_rate: int = 30,
    in_flight_samples: Sequence[int] | None = None,
    max_in_flight_age_ms: float = 0.0,
    max_request_ms: float = 0.0,
    timeouts: int = 0,
) -> list[str]:
    """Intra-window fail-closed guard executed during monitor ticks to abort runaway soak early."""
    reasons: list[str] = []

    if total_requests >= min_requests_for_err_rate:
        err_pct = (unexpected_errors / total_requests) * 100.0
        # Live abort uses stricter soak threshold if >= 5 errors or > 2x soak cap
        soak_cap = float(cfg.soak_stop_unexpected_error_rate) * 100.0
        if err_pct > soak_cap and unexpected_errors >= 5:
            reasons.append(
                f"[early-stop] Taxa de erro em tempo real {err_pct:.2f}% ({unexpected_errors}/{total_requests}) > {soak_cap}%"
            )
    if http_5xx > int(cfg.soak_stop_http_5xx_per_window):
        reasons.append(f"[early-stop] HTTP 5xx em tempo real ({http_5xx}) > {cfg.soak_stop_http_5xx_per_window}")

    if db_samples:
        last_db = db_samples[-1]
        if int(last_db.get("delta_deadlocks") or 0) > 0:
            reasons.append(f"[early-stop] Deadlock PostgreSQL detectado ({last_db['delta_deadlocks']})")
        if "stuck_idle_in_tx" in last_db:
            if int(last_db.get("stuck_idle_in_tx") or 0) > int(cfg.soak_stop_db_idle_in_tx):
                reasons.append(
                    f"[early-stop] DB stuck_idle_in_tx(>5s)={last_db['stuck_idle_in_tx']} > {cfg.soak_stop_db_idle_in_tx}"
                )
        elif len(db_samples) >= consecutive_host_samples:
            tail_db = db_samples[-consecutive_host_samples:]
            if all(int(s.get("idle_in_tx") or 0) > int(cfg.soak_stop_db_idle_in_tx) for s in tail_db):
                reasons.append(
                    f"[early-stop] DB idle_in_tx persistente > {cfg.soak_stop_db_idle_in_tx} "
                    f"por {consecutive_host_samples} amostras consecutivas"
                )
        if (_finite(last_db.get("server_conn_utilization_pct")) or 0.0) >= float(cfg.soak_stop_db_pool_utilization_pct):
            reasons.append(
                f"[early-stop] Esgotamento de conexões DB ({last_db['server_conn_utilization_pct']}%)"
            )

    if sys_samples:
        last_sys = sys_samples[-1]
        disk_free = _finite(last_sys.get("disk_free_gb"))
        if disk_free is not None and disk_free < float(cfg.soak_stop_disk_free_gb):
            reasons.append(f"[early-stop] Espaço livre em disco crítico ({disk_free} GB)")
        disk_used = _finite(last_sys.get("disk_used_pct"))
        if disk_used is not None and disk_used > float(cfg.soak_stop_disk_used_pct):
            reasons.append(f"[early-stop] Uso de disco crítico ({disk_used}%)")
        rss_now = _finite(last_sys.get("proc_rss_mb"))
        if rss_now is not None:
            if rss_now > float(cfg.soak_stop_rss_peak_mb):
                reasons.append(f"[early-stop] RSS do alvo ({rss_now} MB) > teto ({cfg.soak_stop_rss_peak_mb} MB)")
            if baseline_rss_mb is not None and (rss_now - baseline_rss_mb) > float(cfg.soak_stop_rss_total_growth_mb):
                reasons.append(
                    f"[early-stop] Crescimento RSS (+{rss_now - baseline_rss_mb:.1f} MB) > teto ({cfg.soak_stop_rss_total_growth_mb} MB)"
                )
        cw_now = int(last_sys.get("proc_tcp_close_wait") or 0)
        if cw_now > int(cfg.soak_stop_close_wait_conns):
            reasons.append(f"[early-stop] Sockets CLOSE_WAIT ({cw_now}) > {cfg.soak_stop_close_wait_conns}")

        if len(sys_samples) >= consecutive_host_samples:
            tail = sys_samples[-consecutive_host_samples:]
            if all((_finite(s.get("cpu_pct")) or 0.0) > float(cfg.stop_cpu_pct) for s in tail):
                reasons.append(
                    f"[early-stop] CPU do host > {cfg.stop_cpu_pct}% por {consecutive_host_samples} amostras consecutivas"
                )
            if all((_finite(s.get("ram_pct")) or 0.0) > float(cfg.stop_ram_pct) for s in tail):
                reasons.append(
                    f"[early-stop] RAM do host > {cfg.stop_ram_pct}% por {consecutive_host_samples} amostras consecutivas"
                )

    # Require >= 70 samples (~7s) so initial client-pool startup doesn't false-trigger; check last 50 (~5s)
    if len(loop_lag_samples_ms) >= 70:
        recent = sorted(loop_lag_samples_ms[-50:])
        idx95 = min(len(recent) - 1, int((len(recent) - 1) * 0.95))
        if recent[idx95] > float(cfg.soak_stop_event_loop_lag_p95_ms) * 1.5:
            reasons.append(
                f"[early-stop] Event loop lag P95 recente ({recent[idx95]:.1f}ms) > "
                f"{float(cfg.soak_stop_event_loop_lag_p95_ms) * 1.5:.1f}ms"
            )

    # Hung / stalled request checks (active in-flight age, completed max_ms, timeouts, growing in-flight queue)
    if max_in_flight_age_ms > float(cfg.soak_stop_max_request_ms):
        reasons.append(
            f"[early-stop] Requisição pendurada in-flight ({max_in_flight_age_ms:.1f}ms) > "
            f"teto crítico ({cfg.soak_stop_max_request_ms}ms)"
        )
    if max_request_ms > float(cfg.soak_stop_max_request_ms):
        reasons.append(
            f"[early-stop] Latência máxima de requisição ({max_request_ms:.1f}ms) > "
            f"teto crítico ({cfg.soak_stop_max_request_ms}ms)"
        )
    if timeouts >= int(cfg.soak_stop_hung_requests):
        reasons.append(
            f"[early-stop] Timeouts/requisições penduradas em tempo real ({timeouts}) >= "
            f"{cfg.soak_stop_hung_requests}"
        )
    if in_flight_samples and len(in_flight_samples) >= 40:
        q_len = len(in_flight_samples) // 4
        q_means = [
            statistics.mean(in_flight_samples[i * q_len : (i + 1) * q_len])
            for i in range(4)
        ]
        if (
            q_means[0] < q_means[1] < q_means[2] < q_means[3]
            and q_means[3] >= max(q_means[0] * 2.0, q_means[0] + 5.0)
            and q_means[3] >= 5.0
        ):
            reasons.append(
                f"[early-stop] Acúmulo crescente de requisições in-flight "
                f"({q_means[0]:.1f} -> {q_means[3]:.1f}) indicando possível travamento/backpressure"
            )

    return reasons


def analyze_soak_report(
    stages: Sequence[dict[str, Any]],
    cfg: Any,
    *,
    aborted_reasons: Sequence[str] | None = None,
    integrity: dict[str, Any] | None = None,
    profile: str | None = None,
    require_complete_telemetry: bool | None = None,
) -> dict[str, Any]:
    """Compute window-by-window trends, leak classifications, recovery check, and overall soak stability."""
    aborted = list(aborted_reasons or [])
    enforce_complete = (
        bool(require_complete_telemetry)
        if require_complete_telemetry is not None
        else (profile in SOAK_PROFILES)
    )
    soak_windows = [
        st for st in stages
        if isinstance(st, dict) and not str(st.get("stage", "")).startswith("recovery")
    ]
    recovery_stages = [
        st for st in stages
        if isinstance(st, dict) and str(st.get("stage", "")).startswith("recovery")
    ]

    window_summaries: list[dict[str, Any]] = []
    p95_series: list[float] = []
    p99_series: list[float] = []
    rps_series: list[float] = []
    rss_end_series: list[float] = []
    private_end_series: list[float] = []
    db_conn_end_series: list[float] = []
    db_active_avg_series: list[float] = []
    threads_end_series: list[float] = []
    handles_end_series: list[float] = []
    lag_p95_series: list[float] = []
    ping_p95_series: list[float] = []
    log_growth_series: list[float] = []
    max_req_ms_series: list[float] = []
    in_flight_avg_series: list[float] = []
    in_flight_peak_series: list[float] = []
    in_flight_max_age_series: list[float] = []

    max_idle_in_tx = 0
    max_waiting_lock = 0
    total_deadlocks = 0
    max_close_wait = 0
    total_timeouts = 0
    max_in_flight_end = 0
    min_disk_free_gb: float | None = None
    max_disk_used_pct: float | None = None
    total_duration_soak_s = 0.0

    for st in soak_windows:
        ov = st.get("overall") or {}
        sys_m = st.get("sys_metrics") or {}
        db_m = st.get("db_metrics") or {}
        loop_m = st.get("loop_metrics") or {}
        eps = st.get("endpoints") or {}
        ping_ep = eps.get("GET /net/ping") or {}

        dur_s = _finite(st.get("duration_s")) or _finite(st.get("configured_duration_s")) or 0.0
        total_duration_soak_s += dur_s

        p95 = _finite(ov.get("p95_ms"))
        p99 = _finite(ov.get("p99_ms"))
        rps = _finite(ov.get("rps"))
        rss_end = _finite(sys_m.get("proc_rss_end_mb"))
        priv_end = _finite(sys_m.get("proc_private_end_mb"))
        db_end = _finite(db_m.get("end_total_connections"))
        if db_end is None:
            db_end = _finite(db_m.get("peak_total_connections"))
        db_act_avg = _finite(db_m.get("avg_active_connections"))
        threads_end = _finite(sys_m.get("proc_threads_end"))
        if threads_end is None:
            threads_end = _finite(sys_m.get("proc_threads_peak"))
        handles_end = _finite(sys_m.get("proc_handles_end"))
        lag_p95 = _finite(loop_m.get("event_loop_lag_p95_ms"))
        ping_p95 = _finite(ping_ep.get("p95_ms"))
        log_g = _finite(sys_m.get("watched_growth_mb"))
        max_req_ms = _finite(ov.get("max_ms"))
        in_flight_avg = _finite(loop_m.get("in_flight_avg"))
        in_flight_peak = _finite(loop_m.get("in_flight_peak"))
        in_flight_max_age = _finite(loop_m.get("in_flight_max_age_ms"))

        if p95 is not None:
            p95_series.append(p95)
        if p99 is not None:
            p99_series.append(p99)
        if rps is not None:
            rps_series.append(rps)
        if rss_end is not None:
            rss_end_series.append(rss_end)
        if priv_end is not None:
            private_end_series.append(priv_end)
        if db_end is not None:
            db_conn_end_series.append(db_end)
        if db_act_avg is not None:
            db_active_avg_series.append(db_act_avg)
        if threads_end is not None:
            threads_end_series.append(threads_end)
        if handles_end is not None:
            handles_end_series.append(handles_end)
        if lag_p95 is not None:
            lag_p95_series.append(lag_p95)
        if ping_p95 is not None:
            ping_p95_series.append(ping_p95)
        if log_g is not None:
            log_growth_series.append(log_g)
        if max_req_ms is not None:
            max_req_ms_series.append(max_req_ms)
        if in_flight_avg is not None:
            in_flight_avg_series.append(in_flight_avg)
        if in_flight_peak is not None:
            in_flight_peak_series.append(in_flight_peak)
        if in_flight_max_age is not None:
            in_flight_max_age_series.append(in_flight_max_age)

        total_timeouts += int(ov.get("timeouts") or 0)
        max_in_flight_end = max(max_in_flight_end, int(loop_m.get("in_flight_end") or 0))

        win_stuck_idle_tx = (
            int(db_m.get("peak_stuck_idle_in_tx") or 0)
            if "peak_stuck_idle_in_tx" in db_m
            else int(db_m.get("peak_idle_in_tx") or 0)
        )
        max_idle_in_tx = max(max_idle_in_tx, win_stuck_idle_tx)
        max_waiting_lock = max(max_waiting_lock, int(db_m.get("peak_waiting_lock") or 0))
        total_deadlocks += int(db_m.get("delta_deadlocks") or 0)
        max_close_wait = max(max_close_wait, int(sys_m.get("proc_tcp_close_wait_peak") or 0))
        df = _finite(sys_m.get("disk_free_min_gb"))
        if df is not None:
            min_disk_free_gb = df if min_disk_free_gb is None else min(min_disk_free_gb, df)
        du = _finite(sys_m.get("disk_used_peak_pct"))
        if du is not None:
            max_disk_used_pct = du if max_disk_used_pct is None else max(max_disk_used_pct, du)

        window_summaries.append(
            {
                "stage": st.get("stage"),
                "duration_s": dur_s,
                "total_requests": ov.get("total_requests"),
                "rps": rps,
                "p50_ms": _finite(ov.get("p50_ms")),
                "p95_ms": p95,
                "p99_ms": p99,
                "max_ms": max_req_ms,
                "timeouts": int(ov.get("timeouts") or 0),
                "unexpected_error_rate_pct": _finite(ov.get("unexpected_error_rate_pct")),
                "http_5xx_total": ov.get("http_5xx_total", ov.get("http_500", 0)),
                "cpu_avg_pct": _finite(sys_m.get("cpu_avg_pct")),
                "cpu_peak_pct": _finite(sys_m.get("cpu_peak_pct")),
                "ram_peak_pct": _finite(sys_m.get("ram_peak_pct")),
                "proc_rss_start_mb": _finite(sys_m.get("proc_rss_start_mb")),
                "proc_rss_end_mb": rss_end,
                "proc_private_end_mb": priv_end,
                "proc_threads_peak": sys_m.get("proc_threads_peak"),
                "proc_handles_end": handles_end,
                "proc_tcp_close_wait_peak": sys_m.get("proc_tcp_close_wait_peak"),
                "db_peak_total_connections": db_m.get("peak_total_connections"),
                "db_peak_active_connections": db_m.get("peak_active_connections"),
                "db_peak_idle_in_tx": db_m.get("peak_idle_in_tx"),
                "db_delta_deadlocks": db_m.get("delta_deadlocks"),
                "event_loop_lag_p95_ms": lag_p95,
                "in_flight_peak": loop_m.get("in_flight_peak"),
                "in_flight_avg": in_flight_avg,
                "in_flight_max_age_ms": in_flight_max_age,
                "backend_ping_p95_ms": ping_p95,
                "watched_growth_mb": log_g,
            }
        )

    hours = max(total_duration_soak_s / 3600.0, 1e-6)

    # --- 1. Memory / RSS & Heap leak classification ---
    rss_start_first = _finite((soak_windows[0].get("sys_metrics") or {}).get("proc_rss_start_mb")) if soak_windows else None
    rss_delta_mb = (
        round(rss_end_series[-1] - (rss_start_first if rss_start_first is not None else rss_end_series[0]), 2)
        if rss_end_series
        else None
    )
    rss_slope = _linear_slope(rss_end_series) if len(rss_end_series) >= 2 else None
    rss_mb_per_hour = round(rss_delta_mb / hours, 2) if rss_delta_mb is not None and total_duration_soak_s > 0 else None
    rss_inc, rss_trans = _monotonic_increases(rss_end_series, min_step=0.25)

    priv_start_first = _finite((soak_windows[0].get("sys_metrics") or {}).get("proc_private_start_mb")) if soak_windows else None
    priv_delta_mb = (
        round(private_end_series[-1] - (priv_start_first if priv_start_first is not None else private_end_series[0]), 2)
        if private_end_series
        else None
    )
    priv_slope = _linear_slope(private_end_series) if len(private_end_series) >= 2 else None

    short_window = total_duration_soak_s < 7200.0
    duration_min = round(total_duration_soak_s / 60.0, 1)
    mem_sensitivity_mb_per_hour = (
        {
            "watch_min_mb_per_hour": round(5.0 / hours, 1),
            "suspected_leak_min_mb_per_hour": round(15.0 / hours, 1),
            "confirmed_leak_min_mb_per_hour": round(30.0 / hours, 1),
            "statistical_power": "limited_short_window" if short_window else "adequate",
        }
        if total_duration_soak_s > 0
        else None
    )
    mem_label: str | None = None

    if not rss_end_series:
        mem_status = "NOT_MEASURED"
        mem_reason = "PID alvo não monitorado (proc_rss_mb ausente)."
    else:
        baseline_rss = rss_start_first if rss_start_first and rss_start_first > 0 else max(rss_end_series[0], 1.0)
        rss_pct_growth = (rss_delta_mb or 0.0) / baseline_rss * 100.0
        mono_ratio = (rss_inc / rss_trans) if rss_trans > 0 else 0.0
        if (
            len(rss_end_series) >= 3
            and mono_ratio >= 0.75
            and (rss_slope or 0.0) >= 5.0
            and ((rss_delta_mb or 0.0) >= 30.0 or rss_pct_growth >= 25.0)
        ):
            mem_status = "CONFIRMED_LEAK"
            mem_reason = (
                f"RSS cresceu monotonicamente ({rss_inc}/{rss_trans} transições), "
                f"delta=+{rss_delta_mb} MB ({rss_pct_growth:.1f}%), slope=+{rss_slope} MB/janela."
            )
        elif (
            len(rss_end_series) >= 3
            and (
                ((rss_slope or 0.0) >= 2.0 and (rss_delta_mb or 0.0) >= 15.0)
                or ((priv_slope or 0.0) >= 2.0 and (priv_delta_mb or 0.0) >= 15.0)
            )
        ):
            mem_status = "SUSPECTED_LEAK"
            mem_reason = (
                f"Tendência sustentada de crescimento de memória: RSS delta=+{rss_delta_mb} MB "
                f"(slope={rss_slope} MB/janela), private/heap delta={priv_delta_mb} MB."
            )
        elif (rss_delta_mb or 0.0) >= 5.0 or (rss_slope is not None and rss_slope >= 0.5 and (rss_delta_mb or 0.0) >= 3.0):
            mem_status = "WATCH"
            mem_reason = (
                f"Deriva leve de RSS (+{rss_delta_mb} MB, slope={rss_slope} MB/janela); "
                "compatível com aquecimento/fragmentação de arenas Python, validar em janela 2h/4h."
            )
        else:
            mem_status = "NO_LEAK"
            if short_window and total_duration_soak_s > 0:
                susp_rate = round(15.0 / hours, 1)
                conf_rate = round(30.0 / hours, 1)
                mem_label = (
                    f"Sem vazamento detectável acima do limiar estatístico em {duration_min:.0f} min"
                )
                mem_reason = (
                    f"Sem vazamento detectável acima do limiar estatístico em {duration_min:.0f} min "
                    f"(suspeita >= {susp_rate} MB/h, confirmação >= {conf_rate} MB/h; "
                    f"delta={rss_delta_mb:+.2f} MB, slope={rss_slope} MB/janela). "
                    "Apenas janelas 2h/4h têm poder estatístico para vazamentos lentos (~10 MB/h)."
                )
            else:
                susp_rate = round(15.0 / hours, 1) if total_duration_soak_s > 0 else None
                mem_label = "Sem vazamento detectável"
                mem_reason = (
                    f"Sem vazamento detectável na janela de {round(hours, 2)}h "
                    f"(limiar suspeita >= {susp_rate} MB/h; "
                    f"delta={rss_delta_mb:+.2f} MB, slope={rss_slope} MB/janela)."
                )

    # --- 2. DB connections / pool leak classification ---
    db_conn_delta = round(db_conn_end_series[-1] - db_conn_end_series[0], 2) if len(db_conn_end_series) >= 2 else None
    db_active_slope = _linear_slope(db_active_avg_series) if len(db_active_avg_series) >= 2 else None
    if not db_conn_end_series and total_deadlocks == 0 and max_idle_in_tx == 0:
        db_status = "NOT_MEASURED"
        db_reason = "Métricas de PostgreSQL ausentes."
    elif total_deadlocks > 0 or max_idle_in_tx > int(cfg.soak_stop_db_idle_in_tx) or max_waiting_lock > int(cfg.soak_stop_db_waiting_lock):
        db_status = "CONFIRMED_LEAK"
        db_reason = (
            f"Anomalia crítica no banco: deadlocks={total_deadlocks}, "
            f"idle_in_tx_pico={max_idle_in_tx}, waiting_lock_pico={max_waiting_lock}."
        )
    elif max_idle_in_tx > 0 or (db_conn_delta is not None and db_conn_delta >= 5 and _monotonic_increases(db_conn_end_series, min_step=0.5)[0] >= 2):
        db_status = "SUSPECTED_LEAK"
        db_reason = f"Crescimento contínuo de conexões DB (delta=+{db_conn_delta}) ou idle_in_tx_pico={max_idle_in_tx}."
    else:
        db_status = "NO_LEAK"
        db_reason = (
            f"Pool DB estável (conexões fim={db_conn_end_series[-1] if db_conn_end_series else 0}, "
            f"idle_in_tx=0, waiting_lock=0, deadlocks=0)."
        )

    # --- 3. Threads / handles / sockets leak classification ---
    threads_delta = int(threads_end_series[-1] - threads_end_series[0]) if len(threads_end_series) >= 2 else None
    handles_delta = int(handles_end_series[-1] - handles_end_series[0]) if len(handles_end_series) >= 2 else None
    t_inc, t_trans = _monotonic_increases(threads_end_series, min_step=0.5)
    h_inc, h_trans = _monotonic_increases(handles_end_series, min_step=5.0)
    if not threads_end_series and not handles_end_series:
        res_status = "NOT_MEASURED"
        res_reason = "Threads/handles do processo alvo não coletados."
    elif (
        max_close_wait > 10
        or (threads_delta is not None and threads_delta >= 10 and t_trans >= 2 and t_inc / t_trans >= 0.75)
        or (handles_delta is not None and handles_delta >= 200 and h_trans >= 2 and h_inc / h_trans >= 0.75)
    ):
        res_status = "CONFIRMED_LEAK"
        res_reason = (
            f"Vazamento de descritores/threads/sockets: threads_delta={threads_delta}, "
            f"handles_delta={handles_delta}, close_wait_pico={max_close_wait}."
        )
    elif max_close_wait > 0 or (handles_delta is not None and handles_delta >= 50) or (threads_delta is not None and threads_delta >= 5):
        res_status = "WATCH"
        res_reason = (
            f"Elevação moderada de recursos: threads_delta={threads_delta}, "
            f"handles_delta={handles_delta}, close_wait_pico={max_close_wait}."
        )
    else:
        res_status = "NO_LEAK"
        res_reason = (
            f"Threads/handles/sockets estáveis (threads_delta={threads_delta}, "
            f"handles_delta={handles_delta}, close_wait_pico={max_close_wait})."
        )

    # --- 4. Latency & throughput stability ---
    p95_delta = round(p95_series[-1] - p95_series[0], 2) if len(p95_series) >= 2 else 0.0
    p99_delta = round(p99_series[-1] - p99_series[0], 2) if len(p99_series) >= 2 else 0.0
    p95_ratio = round(p95_series[-1] / p95_series[0], 3) if len(p95_series) >= 2 and p95_series[0] > 0 else 1.0
    p99_ratio = round(p99_series[-1] / p99_series[0], 3) if len(p99_series) >= 2 and p99_series[0] > 0 else 1.0
    rps_delta_pct = (
        round(((rps_series[-1] - rps_series[0]) / rps_series[0]) * 100.0, 2)
        if len(rps_series) >= 2 and rps_series[0] > 0
        else 0.0
    )
    p95_slope = _linear_slope(p95_series)
    p99_slope = _linear_slope(p99_series)

    max_p95 = max(p95_series) if p95_series else 0.0
    max_p99 = max(p99_series) if p99_series else 0.0
    if (
        max_p95 > float(cfg.target_api_p95_ms)
        or max_p99 > float(cfg.target_api_p99_ms)
        or (len(p95_series) >= 3 and p95_ratio >= 1.5 and p95_series[-1] > 150.0 and p95_slope > 0)
        or rps_delta_pct <= -20.0
    ):
        lat_status = "DEGRADED"
        lat_reason = (
            f"Degradação de latência/vazão: P95 máx={max_p95}ms (ratio={p95_ratio}x), "
            f"P99 máx={max_p99}ms (ratio={p99_ratio}x), RPS delta={rps_delta_pct:+.1f}%."
        )
    elif (p95_ratio >= 1.25 and p95_delta >= 30.0) or (p99_ratio >= 1.5 and p99_delta >= 100.0):
        lat_status = "DRIFT_WATCH"
        lat_reason = (
            f"Deriva moderada dentro das metas: P95 delta={p95_delta:+.2f}ms ({p95_ratio}x), "
            f"P99 delta={p99_delta:+.2f}ms ({p99_ratio}x)."
        )
    else:
        lat_status = "STABLE"
        lat_reason = (
            f"Latência e vazão estáveis: P95 máx={max_p95}ms, P99 máx={max_p99}ms, "
            f"RPS delta={rps_delta_pct:+.1f}%."
        )

    # --- 5. Event loop / queue stability ---
    max_lag_p95 = max(lag_p95_series) if lag_p95_series else None
    max_ping_p95 = max(ping_p95_series) if ping_p95_series else None
    if max_lag_p95 is None and max_ping_p95 is None:
        loop_status = "NOT_MEASURED"
        loop_reason = "Event loop lag e /net/ping não coletados."
    elif (
        (max_lag_p95 is not None and max_lag_p95 > float(cfg.soak_stop_event_loop_lag_p95_ms) * 0.6)
        or (max_ping_p95 is not None and max_ping_p95 > float(cfg.soak_stop_backend_ping_p95_ms) * 0.5)
    ):
        loop_status = "DEGRADED"
        loop_reason = f"Fila/event loop degradado: lag_p95_máx={max_lag_p95}ms, ping_p95_máx={max_ping_p95}ms."
    elif (max_lag_p95 is not None and max_lag_p95 > 50.0) or (max_ping_p95 is not None and max_ping_p95 > 80.0):
        loop_status = "WATCH"
        loop_reason = f"Event loop/ping com oscilação leve: lag_p95_máx={max_lag_p95}ms, ping_p95_máx={max_ping_p95}ms."
    else:
        loop_status = "STABLE"
        loop_reason = f"Event loop e filas estáveis: lag_p95_máx={max_lag_p95}ms, ping_p95_máx={max_ping_p95}ms."

    # --- 5b. Hung / stalled requests & in-flight queue growth ---
    max_req_ms_peak = max(max_req_ms_series) if max_req_ms_series else None
    in_flight_max_age_peak = max(in_flight_max_age_series) if in_flight_max_age_series else None
    in_flight_avg_slope = _linear_slope(in_flight_avg_series) if len(in_flight_avg_series) >= 2 else None
    if_inc, if_trans = _monotonic_increases(in_flight_avg_series, min_step=0.5)
    in_flight_growing = (
        len(in_flight_avg_series) >= 3
        and if_trans >= 2
        and (if_inc / if_trans) >= 0.75
        and (in_flight_avg_series[-1] - in_flight_avg_series[0]) >= 2.0
        and in_flight_avg_series[-1] >= max(in_flight_avg_series[0] * 2.0, 3.0)
    )
    if (
        (max_req_ms_peak is not None and max_req_ms_peak > float(cfg.soak_stop_max_request_ms))
        or (in_flight_max_age_peak is not None and in_flight_max_age_peak > float(cfg.soak_stop_max_request_ms))
        or total_timeouts >= int(cfg.soak_stop_hung_requests)
        or max_in_flight_end > 0
        or in_flight_growing
    ):
        hung_status = "DEGRADED"
        hung_reason = (
            f"Sinal de requisição pendurada/travamento: max_ms_pico={max_req_ms_peak}ms, "
            f"in_flight_max_age={in_flight_max_age_peak}ms, timeouts={total_timeouts}, "
            f"in_flight_end={max_in_flight_end}, in_flight_growing={in_flight_growing}."
        )
    elif (
        (max_req_ms_peak is not None and max_req_ms_peak > float(cfg.soak_watch_max_request_ms))
        or total_timeouts > 0
    ):
        hung_status = "WATCH"
        hung_reason = (
            f"Outliers de latência máxima acima do limiar de observação "
            f"(max_ms_pico={max_req_ms_peak}ms > {cfg.soak_watch_max_request_ms}ms, timeouts={total_timeouts}), "
            "sem acúmulo de in-flight ou travamento crítico."
        )
    else:
        hung_status = "STABLE"
        hung_reason = (
            f"Sem requisições penduradas (max_ms_pico={max_req_ms_peak}ms, "
            f"in_flight_max_age={in_flight_max_age_peak}ms, timeouts={total_timeouts}, in_flight_end={max_in_flight_end})."
        )

    # --- 6. Disk & log stability ---
    total_log_growth_mb = round(sum(log_growth_series), 3) if log_growth_series else None
    if total_log_growth_mb is None and min_disk_free_gb is None:
        disk_status = "NOT_MEASURED"
        disk_reason = "Uso de disco/logs não coletado."
    elif (
        (min_disk_free_gb is not None and min_disk_free_gb < float(cfg.soak_stop_disk_free_gb))
        or (max_disk_used_pct is not None and max_disk_used_pct > float(cfg.soak_stop_disk_used_pct))
        or (total_log_growth_mb is not None and total_log_growth_mb > float(cfg.soak_stop_log_growth_total_mb) * 0.5)
    ):
        disk_status = "EXCESSIVE_GROWTH"
        disk_reason = (
            f"Crescimento elevado de logs/disco: log_delta=+{total_log_growth_mb} MB, "
            f"disco_uso_pico={max_disk_used_pct}%, livre_min={min_disk_free_gb} GB."
        )
    elif total_log_growth_mb is not None and total_log_growth_mb > 50.0:
        disk_status = "WATCH"
        disk_reason = f"Crescimento moderado de logs (+{total_log_growth_mb} MB)."
    else:
        disk_status = "STABLE"
        disk_reason = (
            f"Disco/logs estáveis (log_delta={total_log_growth_mb} MB, "
            f"disco_uso_pico={max_disk_used_pct}%, livre_min={min_disk_free_gb} GB)."
        )

    # --- 7. Post-load recovery evaluation ---
    if not recovery_stages:
        rec_status = "NOT_EXECUTED"
        rec_detail: dict[str, Any] = {"status": rec_status, "reason": "Estágio recovery_post_soak não incluído."}
    else:
        rec = recovery_stages[-1]
        r_ov = rec.get("overall") or {}
        r_sys = rec.get("sys_metrics") or {}
        r_db = rec.get("db_metrics") or {}
        r_p95 = _finite(r_ov.get("p95_ms")) or 0.0
        r_p99 = _finite(r_ov.get("p99_ms")) or 0.0
        r_err = _finite(r_ov.get("unexpected_error_rate_pct")) or 0.0
        r_rss_delta = _finite(r_sys.get("proc_rss_delta_mb"))
        r_idle_tx = (
            int(r_db.get("peak_stuck_idle_in_tx") or 0)
            if "peak_stuck_idle_in_tx" in r_db
            else int(r_db.get("peak_idle_in_tx") or 0)
        )
        rec_issues: list[str] = []
        if r_p95 > float(cfg.target_api_p95_ms):
            rec_issues.append(f"P95 recuperação {r_p95}ms > {cfg.target_api_p95_ms}ms")
        if r_p99 > float(cfg.target_api_p99_ms):
            rec_issues.append(f"P99 recuperação {r_p99}ms > {cfg.target_api_p99_ms}ms")
        if r_err > float(cfg.target_unexpected_error_rate) * 100.0:
            rec_issues.append(f"Erro recuperação {r_err}% > meta")
        if r_idle_tx > 0:
            rec_issues.append(f"idle_in_tx pós-carga={r_idle_tx}")
        if r_rss_delta is not None and r_rss_delta > 15.0:
            rec_issues.append(f"RSS continuou subindo na recuperação (+{r_rss_delta} MB)")
        rec_status = "FAILED" if rec_issues else "PASSED"
        rec_detail = {
            "status": rec_status,
            "stage": rec.get("stage"),
            "p95_ms": r_p95,
            "p99_ms": r_p99,
            "unexpected_error_rate_pct": r_err,
            "proc_rss_start_mb": _finite(r_sys.get("proc_rss_start_mb")),
            "proc_rss_end_mb": _finite(r_sys.get("proc_rss_end_mb")),
            "proc_rss_delta_mb": r_rss_delta,
            "db_peak_active_connections": r_db.get("peak_active_connections"),
            "db_peak_idle_in_tx": r_idle_tx,
            "issues": rec_issues,
        }

    # --- 8. Integrity summary ---
    integrity_failed = bool(integrity is not None and integrity.get("passed") is False)
    integrity_status = (
        "NOT_EXECUTED"
        if integrity is None
        else ("PASSED" if integrity.get("passed") is True else "FAILED")
    )

    # --- 9. Overall stability classification ---
    classifications = {
        "memory_leak": {
            "status": mem_status,
            "label": mem_label or mem_status,
            "reason": mem_reason,
            "sensitivity_mb_per_hour": mem_sensitivity_mb_per_hour,
        },
        "db_connection_leak": {"status": db_status, "reason": db_reason},
        "resource_handle_leak": {"status": res_status, "reason": res_reason},
        "latency_stability": {"status": lat_status, "reason": lat_reason},
        "event_loop_stability": {"status": loop_status, "reason": loop_reason},
        "hung_request_stability": {"status": hung_status, "reason": hung_reason},
        "disk_log_stability": {"status": disk_status, "reason": disk_reason},
        "recovery_post_load": rec_detail,
        "data_integrity": {"status": integrity_status},
    }

    missing_telemetry: list[str] = []
    for dim_key, dim_status in (
        ("memory_leak", mem_status),
        ("db_connection_leak", db_status),
        ("resource_handle_leak", res_status),
        ("recovery_post_load", rec_status),
        ("data_integrity", integrity_status),
    ):
        if dim_status in ("NOT_MEASURED", "NOT_EXECUTED"):
            missing_telemetry.append(f"{dim_key}={dim_status}")

    leak_statuses = (mem_status, db_status, res_status)
    if aborted:
        overall = "INTERROMPIDO_POR_CRITERIO_DE_PARADA"
    elif "CONFIRMED_LEAK" in leak_statuses:
        overall = "VAZAMENTO_CONFIRMADO"
    elif (
        "SUSPECTED_LEAK" in leak_statuses
        or lat_status == "DEGRADED"
        or loop_status == "DEGRADED"
        or hung_status == "DEGRADED"
        or disk_status == "EXCESSIVE_GROWTH"
        or rec_status == "FAILED"
        or integrity_failed
    ):
        overall = "DEGRADACAO_DETECTADA"
    elif enforce_complete and missing_telemetry:
        overall = "INCONCLUSIVO"
    elif (
        "WATCH" in (mem_status, res_status, loop_status, hung_status, disk_status)
        or lat_status == "DRIFT_WATCH"
    ):
        overall = "ESTAVEL_COM_OBSERVACOES"
    else:
        overall = "ESTAVEL"

    # Check web degradation signal for BUG-0093 correlation
    web_endpoints = ("GET /catalog/home", "GET /catalog/games", "GET /catalog/games/{slug}")
    web_p95_peak = 0.0
    web_p99_peak = 0.0
    for st in soak_windows:
        eps = st.get("endpoints") or {}
        for wep in web_endpoints:
            ep_m = eps.get(wep) or {}
            web_p95_peak = max(web_p95_peak, _finite(ep_m.get("p95_ms")) or 0.0)
            web_p99_peak = max(web_p99_peak, _finite(ep_m.get("p99_ms")) or 0.0)
    bug_0093_degradation = (
        web_p95_peak > float(cfg.target_api_p95_ms)
        or web_p99_peak > float(cfg.target_api_p99_ms)
        or lat_status == "DEGRADED"
    )

    return {
        "overall_classification": overall,
        "profile": profile,
        "require_complete_telemetry": enforce_complete,
        "missing_telemetry": missing_telemetry,
        "windows_analyzed": len(soak_windows),
        "sustained_duration_s": round(total_duration_soak_s, 2),
        "trends": {
            "p95_delta_ms": p95_delta,
            "p95_slope_ms_per_window": p95_slope,
            "p95_ratio_last_vs_first": p95_ratio,
            "p99_delta_ms": p99_delta,
            "p99_slope_ms_per_window": p99_slope,
            "p99_ratio_last_vs_first": p99_ratio,
            "rps_delta_pct": rps_delta_pct,
            "rss_delta_mb": rss_delta_mb,
            "rss_slope_mb_per_window": rss_slope,
            "rss_projected_mb_per_hour": rss_mb_per_hour,
            "private_mem_delta_mb": priv_delta_mb,
            "private_mem_slope_mb_per_window": priv_slope,
            "db_conn_delta": db_conn_delta,
            "db_active_slope_per_window": db_active_slope,
            "threads_delta": threads_delta,
            "handles_delta": handles_delta,
            "close_wait_peak": max_close_wait,
            "max_request_ms_peak": max_req_ms_peak,
            "in_flight_max_age_ms_peak": in_flight_max_age_peak,
            "in_flight_avg_slope": in_flight_avg_slope,
            "total_timeouts": total_timeouts,
            "log_growth_total_mb": total_log_growth_mb,
        },
        "classifications": classifications,
        "bug_0093_signal": {
            "detected": bug_0093_degradation,
            "reference": "https://trello.com/c/mgHUgXU5",
            "web_catalog_p95_peak_ms": round(web_p95_peak, 2),
            "web_catalog_p99_peak_ms": round(web_p99_peak, 2),
        },
        "windows": window_summaries,
    }


def snapshot_db_integrity(database_url: str) -> dict[str, Any]:
    """Capture fail-closed data integrity snapshot on isolated QA PostgreSQL database."""
    safe_url = assert_safe_database_url(database_url)
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(safe_url, row_factory=dict_row, autocommit=True, connect_timeout=3) as conn:
        identity = verify_live_database_identity(conn)

        counts = conn.execute(
            """
            SELECT
              (SELECT count(*) FROM users) AS users_count,
              (SELECT count(*) FROM games) AS games_count,
              (SELECT count(*) FROM consoles) AS consoles_count,
              (SELECT count(*) FROM console_agents) AS agents_count,
              (SELECT count(*) FROM reservations) AS reservations_count,
              (SELECT count(*) FROM payments) AS payments_count,
              (SELECT count(*) FROM favorites) AS favorites_count,
              (SELECT count(*) FROM queue_entries WHERE status IN ('waiting', 'next', 'playing')) AS active_queue_entries_count
            """
        ).fetchone()

        # Overlapping active reservations on the same console
        overlapping_res = conn.execute(
            """
            SELECT count(*) AS cnt
            FROM reservations r1
            JOIN reservations r2
              ON r1.console_id = r2.console_id
             AND r1.id < r2.id
             AND r1.status IN ('pending_payment', 'confirmed', 'active')
             AND r2.status IN ('pending_payment', 'confirmed', 'active')
             AND tstzrange(r1.starts_at, r1.ends_at, '[)') && tstzrange(r2.starts_at, r2.ends_at, '[)')
            """
        ).fetchone()

        # Duplicate approved payments per reservation
        dup_payments = conn.execute(
            """
            SELECT count(*) AS cnt
            FROM (
              SELECT reservation_id
              FROM payments
              WHERE status = 'approved'
              GROUP BY reservation_id
              HAVING count(*) > 1
            ) t
            """
        ).fetchone()

        # Stuck sessions / locks in pg_stat_activity
        pg_health = conn.execute(
            """
            SELECT
              count(*) FILTER (WHERE state = 'idle in transaction') AS idle_in_tx,
              count(*) FILTER (WHERE wait_event_type = 'Lock') AS waiting_lock,
              count(*) AS total_connections
            FROM pg_stat_activity
            WHERE datname = current_database()
              AND pid <> pg_backend_pid()
            """
        ).fetchone()

        db_stat = conn.execute(
            """
            SELECT deadlocks, xact_commit, xact_rollback, pg_database_size(current_database()) AS db_size_bytes
            FROM pg_stat_database
            WHERE datname = current_database()
            """
        ).fetchone()

        agent_hb = conn.execute(
            """
            SELECT max(last_heartbeat_at)::text AS latest_agent_heartbeat
            FROM console_agents
            WHERE is_simulated = true
            """
        ).fetchone()

    return {
        "database": identity["database"],
        "counts": {k: int(v) for k, v in dict(counts).items()} if counts else {},
        "overlapping_active_reservations": int(overlapping_res["cnt"]) if overlapping_res else 0,
        "duplicate_approved_payments": int(dup_payments["cnt"]) if dup_payments else 0,
        "idle_in_tx": int(pg_health["idle_in_tx"]) if pg_health else 0,
        "waiting_lock": int(pg_health["waiting_lock"]) if pg_health else 0,
        "total_connections": int(pg_health["total_connections"]) if pg_health else 0,
        "deadlocks_cumulative": int(db_stat["deadlocks"]) if db_stat else 0,
        "db_size_mb": round(float(db_stat["db_size_bytes"]) / (1024 * 1024), 2) if db_stat else 0.0,
        "latest_agent_heartbeat": agent_hb["latest_agent_heartbeat"] if agent_hb else None,
    }


def evaluate_db_integrity(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    post_health: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare pre/post soak database snapshots and post-soak /health for objective integrity pass/fail."""
    anomalies: list[str] = []
    checks: list[dict[str, Any]] = []

    b_counts = before.get("counts") or {}
    a_counts = after.get("counts") or {}
    for entity in ("users_count", "games_count", "consoles_count", "agents_count"):
        ok = a_counts.get(entity) == b_counts.get(entity) and (a_counts.get(entity) or 0) > 0
        checks.append(
            {
                "check": f"core_entity_preserved:{entity}",
                "before": b_counts.get(entity),
                "after": a_counts.get(entity),
                "passed": ok,
            }
        )
        if not ok:
            anomalies.append(f"Divergência em {entity}: antes={b_counts.get(entity)}, depois={a_counts.get(entity)}")

    overlap_ok = int(after.get("overlapping_active_reservations", 0)) == 0
    checks.append(
        {
            "check": "zero_overlapping_active_reservations",
            "after": after.get("overlapping_active_reservations", 0),
            "passed": overlap_ok,
        }
    )
    if not overlap_ok:
        anomalies.append(f"Reservas ativas sobrepostas: {after.get('overlapping_active_reservations')}")

    dup_pay_ok = int(after.get("duplicate_approved_payments", 0)) == 0
    checks.append(
        {
            "check": "zero_duplicate_approved_payments",
            "after": after.get("duplicate_approved_payments", 0),
            "passed": dup_pay_ok,
        }
    )
    if not dup_pay_ok:
        anomalies.append(f"Pagamentos aprovados duplicados: {after.get('duplicate_approved_payments')}")

    deadlock_delta = int(after.get("deadlocks_cumulative", 0)) - int(before.get("deadlocks_cumulative", 0))
    deadlock_ok = deadlock_delta == 0
    checks.append({"check": "zero_deadlocks_delta", "delta": deadlock_delta, "passed": deadlock_ok})
    if not deadlock_ok:
        anomalies.append(f"Deadlocks durante soak: delta={deadlock_delta}")

    idle_tx_ok = int(after.get("idle_in_tx", 0)) == 0
    checks.append({"check": "zero_idle_in_tx_post_soak", "after": after.get("idle_in_tx", 0), "passed": idle_tx_ok})
    if not idle_tx_ok:
        anomalies.append(f"Transações presas pós-soak (idle_in_tx={after.get('idle_in_tx')})")

    lock_ok = int(after.get("waiting_lock", 0)) == 0
    checks.append({"check": "zero_waiting_locks_post_soak", "after": after.get("waiting_lock", 0), "passed": lock_ok})
    if not lock_ok:
        anomalies.append(f"Locks pendentes pós-soak (waiting_lock={after.get('waiting_lock')})")

    if post_health is not None:
        health_ok = post_health.get("status") == "ok" and post_health.get("database") is True
        checks.append(
            {
                "check": "post_soak_health_ok",
                "status": post_health.get("status"),
                "database": post_health.get("database"),
                "passed": health_ok,
            }
        )
        if not health_ok:
            anomalies.append(f"/health pós-soak degradado: {post_health}")

    return {
        "passed": len(anomalies) == 0,
        "checks": checks,
        "anomalies": anomalies,
        "before": before,
        "after": after,
        "favorites_delta": int(a_counts.get("favorites_count", 0)) - int(b_counts.get("favorites_count", 0)),
        "db_size_delta_mb": round(float(after.get("db_size_mb", 0.0)) - float(before.get("db_size_mb", 0.0)), 2),
    }


def build_progressive_schedule_status(
    executed_profile: str | None,
    *,
    executed_status: str | None = None,
    overall_classification: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Build explicit progressive schedule (30m / 2h / 4h); never marks unexecuted windows as approved."""
    schedule: dict[str, dict[str, Any]] = {}
    for prof_key in ("30m", "2h", "4h"):
        spec = SOAK_PROFILES[prof_key]
        if executed_profile == prof_key:
            schedule[prof_key] = {
                "label": spec["label"],
                "status": "EXECUTADO",
                "approved": executed_status == "passed",
                "evaluation_status": executed_status,
                "stability_classification": overall_classification,
                "windows": spec["windows"],
                "window_duration_s": spec["window_duration_s"],
                "sustained_duration_s": spec["sustained_duration_s"],
                "recovery_duration_s": spec["recovery_duration_s"],
                "recommended_vus": spec["recommended_vus"],
                "recommended_max_rps": spec["recommended_max_rps"],
                "requires_long_soak_auth": bool(spec.get("requires_long_soak_auth", False)),
                "required_env_ceilings": spec["required_env_ceilings"],
            }
        else:
            schedule[prof_key] = {
                "label": spec["label"],
                "status": "PENDENTE / AGUARDANDO JANELA AUTORIZADA",
                "approved": False,
                "evaluation_status": "not_executed",
                "stability_classification": "NAO_EXECUTADO",
                "windows": spec["windows"],
                "window_duration_s": spec["window_duration_s"],
                "sustained_duration_s": spec["sustained_duration_s"],
                "recovery_duration_s": spec["recovery_duration_s"],
                "recommended_vus": spec["recommended_vus"],
                "recommended_max_rps": spec["recommended_max_rps"],
                "requires_long_soak_auth": bool(spec.get("requires_long_soak_auth", False)),
                "required_env_ceilings": spec["required_env_ceilings"],
            }
    return schedule
