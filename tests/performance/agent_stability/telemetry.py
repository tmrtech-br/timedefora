"""Resource telemetry snapshots and leak-detection assertions for 5-session stability QA (Card #274)."""
from __future__ import annotations

import asyncio
import gc
import os
import threading
import time
import weakref
from dataclasses import asdict, dataclass
from typing import Any, Iterable

import psutil

from helpers.sys_monitor import sample_nvidia_smi


@dataclass(frozen=True)
class ResourceSnapshot:
    """Point-in-time resource footprint for ConsoleAgent stability verification."""

    label: str
    ts_monotonic: float
    peers_active: int
    peers_closing: int
    asyncio_tasks_total: int
    threads_python: int
    threads_os: int
    open_sockets_inet: int
    process_handles_or_fds: int
    buffers_pending_frames: int
    encoder_instances_alive: int
    rss_mb: float
    vram_used_mib: float | None = None
    nvenc_sessions: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ResourceBudget:
    """Post-cleanup resource recovery ceilings (strict by default so leaks fail tests)."""

    max_peers_active: int = 0
    max_peers_closing: int = 0
    max_asyncio_task_delta: int = 0
    max_python_thread_delta: int = 0
    max_os_thread_delta: int = 2
    max_socket_delta: int = 2
    max_handle_delta: int = 40
    max_buffers_pending: int = 0
    max_encoders_alive: int = 0
    max_rss_growth_mb: float = 40.0
    max_rss_slope_mb_per_cycle: float = 6.0
    max_vram_delta_mib: float = 16.0
    max_nvenc_delta: int = 0


def count_tracked_buffer_items(buffers: Iterable[Any] | None) -> int:
    """Count total pending items across tracked queues, deques, and receiver buffers."""
    if not buffers:
        return 0
    total = 0
    for obj in buffers:
        if obj is None:
            continue
        if hasattr(obj, "qsize") and callable(obj.qsize):
            try:
                total += int(obj.qsize())
                continue
            except Exception:
                pass
        if hasattr(obj, "_audio") and hasattr(obj, "_monitor_audio"):
            try:
                total += len(obj._audio) + len(obj._monitor_audio)
                if getattr(obj, "latest_video", None) is not None:
                    total += 1
                continue
            except Exception:
                pass
        if hasattr(obj, "__len__"):
            try:
                total += len(obj)
            except Exception:
                pass
    return total


def count_live_weakrefs(refs: Iterable[weakref.ReferenceType[Any]] | None) -> int:
    if not refs:
        return 0
    return sum(1 for r in refs if r() is not None)


def _process_handle_or_fd_count(proc: psutil.Process) -> int:
    if hasattr(proc, "num_handles"):
        try:
            return int(proc.num_handles())
        except Exception:
            pass
    if hasattr(proc, "num_fds"):
        try:
            return int(proc.num_fds())
        except Exception:
            pass
    return 0


def _process_inet_socket_count(proc: psutil.Process) -> int:
    try:
        if hasattr(proc, "net_connections"):
            return len(proc.net_connections(kind="inet"))
        return len(proc.connections(kind="inet"))
    except Exception:
        return 0


def _current_asyncio_task_count() -> int:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    return sum(1 for t in asyncio.all_tasks(loop) if not t.done())


def capture_resource_snapshot(
    label: str,
    *,
    hub: Any | None = None,
    tracked_buffers: Iterable[Any] | None = None,
    tracked_encoders: Iterable[weakref.ReferenceType[Any]] | None = None,
    include_gpu: bool = False,
    run_gc: bool = False,
    gpu_sampler: Any | None = None,
) -> ResourceSnapshot:
    """Collect a consistent snapshot of peers, tasks, threads, sockets/FDs, buffers, encoders, RAM, VRAM."""
    if run_gc:
        gc.collect()
    proc = psutil.Process(os.getpid())
    with proc.oneshot():
        rss_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)
        threads_os = int(proc.num_threads())
        handles = _process_handle_or_fd_count(proc)
    sockets_inet = _process_inet_socket_count(proc)

    peers_active = len(getattr(hub, "peers", {}) or {}) if hub is not None else 0
    closing_map = getattr(hub, "_closing", {}) or {} if hub is not None else {}
    peers_closing = sum(len(entries) for entries in closing_map.values())

    vram_used: float | None = None
    nvenc_sessions: int | None = None
    if include_gpu:
        gpu = gpu_sampler() if gpu_sampler is not None else sample_nvidia_smi()
        if isinstance(gpu, dict):
            raw_vram = gpu.get("vram_used_mib")
            raw_nv = gpu.get("nvenc_sessions")
            vram_used = float(raw_vram) if raw_vram is not None else None
            nvenc_sessions = int(raw_nv) if raw_nv is not None else None

    return ResourceSnapshot(
        label=label,
        ts_monotonic=round(time.monotonic(), 4),
        peers_active=peers_active,
        peers_closing=peers_closing,
        asyncio_tasks_total=_current_asyncio_task_count(),
        threads_python=threading.active_count(),
        threads_os=threads_os,
        open_sockets_inet=sockets_inet,
        process_handles_or_fds=handles,
        buffers_pending_frames=count_tracked_buffer_items(tracked_buffers),
        encoder_instances_alive=count_live_weakrefs(tracked_encoders),
        rss_mb=rss_mb,
        vram_used_mib=vram_used,
        nvenc_sessions=nvenc_sessions,
    )


def _linear_slope(values: list[float]) -> float:
    """Ordinary least-squares slope per step (0.0 if fewer than 2 samples)."""
    n = len(values)
    if n < 2:
        return 0.0
    xs = list(range(n))
    mean_x = sum(xs) / n
    mean_y = sum(values) / n
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, values))
    den = sum((x - mean_x) ** 2 for x in xs)
    if den == 0:
        return 0.0
    return round(num / den, 4)


def evaluate_resource_recovery(
    baseline: ResourceSnapshot,
    post_cycle_snapshots: list[ResourceSnapshot],
    *,
    budget: ResourceBudget | None = None,
) -> dict[str, Any]:
    """Audit post-cleanup snapshots against baseline and detect leaks or unbounded growth."""
    if not post_cycle_snapshots:
        raise ValueError("Nenhum snapshot pós-ciclo fornecido para avaliação de recuperação.")
    cfg = budget or ResourceBudget()
    final = post_cycle_snapshots[-1]
    violations: list[str] = []

    if final.peers_active > cfg.max_peers_active:
        violations.append(
            f"peers_active não zerou após encerramento ({final.peers_active} > {cfg.max_peers_active})."
        )
    if final.peers_closing > cfg.max_peers_closing:
        violations.append(
            f"peers_closing retidos em _closing ({final.peers_closing} > {cfg.max_peers_closing})."
        )

    task_delta = final.asyncio_tasks_total - baseline.asyncio_tasks_total
    if task_delta > cfg.max_asyncio_task_delta:
        violations.append(
            f"vazamento de tasks asyncio: delta={task_delta} "
            f"(baseline={baseline.asyncio_tasks_total}, final={final.asyncio_tasks_total}, limite={cfg.max_asyncio_task_delta})."
        )

    py_thread_delta = final.threads_python - baseline.threads_python
    if py_thread_delta > cfg.max_python_thread_delta:
        violations.append(
            f"vazamento de threads Python: delta={py_thread_delta} "
            f"(baseline={baseline.threads_python}, final={final.threads_python}, limite={cfg.max_python_thread_delta})."
        )

    os_thread_delta = final.threads_os - baseline.threads_os
    if os_thread_delta > cfg.max_os_thread_delta:
        violations.append(
            f"crescimento de threads do SO: delta={os_thread_delta} "
            f"(baseline={baseline.threads_os}, final={final.threads_os}, limite={cfg.max_os_thread_delta})."
        )

    socket_delta = final.open_sockets_inet - baseline.open_sockets_inet
    if socket_delta > cfg.max_socket_delta:
        violations.append(
            f"vazamento de sockets inet: delta={socket_delta} "
            f"(baseline={baseline.open_sockets_inet}, final={final.open_sockets_inet}, limite={cfg.max_socket_delta})."
        )

    handle_delta = final.process_handles_or_fds - baseline.process_handles_or_fds
    if handle_delta > cfg.max_handle_delta:
        violations.append(
            f"crescimento excessivo de handles/FDs: delta={handle_delta} "
            f"(baseline={baseline.process_handles_or_fds}, final={final.process_handles_or_fds}, limite={cfg.max_handle_delta})."
        )

    if final.buffers_pending_frames > cfg.max_buffers_pending:
        violations.append(
            f"buffers pendentes após encerramento ({final.buffers_pending_frames} > {cfg.max_buffers_pending})."
        )

    if final.encoder_instances_alive > cfg.max_encoders_alive:
        violations.append(
            f"instâncias de encoder ainda vivas após encerramento ({final.encoder_instances_alive} > {cfg.max_encoders_alive})."
        )

    rss_delta_mb = round(final.rss_mb - baseline.rss_mb, 2)
    rss_series = [baseline.rss_mb] + [s.rss_mb for s in post_cycle_snapshots]
    rss_slope = _linear_slope(rss_series)
    if rss_delta_mb > cfg.max_rss_growth_mb:
        violations.append(
            f"crescimento de RSS acima do orçamento: +{rss_delta_mb} MB > {cfg.max_rss_growth_mb} MB."
        )
    if len(post_cycle_snapshots) >= 3 and rss_slope > cfg.max_rss_slope_mb_per_cycle:
        violations.append(
            f"tendência monotônica de crescimento de RSS: +{rss_slope} MB/ciclo > {cfg.max_rss_slope_mb_per_cycle} MB/ciclo."
        )

    vram_delta_mib: float | None = None
    nvenc_delta: int | None = None
    if baseline.vram_used_mib is not None and final.vram_used_mib is not None:
        vram_delta_mib = round(final.vram_used_mib - baseline.vram_used_mib, 2)
        if vram_delta_mib > cfg.max_vram_delta_mib:
            violations.append(
                f"crescimento de VRAM acima do orçamento: +{vram_delta_mib} MiB > {cfg.max_vram_delta_mib} MiB."
            )
    if baseline.nvenc_sessions is not None and final.nvenc_sessions is not None:
        nvenc_delta = int(final.nvenc_sessions - baseline.nvenc_sessions)
        if nvenc_delta > cfg.max_nvenc_delta:
            violations.append(
                f"sessões NVENC não liberadas: delta={nvenc_delta} "
                f"(baseline={baseline.nvenc_sessions}, final={final.nvenc_sessions})."
            )

    return {
        "passed": len(violations) == 0,
        "violations": violations,
        "cycles_evaluated": len(post_cycle_snapshots),
        "baseline": baseline.to_dict(),
        "final": final.to_dict(),
        "deltas": {
            "peers_active": final.peers_active - baseline.peers_active,
            "peers_closing": final.peers_closing - baseline.peers_closing,
            "asyncio_tasks": task_delta,
            "threads_python": py_thread_delta,
            "threads_os": os_thread_delta,
            "open_sockets_inet": socket_delta,
            "process_handles_or_fds": handle_delta,
            "buffers_pending_frames": final.buffers_pending_frames - baseline.buffers_pending_frames,
            "encoder_instances_alive": final.encoder_instances_alive - baseline.encoder_instances_alive,
            "rss_mb": rss_delta_mb,
            "vram_used_mib": vram_delta_mib,
            "nvenc_sessions": nvenc_delta,
        },
        "trends": {
            "rss_slope_mb_per_cycle": rss_slope,
            "tasks_per_cycle": [s.asyncio_tasks_total for s in post_cycle_snapshots],
            "threads_python_per_cycle": [s.threads_python for s in post_cycle_snapshots],
            "peers_closing_per_cycle": [s.peers_closing for s in post_cycle_snapshots],
            "encoders_alive_per_cycle": [s.encoder_instances_alive for s in post_cycle_snapshots],
            "rss_mb_per_cycle": [s.rss_mb for s in post_cycle_snapshots],
        },
    }
