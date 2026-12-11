"""Metrics aggregation, percentile calculation, and threshold evaluation."""
from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Any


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
