"""Configuration and low-ceiling safety thresholds for isolated QA performance tests."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from helpers.safety import (
    DEFAULT_MAX_AGENT_SESSIONS,
    DEFAULT_MAX_COST_BRL,
    DEFAULT_MAX_DURATION_S,
    DEFAULT_MAX_REQUESTS,
    DEFAULT_MAX_RPS,
    DEFAULT_MAX_VUS,
    DEFAULT_MAX_VU_SECONDS,
    SafetyError,
)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Variável {name} inválida: {raw!r}.") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Variável {name} inválida: {raw!r}.") from exc


@dataclass
class PerfConfig:
    # Target URLs have NO implicit defaults: absent configuration blocks execution.
    base_url: str = field(default_factory=lambda: os.getenv("PERF_BASE_URL", ""))
    frontend_url: str = field(
        default_factory=lambda: os.getenv("PERF_FRONTEND_URL") or os.getenv("FRONTEND_URL", "")
    )
    database_url: str = field(default_factory=lambda: os.getenv("PERF_DATABASE_URL", ""))

    # Low default safety ceilings (VUs, RPS, duration, requests, VU*s, cost).
    max_vus_limit: int = field(default_factory=lambda: _env_int("PERF_MAX_VUS", DEFAULT_MAX_VUS))
    max_rps_limit: float = field(default_factory=lambda: _env_float("PERF_MAX_RPS", DEFAULT_MAX_RPS))
    max_duration_s_limit: int = field(
        default_factory=lambda: _env_int("PERF_MAX_DURATION_S", DEFAULT_MAX_DURATION_S)
    )
    max_requests_limit: int = field(
        default_factory=lambda: _env_int("PERF_MAX_REQUESTS", DEFAULT_MAX_REQUESTS)
    )
    max_vu_seconds_limit: int = field(
        default_factory=lambda: _env_int("PERF_MAX_VU_SECONDS", DEFAULT_MAX_VU_SECONDS)
    )
    max_cost_brl_limit: float = field(
        default_factory=lambda: _env_float("PERF_MAX_COST_BRL", DEFAULT_MAX_COST_BRL)
    )
    max_agent_sessions_limit: int = field(
        default_factory=lambda: _env_int("PERF_AGENT_MAX_SESSIONS", DEFAULT_MAX_AGENT_SESSIONS)
    )

    # Stop criteria thresholds
    stop_unexpected_error_rate: float = 0.10  # 10% unexpected 5xx/network errors
    stop_cpu_pct: float = 95.0
    stop_ram_pct: float = 92.0
    stop_p95_ms: float = 5000.0

    # Soak-specific EMERGENCY circuit-breaker thresholds (intra-window / window-boundary abort -> exit_code=2).
    # Fine-grained degradation & leak detection is enforced post-run by analyze_soak_report + evaluate_suite_report (exit_code=1).
    soak_stop_unexpected_error_rate: float = 0.01  # 1.0% unexpected errors in soak
    soak_stop_http_5xx_per_window: int = 5
    soak_stop_p95_degradation_ratio: float = 2.5  # vs baseline window (when p95 > floor)
    soak_stop_p95_degradation_floor_ms: float = 250.0
    soak_stop_p99_ms: float = 5000.0
    soak_stop_p99_degradation_ratio: float = 3.0  # vs baseline window (when p99 > floor)
    soak_stop_p99_degradation_floor_ms: float = 600.0
    soak_stop_rss_growth_per_window_mb: float = 50.0
    soak_stop_rss_total_growth_mb: float = 250.0
    soak_stop_rss_peak_mb: float = 1024.0
    soak_stop_db_pool_utilization_pct: float = 95.0
    soak_stop_db_idle_in_tx: int = 3
    soak_stop_db_waiting_lock: int = 5
    soak_stop_db_max_active_query_ms: float = 10000.0
    soak_stop_event_loop_lag_p95_ms: float = 250.0
    soak_stop_backend_ping_p95_ms: float = 500.0
    soak_stop_max_request_ms: float = 10000.0
    soak_stop_hung_requests: int = 3
    soak_watch_max_request_ms: float = 1500.0
    soak_stop_close_wait_conns: int = 50
    soak_stop_disk_used_pct: float = 92.0
    soak_stop_disk_free_gb: float = 2.0
    soak_stop_log_growth_per_window_mb: float = 200.0
    soak_stop_log_growth_total_mb: float = 500.0
    soak_stop_host_cpu_avg_pct: float = 88.0

    # Approval targets (Section 12)
    target_api_p95_ms: float = 500.0
    target_api_p99_ms: float = 1000.0
    target_unexpected_error_rate: float = 0.001  # < 0.1%
    target_cpu_pct: float = 80.0
    target_ram_pct: float = 80.0


LOAD_STAGES_DEFAULT = [
    {"name": "baseline", "vus": 1, "duration_s": 15},
    {"name": "aquecimento", "vus": 5, "duration_s": 20},
    {"name": "carga_inicial", "vus": 10, "duration_s": 25},
    {"name": "carga_moderada", "vus": 20, "duration_s": 30},
]

STRESS_STAGES_DEFAULT = [
    {"name": "stress_10", "vus": 10, "duration_s": 20},
    {"name": "stress_15", "vus": 15, "duration_s": 20},
    {"name": "stress_20", "vus": 20, "duration_s": 20},
]
