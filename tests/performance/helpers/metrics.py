"""Metrics aggregation, percentile calculation, and threshold evaluation."""
from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

EXIT_PASSED = 0
EXIT_THRESHOLD_FAILED = 1
EXIT_ABORTED = 2
EXIT_SAFETY_BLOCKED = 3
EXIT_INTERRUPTED = 130


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(sorted_vals[int(k)], 2)
    return round(sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f), 2)


@dataclass
class EndpointStats:
    latencies_ms: list[float] = field(default_factory=list)
    statuses: Counter[int] = field(default_factory=Counter)
    errors: Counter[str] = field(default_factory=Counter)
    timeouts: int = 0
    expected_business_statuses: set[int] = field(default_factory=lambda: {200, 201, 204, 409, 422, 429})

    def record(
        self,
        latency_ms: float,
        status: int | None = None,
        error: str | None = None,
        is_timeout: bool = False,
    ) -> None:
        self.latencies_ms.append(latency_ms)
        if status is not None:
            self.statuses[status] += 1
        if error is not None:
            self.errors[error] += 1
        if is_timeout:
            self.timeouts += 1

    def summary(self, duration_s: float) -> dict[str, Any]:
        s = sorted(self.latencies_ms)
        total = len(s)
        ok_2xx = sum(cnt for st, cnt in self.statuses.items() if 200 <= st < 300)
        http_429 = self.statuses.get(429, 0)
        http_409 = self.statuses.get(409, 0)
        http_5xx = sum(cnt for st, cnt in self.statuses.items() if st >= 500)
        net_errs = sum(self.errors.values())
        unexpected = http_5xx + net_errs + sum(
            cnt for st, cnt in self.statuses.items() if st >= 400 and st not in (401, 403, 404, 409, 422, 429)
        )
        return {
            "total_requests": total,
            "rps": round(total / max(duration_s, 0.001), 2),
            "success_2xx": ok_2xx,
            "success_rate_pct": round((ok_2xx / total * 100.0) if total else 0.0, 2),
            "unexpected_errors": unexpected,
            "unexpected_error_rate_pct": round((unexpected / total * 100.0) if total else 0.0, 3),
            "http_409": http_409,
            "http_429": http_429,
            "http_500": self.statuses.get(500, 0),
            "http_502": self.statuses.get(502, 0),
            "http_503": self.statuses.get(503, 0),
            "http_504": self.statuses.get(504, 0),
            "http_5xx_total": http_5xx,
            "timeouts": self.timeouts,
            "network_errors": dict(self.errors),
            "statuses": dict(self.statuses),
            "min_ms": round(s[0], 2) if s else 0.0,
            "avg_ms": round(statistics.mean(s), 2) if s else 0.0,
            "p50_ms": percentile(s, 50),
            "p90_ms": percentile(s, 90),
            "p95_ms": percentile(s, 95),
            "p99_ms": percentile(s, 99),
            "max_ms": round(s[-1], 2) if s else 0.0,
        }


def aggregate_stage(stats_by_endpoint: dict[str, EndpointStats], duration_s: float) -> dict[str, Any]:
    combined = EndpointStats()
    per_endpoint: dict[str, Any] = {}
    for ep, st in sorted(stats_by_endpoint.items()):
        per_endpoint[ep] = st.summary(duration_s)
        combined.latencies_ms.extend(st.latencies_ms)
        combined.statuses.update(st.statuses)
        combined.errors.update(st.errors)
        combined.timeouts += st.timeouts
    return {
        "duration_s": round(duration_s, 2),
        "overall": combined.summary(duration_s),
        "endpoints": per_endpoint,
    }


def _finite_number(
    val: Any,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    if not math.isfinite(fval):
        return None
    if min_val is not None and fval < min_val:
        return None
    if max_val is not None and fval > max_val:
        return None
    return fval


def _stage_role(suite_name: str, stage_dict: dict[str, Any]) -> str:
    explicit = stage_dict.get("role")
    if explicit in ("nominal", "intentional_stress", "recovery"):
        return str(explicit)
    name = str(stage_dict.get("stage") or "").strip().lower()
    if suite_name == "load":
        return "nominal"
    if suite_name == "soak":
        if name.startswith("recovery"):
            return "recovery"
        return "nominal"
    if suite_name == "stress":
        if name.startswith("recovery"):
            return "recovery"
        if name.startswith("stress"):
            return "intentional_stress"
        return "nominal"
    if suite_name == "spike":
        if name.startswith("pre_spike"):
            return "nominal"
        if name.startswith("recovery"):
            return "recovery"
        if name.startswith("spike"):
            return "intentional_stress"
        return "nominal"
    return "nominal"


def _evaluate_stage(suite_name: str, st: Any, cfg: Any) -> dict[str, Any]:
    if not isinstance(st, dict):
        return {
            "stage": "<invalid>",
            "role": "nominal",
            "status": "invalid_metrics",
            "passed": False,
            "interrupted": False,
            "reasons": ["Estágio malformado (esperado objeto JSON)."],
            "metrics": {},
        }

    raw_name = st.get("stage")
    stage_name = raw_name.strip() if isinstance(raw_name, str) else ""
    role = _stage_role(suite_name, st)
    interrupted = st.get("interrupted") is True

    reasons: list[str] = []
    if not stage_name:
        reasons.append("Nome do estágio ausente ou inválido.")

    ov = st.get("overall")
    if not isinstance(ov, dict):
        reasons.append("Bloco 'overall' ausente ou inválido.")
        return {
            "stage": stage_name or "<missing>",
            "role": role,
            "status": "aborted" if interrupted else "invalid_metrics",
            "passed": False,
            "interrupted": interrupted,
            "reasons": reasons,
            "metrics": {},
        }

    total_reqs = _finite_number(ov.get("total_requests"), min_val=1.0)
    p95_ms = _finite_number(ov.get("p95_ms"), min_val=0.0)
    p99_ms = _finite_number(ov.get("p99_ms"), min_val=0.0)
    err_pct = _finite_number(ov.get("unexpected_error_rate_pct"), min_val=0.0, max_val=100.0)

    missing_or_invalid: list[str] = []
    if total_reqs is None:
        missing_or_invalid.append("overall.total_requests (>= 1)")
    if p95_ms is None:
        missing_or_invalid.append("overall.p95_ms")
    if p99_ms is None:
        missing_or_invalid.append("overall.p99_ms")
    if err_pct is None:
        missing_or_invalid.append("overall.unexpected_error_rate_pct")

    for opt_key in ("p50_ms", "http_500", "rps"):
        if opt_key in ov and _finite_number(ov.get(opt_key), min_val=0.0) is None:
            missing_or_invalid.append(f"overall.{opt_key}")

    http_500 = _finite_number(ov.get("http_500"), min_val=0.0) if "http_500" in ov else 0.0

    sys_m = st.get("sys_metrics")
    cpu_peak: float | None = None
    ram_peak: float | None = None
    if sys_m is not None:
        if not isinstance(sys_m, dict):
            missing_or_invalid.append("sys_metrics")
        else:
            if "cpu_peak_pct" in sys_m:
                cpu_peak = _finite_number(sys_m.get("cpu_peak_pct"), min_val=0.0)
                if cpu_peak is None:
                    missing_or_invalid.append("sys_metrics.cpu_peak_pct")
            if "ram_peak_pct" in sys_m:
                ram_peak = _finite_number(sys_m.get("ram_peak_pct"), min_val=0.0, max_val=100.0)
                if ram_peak is None:
                    missing_or_invalid.append("sys_metrics.ram_peak_pct")

    db_m = st.get("db_metrics")
    deadlocks: float | None = None
    if db_m is not None:
        if not isinstance(db_m, dict):
            missing_or_invalid.append("db_metrics")
        elif "delta_deadlocks" in db_m:
            deadlocks = _finite_number(db_m.get("delta_deadlocks"), min_val=0.0)
            if deadlocks is None:
                missing_or_invalid.append("db_metrics.delta_deadlocks")

    metrics_snapshot = {
        "total_requests": int(total_reqs) if total_reqs is not None else None,
        "p95_ms": p95_ms,
        "p99_ms": p99_ms,
        "unexpected_error_rate_pct": err_pct,
        "http_500": int(http_500) if http_500 is not None else None,
    }

    if reasons or missing_or_invalid:
        if missing_or_invalid:
            reasons.append(f"Métricas ausentes/inválidas: {', '.join(missing_or_invalid)}.")
        return {
            "stage": stage_name or "<missing>",
            "role": role,
            "status": "aborted" if interrupted else "invalid_metrics",
            "passed": False,
            "interrupted": interrupted,
            "reasons": reasons,
            "metrics": metrics_snapshot,
        }

    assert p95_ms is not None and p99_ms is not None and err_pct is not None and http_500 is not None

    stop_err_pct = float(cfg.stop_unexpected_error_rate) * 100.0
    stop_reasons: list[str] = []
    if err_pct > stop_err_pct:
        stop_reasons.append(f"erro inesperado {err_pct}% > limite parada {stop_err_pct}%")
    if p95_ms > float(cfg.stop_p95_ms):
        stop_reasons.append(f"P95 {p95_ms}ms > limite parada {cfg.stop_p95_ms}ms")
    if cpu_peak is not None and cpu_peak > float(cfg.stop_cpu_pct):
        stop_reasons.append(f"CPU pico {cpu_peak}% > limite parada {cfg.stop_cpu_pct}%")
    if ram_peak is not None and ram_peak > float(cfg.stop_ram_pct):
        stop_reasons.append(f"RAM pico {ram_peak}% > limite parada {cfg.stop_ram_pct}%")

    target_err_pct = float(cfg.target_unexpected_error_rate) * 100.0
    nominal_reasons: list[str] = []
    if p95_ms > float(cfg.target_api_p95_ms):
        nominal_reasons.append(f"P95 {p95_ms}ms > meta {cfg.target_api_p95_ms}ms")
    if p99_ms > float(cfg.target_api_p99_ms):
        nominal_reasons.append(f"P99 {p99_ms}ms > meta {cfg.target_api_p99_ms}ms")
    if err_pct > target_err_pct:
        nominal_reasons.append(f"erro inesperado {err_pct}% > meta {target_err_pct}%")
    if http_500 > 0:
        nominal_reasons.append(f"http_500={int(http_500)} > 0")
    if deadlocks is not None and deadlocks > 0:
        nominal_reasons.append(f"delta_deadlocks={int(deadlocks)} > 0")

    if interrupted:
        return {
            "stage": stage_name,
            "role": role,
            "status": "aborted",
            "passed": False,
            "interrupted": True,
            "reasons": ["Estágio interrompido antes da conclusão."],
            "metrics": metrics_snapshot,
        }

    if role == "intentional_stress":
        if stop_reasons:
            return {
                "stage": stage_name,
                "role": role,
                "status": "stop_limit_exceeded",
                "passed": False,
                "interrupted": False,
                "reasons": stop_reasons,
                "metrics": metrics_snapshot,
            }
        if nominal_reasons:
            return {
                "stage": stage_name,
                "role": role,
                "status": "intentional_stress",
                "passed": True,
                "interrupted": False,
                "reasons": [f"Estresse intencional dentro dos limites de parada ({'; '.join(nominal_reasons)})."],
                "metrics": metrics_snapshot,
            }
        return {
            "stage": stage_name,
            "role": role,
            "status": "passed",
            "passed": True,
            "interrupted": False,
            "reasons": [],
            "metrics": metrics_snapshot,
        }

    # Nominal and recovery stages must meet nominal targets (and stop limits).
    combined_reasons = stop_reasons + [r for r in nominal_reasons if r not in stop_reasons]
    if combined_reasons:
        return {
            "stage": stage_name,
            "role": role,
            "status": "failed",
            "passed": False,
            "interrupted": False,
            "reasons": combined_reasons,
            "metrics": metrics_snapshot,
        }

    return {
        "stage": stage_name,
        "role": role,
        "status": "passed",
        "passed": True,
        "interrupted": False,
        "reasons": [],
        "metrics": metrics_snapshot,
    }


def evaluate_suite_report(suite_name: str, report: Any, cfg: Any) -> dict[str, Any]:
    """Evaluate per-stage and global status for load, stress, spike, and soak reports."""
    nominal_thresholds = {
        "p95_ms": float(cfg.target_api_p95_ms),
        "p99_ms": float(cfg.target_api_p99_ms),
        "unexpected_error_rate_pct": round(float(cfg.target_unexpected_error_rate) * 100.0, 4),
        "http_500_max": 0,
    }
    stop_thresholds = {
        "p95_ms": float(cfg.stop_p95_ms),
        "unexpected_error_rate_pct": round(float(cfg.stop_unexpected_error_rate) * 100.0, 4),
        "cpu_peak_pct": float(cfg.stop_cpu_pct),
        "ram_peak_pct": float(cfg.stop_ram_pct),
    }

    def _result(
        status: str,
        exit_code: int,
        reasons: list[str],
        aborted_reasons: list[str],
        stage_evals: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "suite": suite_name,
            "status": status,
            "passed": exit_code == EXIT_PASSED,
            "exit_code": exit_code,
            "aborted": exit_code == EXIT_ABORTED,
            "aborted_reasons": aborted_reasons,
            "reasons": reasons,
            "thresholds": {"nominal": nominal_thresholds, "stop": stop_thresholds},
            "stages": stage_evals,
            "summary": {
                "total_stages": len(stage_evals),
                "passed_stages": sum(1 for s in stage_evals if s["status"] == "passed"),
                "intentional_stress_stages": sum(1 for s in stage_evals if s["status"] == "intentional_stress"),
                "failed_stages": sum(
                    1 for s in stage_evals if s["status"] in ("failed", "stop_limit_exceeded")
                ),
                "invalid_stages": sum(1 for s in stage_evals if s["status"] == "invalid_metrics"),
                "aborted_stages": sum(1 for s in stage_evals if s["status"] == "aborted"),
            },
        }
        if extra:
            payload.update(extra)
        return payload

    if not isinstance(report, dict):
        return _result("invalid_metrics", EXIT_THRESHOLD_FAILED, ["Relatório ausente ou inválido."], [], [])

    raw_aborted = report.get("aborted_reasons")
    malformed_aborted = not isinstance(raw_aborted, list)
    aborted_reasons = [str(r) for r in raw_aborted] if isinstance(raw_aborted, list) else []

    raw_stages = report.get("stages")
    stage_evals: list[dict[str, Any]] = []
    if isinstance(raw_stages, list):
        stage_evals = [_evaluate_stage(suite_name, st, cfg) for st in raw_stages]

    any_interrupted = any(s.get("interrupted") for s in stage_evals)
    soak_extra: dict[str, Any] = {}
    if suite_name == "soak" and isinstance(raw_stages, list) and raw_stages:
        from helpers.soak_analysis import analyze_soak_report

        raw_profile = report.get("profile")
        if not isinstance(raw_profile, str) or not raw_profile.strip():
            budget = report.get("soak_budget")
            if isinstance(budget, dict) and isinstance(budget.get("profile"), str):
                raw_profile = budget.get("profile")
        soak_profile = raw_profile.strip() if isinstance(raw_profile, str) and raw_profile.strip() else None

        soak_extra["soak_analysis"] = analyze_soak_report(
            raw_stages,
            cfg,
            aborted_reasons=aborted_reasons,
            integrity=report.get("integrity") if isinstance(report.get("integrity"), dict) else None,
            profile=soak_profile,
        )

    if aborted_reasons or any_interrupted:
        reasons = list(aborted_reasons)
        if any_interrupted and not reasons:
            reasons.append("Execução interrompida antes da conclusão de todos os estágios.")
        return _result("aborted", EXIT_ABORTED, reasons, aborted_reasons, stage_evals, extra=soak_extra or None)

    if malformed_aborted:
        return _result(
            "invalid_metrics",
            EXIT_THRESHOLD_FAILED,
            ["Campo 'aborted_reasons' ausente ou inválido no relatório."],
            [],
            stage_evals,
        )

    if not isinstance(raw_stages, list) or not stage_evals:
        return _result(
            "invalid_metrics",
            EXIT_THRESHOLD_FAILED,
            ["Nenhum estágio executado ou campo 'stages' ausente/inválido."],
            aborted_reasons,
            stage_evals,
        )

    structural_missing: list[str] = []
    roles_present = {s["role"] for s in stage_evals}
    if suite_name == "stress" and "recovery" not in roles_present:
        structural_missing.append("Estágio obrigatório de recuperação ('recovery_post_stress') ausente.")
    elif suite_name == "spike":
        if "nominal" not in roles_present:
            structural_missing.append("Estágio obrigatório 'pre_spike' ausente.")
        if "intentional_stress" not in roles_present:
            structural_missing.append("Estágio obrigatório 'spike_peak' ausente.")
        if "recovery" not in roles_present:
            structural_missing.append("Estágio obrigatório 'recovery' ausente.")

    invalid_reasons = [
        f"{s['stage']}: {'; '.join(s['reasons'])}"
        for s in stage_evals
        if s["status"] == "invalid_metrics"
    ] + structural_missing

    if invalid_reasons:
        return _result("invalid_metrics", EXIT_THRESHOLD_FAILED, invalid_reasons, aborted_reasons, stage_evals)

    failed_reasons = [
        f"{s['stage']} ({s['role']}): {'; '.join(s['reasons'])}"
        for s in stage_evals
        if not s["passed"]
    ]

    extra: dict[str, Any] = dict(soak_extra)
    if suite_name == "soak" and len(stage_evals) >= 2:
        p95s = [s["metrics"]["p95_ms"] for s in stage_evals if s["metrics"].get("p95_ms") is not None]
        p99s = [s["metrics"]["p99_ms"] for s in stage_evals if s["metrics"].get("p99_ms") is not None]
        if len(p95s) >= 2 and len(p99s) >= 2:
            extra["drift"] = {
                "p95_delta_ms": round(p95s[-1] - p95s[0], 2),
                "p99_delta_ms": round(p99s[-1] - p99s[0], 2),
            }

    inconclusive_reasons: list[str] = []
    if suite_name == "soak" and "soak_analysis" in extra:
        sa = extra["soak_analysis"]
        overall_cls = sa.get("overall_classification")
        cls_map = sa.get("classifications") or {}
        if overall_cls == "VAZAMENTO_CONFIRMADO":
            leaks = [
                f"{k}: {v.get('reason')}"
                for k, v in cls_map.items()
                if isinstance(v, dict) and v.get("status") == "CONFIRMED_LEAK"
            ]
            failed_reasons.append(f"Vazamento confirmado no soak ({'; '.join(leaks)})")
        elif overall_cls == "DEGRADACAO_DETECTADA":
            deg_items: list[str] = []
            for k, v in cls_map.items():
                if not isinstance(v, dict):
                    continue
                st_val = v.get("status")
                if st_val in ("SUSPECTED_LEAK", "DEGRADED", "EXCESSIVE_GROWTH", "FAILED"):
                    detail = v.get("reason") or (
                        "; ".join(str(x) for x in v.get("issues", []))
                        if v.get("issues")
                        else st_val
                    )
                    deg_items.append(f"{k}={st_val} ({detail})")
            failed_reasons.append(
                f"Degradação/suspeita detectada no soak ({'; '.join(deg_items) or overall_cls})"
            )
        elif overall_cls == "INCONCLUSIVO":
            missing = sa.get("missing_telemetry") or []
            inconclusive_reasons.append(
                "Resultado inconclusivo no soak por telemetria/verificações ausentes "
                f"({', '.join(str(m) for m in missing) or 'incompleto'})"
            )

        integrity = report.get("integrity")
        if isinstance(integrity, dict) and integrity.get("passed") is False:
            anomalies = integrity.get("anomalies") or ["falha de integridade"]
            failed_reasons.append(f"Integridade de dados falhou ({'; '.join(str(a) for a in anomalies)})")

    if failed_reasons:
        return _result(
            "failed",
            EXIT_THRESHOLD_FAILED,
            failed_reasons + inconclusive_reasons,
            aborted_reasons,
            stage_evals,
            extra=extra,
        )

    if inconclusive_reasons:
        return _result(
            "inconclusive",
            EXIT_THRESHOLD_FAILED,
            inconclusive_reasons,
            aborted_reasons,
            stage_evals,
            extra=extra,
        )

    return _result("passed", EXIT_PASSED, [], aborted_reasons, stage_evals, extra=extra)


def format_evaluation_summary(evaluation: dict[str, Any]) -> str:
    """Render a concise stage-by-stage and global evaluation summary line block."""
    lines = [
        f"[{evaluation['suite']}] resultado_global={evaluation['status']} "
        f"exit_code={evaluation['exit_code']} estagios={evaluation['summary']['total_stages']}"
    ]
    for st in evaluation.get("stages", []):
        m = st.get("metrics", {})
        detail = f" ({'; '.join(st['reasons'])})" if st.get("reasons") else ""
        lines.append(
            f"  - {st['stage']} [{st['role']}] -> {st['status']} "
            f"(p95={m.get('p95_ms')}ms p99={m.get('p99_ms')}ms "
            f"err={m.get('unexpected_error_rate_pct')}% reqs={m.get('total_requests')}){detail}"
        )
    if evaluation.get("reasons"):
        lines.append(f"  motivos: {' | '.join(evaluation['reasons'])}")
    return "\n".join(lines)
