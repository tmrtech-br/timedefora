"""Card #270: bounded discrete-event fault harness for five mock sessions.

This is a scheduling MODEL, not a benchmark of ConsoleAgent. All times are
virtual milliseconds. No sleep, threads, sockets, media imports or subprocesses.
Reuses #273's distributions/freezes; real QA must retain its host safety guards.
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
from dataclasses import asdict, dataclass, field

from streaming_lab.metrics_eval import detect_freezes, summarize_distribution

KINDS = {"slow", "failure", "reconnect", "loop_block", "executor_slow"}


def _finite(value, name, minimum=0, maximum=10000):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not minimum <= value <= maximum):
        raise ValueError(f"{name} must be finite in [{minimum}, {maximum}]")


@dataclass(frozen=True)
class Injection:
    kind: str
    target: int = 0
    at_ms: float = 400
    duration_ms: float = 600

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"unknown injection: {self.kind}")
        if type(self.target) is not int or not 0 <= self.target < 5:
            raise ValueError("target must be an integer session slot 0..4")
        _finite(self.at_ms, "at_ms")
        _finite(self.duration_ms, "duration_ms")


@dataclass
class MockSession:
    slot: int
    generation: int = 1
    errors: int = 0
    injections: int = 0
    arrivals: list[float] = field(default_factory=list)
    latency: list[float] = field(default_factory=list)
    loop_lag: list[float] = field(default_factory=list)
    executor_wait: list[float] = field(default_factory=list)


def run_scenario(injection: Injection | None = None, *, window_ms=2000,
                 period_ms=20, executor_workers=5):
    """One in-flight frame per mock; skip missed slots, never catch-up bursts.

    `slow` is cooperative per-session waiting; `loop_block` holds the common
    dispatch loop; `executor_slow` occupies one shared executor worker. Failure
    drops one frame with a caught session-local error; reconnect discards old
    work and advances only the target generation after a local outage.
    These are explicit assumptions, not replicas of product error handling.
    """
    _finite(window_ms, "window_ms", 1)
    _finite(period_ms, "period_ms", 1, window_ms)
    if type(executor_workers) is not int or not 1 <= executor_workers <= 32:
        raise ValueError("executor_workers must be an integer 1..32")
    if injection is not None and not isinstance(injection, Injection):
        raise ValueError("injection must be an Injection or None")
    if injection is not None and injection.at_ms >= window_ms:
        raise ValueError("injection must occur inside the observation window")
    sessions = [MockSession(i) for i in range(5)]
    # (ready time, insertion order, phase, slot, nominal frame deadline)
    events = []
    sequence = 0

    def schedule(ready, phase, slot, nominal):
        nonlocal sequence
        sequence += 1
        heapq.heappush(events, (ready, sequence, phase, slot, nominal))

    for session in sessions:
        schedule(0, "submit", session.slot, 0)
    workers = [0.0] * executor_workers
    loop_available = 0.0

    def next_frame(session, nominal, now):
        deadline = max(nominal + period_ms, (math.floor(now / period_ms) + 1) * period_ms)
        if deadline < window_ms:
            schedule(deadline, "submit", session.slot, deadline)

    while events:
        ready, _, phase, slot, nominal = heapq.heappop(events)
        now = max(ready, loop_available)
        if now >= window_ms:
            break
        session = sessions[slot]
        session.loop_lag.append(now - ready)
        if phase == "resume":
            session.generation += 1
            next_frame(session, nominal, now)
            continue
        if phase == "complete":
            session.arrivals.append(now / 1000)
            session.latency.append(now - nominal)
            next_frame(session, nominal, now)
            continue
        service_ms = 1.0
        if (injection is not None and slot == injection.target
                and nominal >= injection.at_ms and not session.injections):
            session.injections += 1
            if injection.kind == "failure":
                session.errors += 1
                next_frame(session, nominal, now)
                continue
            if injection.kind == "reconnect":
                schedule(now + injection.duration_ms, "resume", slot, nominal)
                continue
            if injection.kind == "slow":
                # Waiting is outside the shared executor and event loop.
                schedule(now + injection.duration_ms + service_ms, "complete", slot, nominal)
                continue
            if injection.kind == "loop_block":
                loop_available = now = now + injection.duration_ms
            elif injection.kind == "executor_slow":
                service_ms += injection.duration_ms
        available = heapq.heappop(workers)
        started = max(now, available)
        session.executor_wait.append(started - now)
        finished = started + service_ms
        heapq.heappush(workers, finished)
        schedule(finished, "complete", slot, nominal)

    if injection is not None and not sessions[injection.target].injections:
        raise ValueError("injection was not reached by a frame inside the window")
    expected_frames = math.ceil(window_ms / period_ms)
    return {
        "measurement_kind": "virtual_time_model",
        "hardware_validated": False,
        "resource_measurements": None,
        "parameters": {"window_ms": window_ms, "period_ms": period_ms,
                       "executor_workers": executor_workers,
                       "injection": asdict(injection) if injection else None},
        "sessions": [{
            "slot": s.slot, "generation": s.generation, "errors": s.errors,
            "injections": s.injections, "frames": len(s.arrivals),
            "loss_pct": round(100 * (expected_frames - len(s.arrivals)) / expected_frames, 3),
            "latency_ms": summarize_distribution(s.latency),
            "loop_lag_ms": summarize_distribution(s.loop_lag),
            "executor_wait_ms": summarize_distribution(s.executor_wait),
            "freezes": detect_freezes(s.arrivals, window_start_s=0,
                                      window_end_s=window_ms / 1000),
        } for s in sessions],
    }


def compare_scenarios(injection: Injection, **kwargs):
    baseline = run_scenario(**kwargs)
    injected = run_scenario(injection, **kwargs)
    bystanders = []
    for before, after in zip(baseline["sessions"], injected["sessions"]):
        if after["slot"] == injection.target:
            continue
        bystanders.append({
            "slot": after["slot"], "unchanged": before == after,
            "delta_p99_ms": (after["latency_ms"]["p99"] - before["latency_ms"]["p99"]
                             if after["frames"] and before["frames"] else None),
            "freeze_count": after["freezes"]["count"], "errors": after["errors"],
            "max_loop_lag_ms": after["loop_lag_ms"]["max"],
            "max_executor_wait_ms": after["executor_wait_ms"]["max"],
        })
    return {"measurement_kind": "virtual_time_model", "hardware_validated": False,
            "resource_measurements": None, "baseline": baseline, "injected": injected,
            "bystanders": bystanders,
            "unaffected_sessions_unchanged": all(p["unchanged"] for p in bystanders)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--kind", choices=sorted(KINDS))
    mode.add_argument("--suite", action="store_true", help="fixed reproducible offline matrix")
    parser.add_argument("--target", type=int, default=0)
    parser.add_argument("--executor-workers", type=int, default=5)
    args = parser.parse_args()
    if args.suite:
        result = {"measurement_kind": "virtual_time_model", "hardware_validated": False,
                  "resource_measurements": None, "scenarios": {
                      kind: compare_scenarios(Injection(kind)) for kind in sorted(KINDS)},
                  "saturated_executor": compare_scenarios(Injection("executor_slow"), executor_workers=1)}
    else:
        result = compare_scenarios(Injection(args.kind, target=args.target),
                                   executor_workers=args.executor_workers)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
