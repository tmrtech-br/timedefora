"""Async HTTP load, stress, spike, and soak engine for isolated QA environments."""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import signal
import statistics
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import httpx

from config.settings import PerfConfig
from helpers.charts import write_bar_line_svg
from helpers.db_monitor import DbMonitor
from helpers.metrics import (
    EXIT_INTERRUPTED,
    EXIT_SAFETY_BLOCKED,
    EndpointStats,
    aggregate_stage,
    evaluate_suite_report,
    format_evaluation_summary,
    percentile,
)
from helpers.safety import (
    SafetyError,
    assert_full_qa_safety,
    assert_safe_load_limits,
    create_safe_async_client,
    redact_url_secrets,
    sanitize_message,
)
from helpers.sys_monitor import SysMonitor


CSRF_COOKIE_NAME = "lp_csrf"


class _AsyncRpsLimiter:
    """Thread/task-safe token pacing enforcing the configured max RPS ceiling."""

    def __init__(self, max_rps: float) -> None:
        self._min_interval = 1.0 / max(float(max_rps), 0.001)
        self._lock = asyncio.Lock()
        self._next_slot = 0.0

    async def acquire(self, stop_event: asyncio.Event) -> bool:
        while not stop_event.is_set():
            wait_s = 0.0
            async with self._lock:
                if stop_event.is_set():
                    return False
                now = time.perf_counter()
                if now >= self._next_slot:
                    self._next_slot = now + self._min_interval
                    return True
                wait_s = self._next_slot - now
            if await _sleep_or_stop(stop_event, wait_s):
                return False
        return False


async def _sleep_or_stop(stop_event: asyncio.Event, delay_s: float) -> bool:
    """Sleep up to delay_s, waking immediately if stop_event is set. Returns True if stopped."""
    if stop_event.is_set():
        return True
    if delay_s <= 0:
        return stop_event.is_set()
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay_s)
        return True
    except asyncio.TimeoutError:
        return stop_event.is_set()


@contextmanager
def _install_stop_signals(loop: asyncio.AbstractEventLoop, stop_event: asyncio.Event) -> Iterator[None]:
    """Install SIGINT/SIGTERM handlers that set stop_event cleanly and restore previous handlers."""
    prev_handlers: dict[int, Any] = {}

    def _on_signal(_signum: int, _frame: Any) -> None:
        loop.call_soon_threadsafe(stop_event.set)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass
    try:
        yield
    finally:
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError):
                pass


class _InFlightTracker:
    """Track active in-flight HTTP requests and maximum observed request age (hung-request detection)."""

    def __init__(self) -> None:
        self.current: int = 0
        self.peak: int = 0
        self.max_age_ms: float = 0.0
        self._seq: int = 0
        self._active: dict[int, float] = {}

    def enter(self) -> int:
        self._seq += 1
        tok = self._seq
        self._active[tok] = time.perf_counter()
        self.current = len(self._active)
        if self.current > self.peak:
            self.peak = self.current
        return tok

    def exit(self, tok: int) -> None:
        t0 = self._active.pop(tok, None)
        if t0 is not None:
            age_ms = (time.perf_counter() - t0) * 1000.0
            if age_ms > self.max_age_ms:
                self.max_age_ms = age_ms
        self.current = len(self._active)

    def current_max_age_ms(self) -> float:
        if not self._active:
            return 0.0
        oldest = min(self._active.values())
        age_ms = max(0.0, (time.perf_counter() - oldest) * 1000.0)
        if age_ms > self.max_age_ms:
            self.max_age_ms = age_ms
        return round(age_ms, 2)


async def _timed_req(
    client: httpx.AsyncClient,
    stats: dict[str, EndpointStats],
    label: str,
    method: str,
    path: str,
    stop_event: asyncio.Event,
    in_flight_state: list[int] | None = None,
    in_flight_tracker: _InFlightTracker | None = None,
    **kwargs: Any,
) -> httpx.Response | None:
    if stop_event.is_set():
        return None
    if in_flight_state is not None:
        in_flight_state[0] += 1
        if in_flight_state[0] > in_flight_state[1]:
            in_flight_state[1] = in_flight_state[0]
    tok = in_flight_tracker.enter() if in_flight_tracker is not None else None
    t0 = time.perf_counter()
    try:
        resp = await client.request(method, path, **kwargs)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        stats[label].record(dt_ms, status=resp.status_code)
        return resp
    except SafetyError:
        stop_event.set()
        raise
    except (httpx.ReadTimeout, httpx.PoolTimeout, httpx.ConnectTimeout, httpx.WriteTimeout) as exc:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        stats[label].record(dt_ms, error=type(exc).__name__, is_timeout=True)
        return None
    except Exception as exc:  # noqa: BLE001
        dt_ms = (time.perf_counter() - t0) * 1000.0
        stats[label].record(dt_ms, error=type(exc).__name__)
        return None
    finally:
        if tok is not None and in_flight_tracker is not None:
            in_flight_tracker.exit(tok)
        if in_flight_state is not None:
            in_flight_state[0] = max(0, in_flight_state[0] - 1)


async def _login_pool(
    base_url: str,
    manifest: dict[str, Any],
    max_sessions: int = 20,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Pre-authenticate a pool of test players using redirect-free local HTTP client."""
    sessions: list[dict[str, Any]] = []
    users = manifest.get("users", [])[:max_sessions]
    pw = manifest.get("password", "")
    if not users or not pw:
        return sessions
    async with create_safe_async_client(base_url, timeout=15.0, transport=transport) as client:
        for u in users:
            r = await client.post("/auth/login", json={"email": u["email"], "password": pw})
            if r.status_code == 200:
                cookies = dict(r.cookies)
                csrf = cookies.get(CSRF_COOKIE_NAME, "")
                sessions.append({"email": u["email"], "cookies": cookies, "csrf": csrf})
                client.cookies.clear()
    return sessions


async def _vu_loop(
    vu_id: int,
    stop_at: float,
    ramp_delay_s: float,
    base_url: str,
    manifest: dict[str, Any],
    auth_sessions: list[dict[str, Any]],
    stats: dict[str, EndpointStats],
    think_ms: int,
    req_counter: list[int],
    max_requests: int,
    stop_event: asyncio.Event,
    rps_limiter: _AsyncRpsLimiter,
    transport: httpx.AsyncBaseTransport | None = None,
    in_flight_state: list[int] | None = None,
    in_flight_tracker: _InFlightTracker | None = None,
) -> None:
    if await _sleep_or_stop(stop_event, ramp_delay_s):
        return
    games = manifest.get("games", [])
    slugs = [g["slug"] for g in games]
    game_ids = [g["id"] for g in games]
    auth = auth_sessions[vu_id % len(auth_sessions)] if auth_sessions else None
    cookies = auth["cookies"] if auth else {}
    csrf = auth["csrf"] if auth else ""

    limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)
    async with create_safe_async_client(
        base_url, cookies=cookies, timeout=15.0, limits=limits, transport=transport
    ) as client:
        while not stop_event.is_set() and time.perf_counter() < stop_at:
            if not await rps_limiter.acquire(stop_event):
                break
            if stop_event.is_set() or time.perf_counter() >= stop_at:
                break
            if req_counter[0] >= max_requests:
                stop_event.set()
                break
            req_counter[0] += 1

            roll = random.random()
            if roll < 0.25:
                await _timed_req(client, stats, "GET /catalog/home", "GET", "/catalog/home", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.45:
                await _timed_req(client, stats, "GET /catalog/games", "GET", "/catalog/games", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.60 and slugs:
                slug = random.choice(slugs)
                await _timed_req(
                    client, stats, "GET /catalog/games/{slug}", "GET", f"/catalog/games/{slug}", stop_event, in_flight_state, in_flight_tracker
                )
            elif roll < 0.68:
                await _timed_req(client, stats, "GET /catalog/filters", "GET", "/catalog/filters", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.74:
                await _timed_req(client, stats, "GET /net/ping", "GET", "/net/ping", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.80 and auth:
                await _timed_req(client, stats, "GET /me/reservations", "GET", "/me/reservations", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.86 and auth:
                await _timed_req(client, stats, "GET /me/queues", "GET", "/me/queues", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.91 and auth:
                await _timed_req(client, stats, "GET /me", "GET", "/me", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.95 and auth:
                await _timed_req(client, stats, "GET /ai/status", "GET", "/ai/status", stop_event, in_flight_state, in_flight_tracker)
            elif roll < 0.98 and slugs:
                slug = random.choice(slugs)
                await _timed_req(
                    client,
                    stats,
                    "GET /catalog/games/{slug}/quote",
                    "GET",
                    f"/catalog/games/{slug}/quote?minutes=30",
                    stop_event,
                    in_flight_state,
                    in_flight_tracker,
                )
            elif auth and game_ids and csrf:
                gid = random.choice(game_ids)
                await _timed_req(
                    client,
                    stats,
                    "PUT /me/favorites/{id}",
                    "PUT",
                    f"/me/favorites/{gid}",
                    stop_event,
                    in_flight_state,
                    in_flight_tracker,
                    headers={"X-CSRF-Token": csrf},
                )
            else:
                await _timed_req(client, stats, "GET /features", "GET", "/features", stop_event, in_flight_state, in_flight_tracker)

            if think_ms > 0:
                delay = random.uniform(0.5, 1.5) * (think_ms / 1000.0)
                if await _sleep_or_stop(stop_event, delay):
                    break


async def _heartbeat_loop(
    stop_at: float,
    base_url: str,
    agent_token: str,
    stats: dict[str, EndpointStats],
    req_counter: list[int],
    max_requests: int,
    stop_event: asyncio.Event,
    rps_limiter: _AsyncRpsLimiter,
    transport: httpx.AsyncBaseTransport | None = None,
    in_flight_state: list[int] | None = None,
    in_flight_tracker: _InFlightTracker | None = None,
) -> None:
    if not agent_token:
        return
    headers = {"Authorization": f"Bearer {agent_token}"}
    payload = {"agent_version": "perf-sim-1.0", "consoles": []}
    async with create_safe_async_client(base_url, timeout=10.0, transport=transport) as client:
        while not stop_event.is_set() and time.perf_counter() < stop_at:
            if not await rps_limiter.acquire(stop_event):
                break
            if req_counter[0] >= max_requests:
                stop_event.set()
                break
            req_counter[0] += 1
            await _timed_req(
                client,
                stats,
                "POST /agents/heartbeat",
                "POST",
                "/agents/heartbeat",
                stop_event,
                in_flight_state,
                in_flight_tracker,
                json=payload,
                headers=headers,
            )
            if await _sleep_or_stop(stop_event, 2.0):
                break


async def _event_loop_lag_loop(
    stop_at: float,
    stop_event: asyncio.Event,
    lag_samples_ms: list[float],
    in_flight_state: list[int],
    in_flight_samples: list[int],
    tick_s: float = 0.1,
    in_flight_tracker: _InFlightTracker | None = None,
) -> None:
    """Measure asyncio event loop scheduling lag and in-flight request queue depth."""
    while not stop_event.is_set() and time.perf_counter() < stop_at:
        t0 = time.perf_counter()
        if await _sleep_or_stop(stop_event, tick_s):
            break
        lag_ms = max(0.0, (time.perf_counter() - t0 - tick_s) * 1000.0)
        lag_samples_ms.append(round(lag_ms, 2))
        in_flight_samples.append(in_flight_state[0])
        if in_flight_tracker is not None:
            in_flight_tracker.current_max_age_ms()


def _live_request_stats(stats: dict[str, EndpointStats]) -> tuple[int, int, int, int, float]:
    """Compute (total_requests, unexpected_errors, http_5xx, timeouts, max_request_ms) across live EndpointStats."""
    total = 0
    unexpected = 0
    http_5xx = 0
    timeouts = 0
    max_req_ms = 0.0
    for st in stats.values():
        total += len(st.latencies_ms)
        if st.latencies_ms:
            ep_max = max(st.latencies_ms)
            if ep_max > max_req_ms:
                max_req_ms = ep_max
        timeouts += st.timeouts
        st_5xx = sum(cnt for code, cnt in st.statuses.items() if code >= 500)
        http_5xx += st_5xx
        net_errs = sum(st.errors.values())
        other_4xx = sum(
            cnt for code, cnt in st.statuses.items() if code >= 400 and code not in (401, 403, 404, 409, 422, 429)
        )
        unexpected += st_5xx + net_errs + other_4xx
    return total, unexpected, http_5xx, timeouts, round(max_req_ms, 2)


def _live_error_counts(stats: dict[str, EndpointStats]) -> tuple[int, int, int]:
    """Compute (total_requests, unexpected_errors, http_5xx) across live EndpointStats."""
    total, unexpected, http_5xx, _timeouts, _max_ms = _live_request_stats(stats)
    return total, unexpected, http_5xx


async def _monitor_loop(
    stop_at: float,
    db_mon: DbMonitor,
    sys_mon: SysMonitor,
    stop_event: asyncio.Event,
    interval_s: float = 2.0,
    *,
    stats: dict[str, EndpointStats] | None = None,
    lag_samples_ms: list[float] | None = None,
    in_flight_samples: list[int] | None = None,
    in_flight_tracker: _InFlightTracker | None = None,
    live_stop_checker: Callable[..., list[str]] | None = None,
    early_stop_reasons: list[str] | None = None,
    baseline_rss_holder: list[float | None] | None = None,
    cfg: PerfConfig | None = None,
) -> None:
    while not stop_event.is_set() and time.perf_counter() < stop_at:
        if await _sleep_or_stop(stop_event, interval_s):
            break
        try:
            await asyncio.to_thread(db_mon.sample_once)
        except SafetyError:
            stop_event.set()
            raise
        except Exception:
            pass
        if stop_event.is_set():
            break
        try:
            sample = await asyncio.to_thread(sys_mon.sample_once)
            if (
                baseline_rss_holder is not None
                and baseline_rss_holder[0] is None
                and isinstance(sample, dict)
                and sample.get("proc_rss_mb") is not None
            ):
                baseline_rss_holder[0] = float(sample["proc_rss_mb"])
        except Exception:
            pass
        if (
            live_stop_checker is not None
            and early_stop_reasons is not None
            and cfg is not None
            and stats is not None
        ):
            total_reqs, unexp_errs, http_5xx, timeouts, max_req_ms = _live_request_stats(stats)
            live_reasons = live_stop_checker(
                sys_samples=sys_mon.samples,
                db_samples=db_mon.samples,
                total_requests=total_reqs,
                unexpected_errors=unexp_errs,
                http_5xx=http_5xx,
                loop_lag_samples_ms=lag_samples_ms or [],
                cfg=cfg,
                baseline_rss_mb=baseline_rss_holder[0] if baseline_rss_holder is not None else None,
                in_flight_samples=in_flight_samples or [],
                max_in_flight_age_ms=in_flight_tracker.current_max_age_ms() if in_flight_tracker is not None else 0.0,
                max_request_ms=max_req_ms,
                timeouts=timeouts,
            )
            if live_reasons:
                early_stop_reasons.extend(live_reasons)
                stop_event.set()
                break


async def _cancel_tasks(tasks: list[asyncio.Task[Any]]) -> None:
    pending = [t for t in tasks if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


async def run_stage(
    cfg: PerfConfig,
    stage_name: str,
    vus: int,
    duration_s: int,
    ramp_up_s: int,
    think_ms: int,
    manifest: dict[str, Any],
    auth_sessions: list[dict[str, Any]],
    target_pid: int | None = None,
    *,
    target_rps: float | None = None,
    stop_event: asyncio.Event | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    _preflight_done: bool = False,
    watch_paths: Sequence[str | Path] | None = None,
    app_pool_size: int | None = None,
    live_stop_checker: Callable[..., list[str]] | None = None,
    baseline_rss_holder: list[float | None] | None = None,
    shared_req_counter: list[int] | None = None,
    stage_role: str | None = None,
) -> dict[str, Any]:
    stage_spec: dict[str, Any] = {"name": stage_name, "vus": vus, "duration_s": duration_s}
    if target_rps is not None:
        stage_spec["target_rps"] = target_rps
    if not _preflight_done:
        assert_full_qa_safety(
            cfg,
            stages=[stage_spec],
            target_pid=target_pid,
            health_transport=transport,
        )

    stats: dict[str, EndpointStats] = defaultdict(EndpointStats)
    db_mon = DbMonitor(cfg.database_url, app_pool_size=app_pool_size)
    sys_mon = SysMonitor(target_pid=target_pid, watch_paths=watch_paths)
    req_counter = shared_req_counter if shared_req_counter is not None else [0]
    in_flight_state = [0, 0]  # [current, peak]
    in_flight_tracker = _InFlightTracker()
    in_flight_samples: list[int] = []
    lag_samples_ms: list[float] = []
    early_stop_reasons: list[str] = []

    stage_stop = asyncio.Event()
    signal_stop = stop_event if stop_event is not None else stage_stop
    effective_rps = (
        min(float(cfg.max_rps_limit), float(target_rps))
        if target_rps is not None
        else float(cfg.max_rps_limit)
    )
    rps_limiter = _AsyncRpsLimiter(effective_rps)

    t_start = time.perf_counter()
    stop_at = t_start + duration_s
    hard_timeout_s = float(duration_s) + 10.0

    tasks: list[asyncio.Task[Any]] = []
    for i in range(vus):
        delay = (ramp_up_s * (i / max(vus - 1, 1))) if ramp_up_s > 0 and vus > 1 else 0.0
        tasks.append(
            asyncio.create_task(
                _vu_loop(
                    i,
                    stop_at,
                    delay,
                    cfg.base_url,
                    manifest,
                    auth_sessions,
                    stats,
                    think_ms,
                    req_counter,
                    cfg.max_requests_limit,
                    stage_stop,
                    rps_limiter,
                    transport=transport,
                    in_flight_state=in_flight_state,
                    in_flight_tracker=in_flight_tracker,
                )
            )
        )
    tasks.append(
        asyncio.create_task(
            _heartbeat_loop(
                stop_at,
                cfg.base_url,
                manifest.get("agent_token", ""),
                stats,
                req_counter,
                cfg.max_requests_limit,
                stage_stop,
                rps_limiter,
                transport=transport,
                in_flight_state=in_flight_state,
                in_flight_tracker=in_flight_tracker,
            )
        )
    )
    tasks.append(
        asyncio.create_task(
            _event_loop_lag_loop(
                stop_at,
                stage_stop,
                lag_samples_ms,
                in_flight_state,
                in_flight_samples,
                in_flight_tracker=in_flight_tracker,
            )
        )
    )
    tasks.append(
        asyncio.create_task(
            _monitor_loop(
                stop_at,
                db_mon,
                sys_mon,
                stage_stop,
                stats=stats,
                lag_samples_ms=lag_samples_ms,
                in_flight_samples=in_flight_samples,
                in_flight_tracker=in_flight_tracker,
                live_stop_checker=live_stop_checker,
                early_stop_reasons=early_stop_reasons,
                baseline_rss_holder=baseline_rss_holder,
                cfg=cfg,
            )
        )
    )

    watcher_task: asyncio.Task[Any] | None = None
    if stop_event is not None:
        async def _watch_parent_stop() -> None:
            await stop_event.wait()
            stage_stop.set()

        watcher_task = asyncio.create_task(_watch_parent_stop())

    interrupted = False
    safety_exc: SafetyError | None = None
    loop = asyncio.get_running_loop()
    with _install_stop_signals(loop, signal_stop):
        try:
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=hard_timeout_s)
        except asyncio.TimeoutError:
            interrupted = True
            stage_stop.set()
            await _cancel_tasks(tasks)
        except (asyncio.CancelledError, KeyboardInterrupt):
            interrupted = True
            stage_stop.set()
            await _cancel_tasks(tasks)
        except SafetyError as exc:
            safety_exc = exc
            stage_stop.set()
            if stop_event is not None:
                stop_event.set()
            await _cancel_tasks(tasks)
        finally:
            stage_stop.set()
            await _cancel_tasks(tasks + ([watcher_task] if watcher_task is not None else []))

    if safety_exc is not None:
        raise safety_exc

    elapsed = time.perf_counter() - t_start
    agg = aggregate_stage(stats, elapsed)
    parent_stopped = stop_event.is_set() if stop_event is not None else False
    sorted_lags = sorted(lag_samples_ms)
    q_size = max(1, len(in_flight_samples) // 4) if in_flight_samples else 0
    in_flight_start_avg = round(statistics.mean(in_flight_samples[:q_size]), 2) if q_size else 0.0
    in_flight_end_avg = round(statistics.mean(in_flight_samples[-q_size:]), 2) if q_size else 0.0
    loop_metrics = {
        "samples_count": len(sorted_lags),
        "event_loop_lag_avg_ms": round(statistics.mean(sorted_lags), 2) if sorted_lags else 0.0,
        "event_loop_lag_p95_ms": percentile(sorted_lags, 95),
        "event_loop_lag_p99_ms": percentile(sorted_lags, 99),
        "event_loop_lag_max_ms": round(sorted_lags[-1], 2) if sorted_lags else 0.0,
        "in_flight_peak": in_flight_state[1],
        "in_flight_avg": round(statistics.mean(in_flight_samples), 2) if in_flight_samples else 0.0,
        "in_flight_start_avg": in_flight_start_avg,
        "in_flight_end_avg": in_flight_end_avg,
        "in_flight_end": in_flight_tracker.current,
        "in_flight_max_age_ms": round(in_flight_tracker.max_age_ms, 2),
    }
    stage_payload: dict[str, Any] = {
        "stage": stage_name,
        "vus": vus,
        "configured_duration_s": duration_s,
        "ramp_up_s": ramp_up_s,
        "think_ms": think_ms,
        "interrupted": interrupted or parent_stopped or req_counter[0] >= cfg.max_requests_limit or bool(early_stop_reasons),
        "early_stop_reasons": early_stop_reasons,
        **agg,
        "db_metrics": db_mon.summary(),
        "sys_metrics": sys_mon.summary(),
        "loop_metrics": loop_metrics,
    }
    if stage_role:
        stage_payload["role"] = stage_role
    return stage_payload


def check_stop_criteria(stage_result: dict[str, Any], cfg: PerfConfig) -> list[str]:
    reasons: list[str] = []
    ov = stage_result["overall"]
    sys_m = stage_result.get("sys_metrics", {})
    if ov["unexpected_error_rate_pct"] > cfg.stop_unexpected_error_rate * 100:
        reasons.append(f"Taxa de erros inesperados {ov['unexpected_error_rate_pct']}% > {cfg.stop_unexpected_error_rate*100}%")
    if ov["p95_ms"] > cfg.stop_p95_ms:
        reasons.append(f"P95 geral {ov['p95_ms']}ms > {cfg.stop_p95_ms}ms")
    if sys_m.get("cpu_peak_pct", 0) > cfg.stop_cpu_pct:
        reasons.append(f"CPU pico {sys_m['cpu_peak_pct']}% > {cfg.stop_cpu_pct}%")
    if sys_m.get("ram_peak_pct", 0) > cfg.stop_ram_pct:
        reasons.append(f"RAM pico {sys_m['ram_peak_pct']}% > {cfg.stop_ram_pct}%")
    return reasons


async def run_suite(
    suite_name: str,
    stages: list[dict[str, Any]],
    cfg: PerfConfig,
    manifest_path: Path,
    report_dir: Path,
    think_ms: int = 300,
    target_pid: int | None = None,
    stop_on_saturation: bool = True,
    *,
    health_transport: httpx.BaseTransport | None = None,
    load_transport: httpx.AsyncBaseTransport | None = None,
    watch_paths: Sequence[str | Path] | None = None,
    app_pool_size: int | None = None,
    live_stop_checker: Callable[..., list[str]] | None = None,
    window_stop_checker: Callable[[dict[str, Any], list[dict[str, Any]], PerfConfig], list[str]] | None = None,
    cooldown_before_recovery_s: int = 0,
    extra_report_fields: dict[str, Any] | None = None,
    pre_run_hook: Callable[[dict[str, Any]], None] | None = None,
    post_run_hook: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    safety_summary = assert_full_qa_safety(
        cfg,
        stages=stages,
        target_pid=target_pid,
        health_transport=health_transport,
    )
    if pre_run_hook is not None:
        pre_run_hook(safety_summary)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    auth_sessions = await _login_pool(
        cfg.base_url, manifest, max_sessions=25, transport=load_transport
    )

    results: list[dict[str, Any]] = []
    aborted_reason: list[str] = []
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    shared_req_counter = [0]
    baseline_rss_holder: list[float | None] = [None]

    with _install_stop_signals(loop, stop_event):
        for st in stages:
            if stop_event.is_set():
                aborted_reason.append("Interrupção solicitada (SIGINT/SIGTERM/timeout).")
                break
            if (
                cooldown_before_recovery_s > 0
                and str(st.get("name", "")).startswith("recovery")
                and results
            ):
                print(
                    f"[{suite_name}] cooldown={cooldown_before_recovery_s}s antes de {st['name']}...",
                    flush=True,
                )
                if await _sleep_or_stop(stop_event, float(cooldown_before_recovery_s)):
                    aborted_reason.append("Interrupção solicitada durante cooldown pré-recuperação.")
                    break
            try:
                res = await run_stage(
                    cfg=cfg,
                    stage_name=st["name"],
                    vus=st["vus"],
                    duration_s=st["duration_s"],
                    ramp_up_s=st.get("ramp_up_s", 0),
                    think_ms=st.get("think_ms", think_ms),
                    manifest=manifest,
                    auth_sessions=auth_sessions,
                    target_pid=target_pid,
                    target_rps=st.get("target_rps"),
                    stop_event=stop_event,
                    transport=load_transport,
                    _preflight_done=True,
                    watch_paths=watch_paths,
                    app_pool_size=app_pool_size,
                    live_stop_checker=live_stop_checker if stop_on_saturation else None,
                    baseline_rss_holder=baseline_rss_holder,
                    shared_req_counter=shared_req_counter,
                    stage_role=st.get("role"),
                )
            except SafetyError as exc:
                aborted_reason.append(sanitize_message(str(exc)))
                raise
            results.append(res)
            rss_end = res["sys_metrics"].get("proc_rss_end_mb")
            lag_p95 = res.get("loop_metrics", {}).get("event_loop_lag_p95_ms")
            print(
                f"[{suite_name}] stage={st['name']} vus={st['vus']} "
                f"reqs={res['overall']['total_requests']} rps={res['overall']['rps']} "
                f"p50={res['overall']['p50_ms']}ms p95={res['overall']['p95_ms']}ms p99={res['overall']['p99_ms']}ms "
                f"err={res['overall']['unexpected_error_rate_pct']}% "
                f"cpu_avg={res['sys_metrics'].get('cpu_avg_pct')}% rss_end={rss_end}MB "
                f"db_peak={res['db_metrics'].get('peak_total_connections')} lag_p95={lag_p95}ms",
                flush=True,
            )
            if res.get("early_stop_reasons"):
                aborted_reason.extend(res["early_stop_reasons"])
                print(f"[{suite_name}] EARLY-STOP intra-janela: {res['early_stop_reasons']}", flush=True)
                break
            if res.get("interrupted") or stop_event.is_set():
                aborted_reason.append("Execução interrompida com segurança.")
                break
            if window_stop_checker is not None:
                reasons = window_stop_checker(res, results[:-1], cfg)
            else:
                reasons = check_stop_criteria(res, cfg)
            if reasons and stop_on_saturation:
                aborted_reason = reasons
                print(f"[{suite_name}] INTERROMPIDO por critério de parada: {reasons}", flush=True)
                break

    report: dict[str, Any] = {
        "suite": suite_name,
        "base_url": redact_url_secrets(cfg.base_url),
        "frontend_url": redact_url_secrets(cfg.frontend_url),
        "qa_identity": safety_summary["qa_identity"],
        "safety_verified": True,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "aborted_reasons": aborted_reason,
        "stages": results,
    }
    if extra_report_fields:
        report.update(extra_report_fields)
    if post_run_hook is not None:
        post_run_hook(report)
    report["evaluation"] = evaluate_suite_report(suite_name, report, cfg)
    if suite_name == "soak" and "soak_analysis" in report["evaluation"]:
        report["soak_analysis"] = report["evaluation"]["soak_analysis"]

    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / f"{suite_name}_report.json"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if results:
        labels = [f"{r['stage']}({r['vus']})" for r in results]
        write_bar_line_svg(
            report_dir / f"{suite_name}_latency.svg",
            f"{suite_name.upper()} - Latência (ms)",
            labels,
            {
                "P50": [r["overall"]["p50_ms"] for r in results],
                "P95": [r["overall"]["p95_ms"] for r in results],
                "P99": [r["overall"]["p99_ms"] for r in results],
            },
            y_label="ms",
        )
        write_bar_line_svg(
            report_dir / f"{suite_name}_throughput.svg",
            f"{suite_name.upper()} - Vazão (RPS)",
            labels,
            {"RPS": [r["overall"]["rps"] for r in results]},
            y_label="req/s",
        )
        if suite_name == "soak":
            rss_vals = [r.get("sys_metrics", {}).get("proc_rss_end_mb") for r in results]
            if any(v is not None for v in rss_vals):
                mem_series: dict[str, Sequence[float]] = {
                    "RSS Fim (MB)": [float(v or 0.0) for v in rss_vals],
                    "RSS Pico (MB)": [float(r.get("sys_metrics", {}).get("proc_rss_peak_mb") or 0.0) for r in results],
                }
                priv_vals = [r.get("sys_metrics", {}).get("proc_private_end_mb") for r in results]
                if any(v is not None for v in priv_vals):
                    mem_series["Private/Heap (MB)"] = [float(v or 0.0) for v in priv_vals]
                write_bar_line_svg(
                    report_dir / "soak_memory.svg",
                    "SOAK - Memória do Processo Alvo (MB)",
                    labels,
                    mem_series,
                    y_label="MB",
                )
            write_bar_line_svg(
                report_dir / "soak_resources.svg",
                "SOAK - CPU (%), DB Conn Pico e Event Loop Lag P95 (ms)",
                labels,
                {
                    "CPU Méd (%)": [float(r.get("sys_metrics", {}).get("cpu_avg_pct") or 0.0) for r in results],
                    "DB Conn Pico": [float(r.get("db_metrics", {}).get("peak_total_connections") or 0.0) for r in results],
                    "Loop Lag P95 (ms)": [float(r.get("loop_metrics", {}).get("event_loop_lag_p95_ms") or 0.0) for r in results],
                },
                y_label="valor",
            )
    return report


def add_common_cli_args(ap: argparse.ArgumentParser, *, default_think_ms: int) -> None:
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--frontend-url", default=None)
    ap.add_argument("--db-url", default=None)
    ap.add_argument("--think-ms", type=int, default=default_think_ms)
    ap.add_argument("--max-rps", type=float, default=None)
    ap.add_argument("--target-pid", type=int, default=None)


def build_cli_config(args: argparse.Namespace) -> PerfConfig:
    cfg = PerfConfig()
    if args.base_url:
        cfg.base_url = args.base_url
    if args.frontend_url:
        cfg.frontend_url = args.frontend_url
    if args.db_url:
        cfg.database_url = args.db_url
    return cfg


def execute_cli_suite(
    *,
    suite_name: str,
    args: argparse.Namespace,
    stages_builder: Callable[[PerfConfig], list[dict[str, Any]]],
    perf_dir: Path,
    stop_on_saturation: bool,
    run_suite_fn: Callable[..., Any],
    interrupt_label: str,
) -> int:
    try:
        cfg = build_cli_config(args)
        stages = stages_builder(cfg)
        assert_safe_load_limits(stages, cfg)
        report = asyncio.run(
            run_suite_fn(
                suite_name=suite_name,
                stages=stages,
                cfg=cfg,
                manifest_path=perf_dir / "reports" / "seed_manifest.json",
                report_dir=perf_dir / "reports",
                think_ms=args.think_ms,
                target_pid=args.target_pid,
                stop_on_saturation=stop_on_saturation,
            )
        )
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return EXIT_SAFETY_BLOCKED
    except KeyboardInterrupt:
        print(f"[INTERROMPIDO] {interrupt_label} encerrado com segurança via Ctrl+C.", file=sys.stderr)
        return EXIT_INTERRUPTED

    evaluation = evaluate_suite_report(suite_name, report, cfg)
    print(format_evaluation_summary(evaluation))
    return int(evaluation["exit_code"])
