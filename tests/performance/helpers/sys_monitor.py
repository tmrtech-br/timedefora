"""System, process, and GPU (nvidia-smi) telemetry sampler."""
from __future__ import annotations

import os
import shutil
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any, Sequence

import psutil


def sample_nvidia_smi() -> dict[str, Any] | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,utilization.memory,memory.used,memory.total,encoder.stats.sessionCount,encoder.stats.averageFps,encoder.stats.averageLatency",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=3,
        ).strip()
        if not out:
            return None
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        return {
            "gpu_util_pct": float(parts[0]) if parts[0] not in ("N/A", "[N/A]", "") else None,
            "vram_util_pct": float(parts[1]) if parts[1] not in ("N/A", "[N/A]", "") else None,
            "vram_used_mib": float(parts[2]) if parts[2] not in ("N/A", "[N/A]", "") else None,
            "vram_total_mib": float(parts[3]) if parts[3] not in ("N/A", "[N/A]", "") else None,
            "nvenc_sessions": int(parts[4]) if len(parts) > 4 and parts[4] not in ("N/A", "[N/A]", "") else None,
            "nvenc_avg_fps": float(parts[5]) if len(parts) > 5 and parts[5] not in ("N/A", "[N/A]", "") else None,
            "nvenc_avg_latency_us": float(parts[6]) if len(parts) > 6 and parts[6] not in ("N/A", "[N/A]", "") else None,
        }
    except Exception:
        return None


def _measure_watch_paths(paths: Sequence[Path]) -> tuple[int, int]:
    """Return (total_bytes, file_count) across watched log/temp paths safely."""
    total_bytes = 0
    file_count = 0
    for p in paths:
        try:
            if not p.exists():
                continue
            if p.is_file():
                total_bytes += p.stat().st_size
                file_count += 1
            elif p.is_dir():
                for root, _dirs, files in os.walk(p):
                    for fname in files:
                        fp = Path(root) / fname
                        try:
                            total_bytes += fp.stat().st_size
                            file_count += 1
                        except OSError:
                            continue
        except OSError:
            continue
    return total_bytes, file_count


class SysMonitor:
    def __init__(
        self,
        target_pid: int | None = None,
        *,
        disk_path: str | Path | None = None,
        watch_paths: Sequence[str | Path] | None = None,
    ) -> None:
        self.target_pid = target_pid
        self.disk_path = str(Path(disk_path).resolve()) if disk_path else str(Path.cwd().resolve())
        self.watch_paths: list[Path] = [Path(p) for p in (watch_paths or []) if str(p).strip()]
        self._proc: psutil.Process | None = None
        if target_pid:
            try:
                self._proc = psutil.Process(target_pid)
                self._proc.cpu_percent(interval=None)
            except psutil.NoSuchProcess:
                self._proc = None
        self._runner_proc = psutil.Process(os.getpid())
        psutil.cpu_percent(interval=None)
        self._net_prev = psutil.net_io_counters()
        self._disk_prev = psutil.disk_io_counters()
        self._ts_prev = time.monotonic()
        self.samples: list[dict[str, Any]] = []

    def _sample_target_proc(self) -> dict[str, Any]:
        if self._proc is None:
            return {}
        try:
            with self._proc.oneshot():
                mem = self._proc.memory_info()
                proc_info: dict[str, Any] = {
                    "proc_cpu_pct": round(self._proc.cpu_percent(interval=None), 2),
                    "proc_rss_mb": round(mem.rss / (1024 * 1024), 2),
                    "proc_vms_mb": round(mem.vms / (1024 * 1024), 2),
                    "proc_threads": self._proc.num_threads(),
                }
                if hasattr(mem, "private"):
                    proc_info["proc_private_mb"] = round(mem.private / (1024 * 1024), 2)
            # memory_full_info gives USS (unique set size — best OS heap/private indicator)
            try:
                full_mem = self._proc.memory_full_info()
                if hasattr(full_mem, "uss"):
                    proc_info["proc_uss_mb"] = round(full_mem.uss / (1024 * 1024), 2)
                if "proc_private_mb" not in proc_info and hasattr(full_mem, "uss"):
                    proc_info["proc_private_mb"] = proc_info["proc_uss_mb"]
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError, AttributeError):
                pass
            # Handles (Windows) or FDs (POSIX)
            try:
                if hasattr(self._proc, "num_handles"):
                    proc_info["proc_handles"] = int(self._proc.num_handles())
                elif hasattr(self._proc, "num_fds"):
                    proc_info["proc_handles"] = int(self._proc.num_fds())
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                pass
            # TCP connection states for the target process
            try:
                conn_fn = getattr(self._proc, "net_connections", None) or getattr(self._proc, "connections", None)
                if conn_fn is not None:
                    conns = conn_fn(kind="inet")
                    est = sum(1 for c in conns if c.status == psutil.CONN_ESTABLISHED)
                    cw = sum(1 for c in conns if c.status == psutil.CONN_CLOSE_WAIT)
                    tw = sum(1 for c in conns if c.status == psutil.CONN_TIME_WAIT)
                    proc_info["proc_tcp_established"] = est
                    proc_info["proc_tcp_close_wait"] = cw
                    proc_info["proc_tcp_time_wait"] = tw
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                pass
            return proc_info
        except psutil.NoSuchProcess:
            self._proc = None
            return {}

    def sample_once(self, include_gpu: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        dt = max(now - self._ts_prev, 0.001)
        cpu_pct = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        net_now = psutil.net_io_counters()
        disk_now = psutil.disk_io_counters()

        net_tx_bps = (net_now.bytes_sent - self._net_prev.bytes_sent) * 8.0 / dt
        net_rx_bps = (net_now.bytes_recv - self._net_prev.bytes_recv) * 8.0 / dt
        disk_read_kbs = (disk_now.read_bytes - self._disk_prev.read_bytes) / 1024.0 / dt if disk_now and self._disk_prev else 0.0
        disk_write_kbs = (disk_now.write_bytes - self._disk_prev.write_bytes) / 1024.0 / dt if disk_now and self._disk_prev else 0.0

        self._net_prev = net_now
        self._disk_prev = disk_now
        self._ts_prev = now

        disk_info: dict[str, Any] = {}
        try:
            du = psutil.disk_usage(self.disk_path)
            disk_info = {
                "disk_used_pct": round(float(du.percent), 2),
                "disk_free_gb": round(du.free / (1024 ** 3), 2),
            }
        except OSError:
            pass

        watch_info: dict[str, Any] = {}
        if self.watch_paths:
            w_bytes, w_files = _measure_watch_paths(self.watch_paths)
            watch_info = {
                "watched_bytes": w_bytes,
                "watched_mb": round(w_bytes / (1024 * 1024), 3),
                "watched_files": w_files,
            }

        runner_rss_mb = round(self._runner_proc.memory_info().rss / (1024 * 1024), 2)
        proc_info = self._sample_target_proc()

        entry = {
            "ts": round(time.time(), 3),
            "cpu_pct": round(cpu_pct, 2),
            "ram_pct": round(vm.percent, 2),
            "ram_used_mb": round(vm.used / (1024 * 1024), 1),
            "ram_total_mb": round(vm.total / (1024 * 1024), 1),
            "net_tx_mbps": round(net_tx_bps / 1_000_000.0, 3),
            "net_rx_mbps": round(net_rx_bps / 1_000_000.0, 3),
            "disk_read_kbs": round(disk_read_kbs, 1),
            "disk_write_kbs": round(disk_write_kbs, 1),
            "runner_rss_mb": runner_rss_mb,
            **disk_info,
            **watch_info,
            **proc_info,
        }
        if include_gpu:
            gpu = sample_nvidia_smi()
            if gpu:
                entry["gpu"] = gpu
        self.samples.append(entry)
        return entry

    def summary(self) -> dict[str, Any]:
        if not self.samples:
            return {}
        res: dict[str, Any] = {
            "samples_count": len(self.samples),
            "cpu_avg_pct": round(statistics.mean(s["cpu_pct"] for s in self.samples), 2),
            "cpu_peak_pct": max(s["cpu_pct"] for s in self.samples),
            "ram_avg_pct": round(statistics.mean(s["ram_pct"] for s in self.samples), 2),
            "ram_peak_pct": max(s["ram_pct"] for s in self.samples),
            "ram_peak_mb": max(s["ram_used_mb"] for s in self.samples),
            "disk_write_kbs_avg": round(statistics.mean(s["disk_write_kbs"] for s in self.samples), 1),
            "disk_write_kbs_peak": max(s["disk_write_kbs"] for s in self.samples),
            "runner_rss_start_mb": self.samples[0].get("runner_rss_mb"),
            "runner_rss_end_mb": self.samples[-1].get("runner_rss_mb"),
            "runner_rss_peak_mb": max(s.get("runner_rss_mb", 0.0) for s in self.samples),
        }
        if any("disk_used_pct" in s for s in self.samples):
            disk_samples = [s for s in self.samples if "disk_used_pct" in s]
            res["disk_used_peak_pct"] = max(s["disk_used_pct"] for s in disk_samples)
            res["disk_free_min_gb"] = min(s["disk_free_gb"] for s in disk_samples)
        if any("watched_mb" in s for s in self.samples):
            w_samples = [s for s in self.samples if "watched_mb" in s]
            res["watched_start_mb"] = w_samples[0]["watched_mb"]
            res["watched_end_mb"] = w_samples[-1]["watched_mb"]
            res["watched_growth_mb"] = round(w_samples[-1]["watched_mb"] - w_samples[0]["watched_mb"], 3)
            res["watched_files_end"] = w_samples[-1]["watched_files"]
        if any("proc_rss_mb" in s for s in self.samples):
            rss_vals = [s["proc_rss_mb"] for s in self.samples if "proc_rss_mb" in s]
            res["proc_rss_start_mb"] = rss_vals[0]
            res["proc_rss_end_mb"] = rss_vals[-1]
            res["proc_rss_delta_mb"] = round(rss_vals[-1] - rss_vals[0], 2)
            res["proc_rss_peak_mb"] = max(rss_vals)
            res["proc_cpu_peak_pct"] = max(s["proc_cpu_pct"] for s in self.samples if "proc_cpu_pct" in s)
            res["proc_cpu_avg_pct"] = round(
                statistics.mean(s["proc_cpu_pct"] for s in self.samples if "proc_cpu_pct" in s), 2
            )
            threads_vals = [s["proc_threads"] for s in self.samples if "proc_threads" in s]
            res["proc_threads_start"] = threads_vals[0]
            res["proc_threads_end"] = threads_vals[-1]
            res["proc_threads_peak"] = max(threads_vals)
        if any("proc_private_mb" in s for s in self.samples):
            priv_vals = [s["proc_private_mb"] for s in self.samples if "proc_private_mb" in s]
            res["proc_private_start_mb"] = priv_vals[0]
            res["proc_private_end_mb"] = priv_vals[-1]
            res["proc_private_delta_mb"] = round(priv_vals[-1] - priv_vals[0], 2)
            res["proc_private_peak_mb"] = max(priv_vals)
        if any("proc_uss_mb" in s for s in self.samples):
            uss_vals = [s["proc_uss_mb"] for s in self.samples if "proc_uss_mb" in s]
            res["proc_uss_start_mb"] = uss_vals[0]
            res["proc_uss_end_mb"] = uss_vals[-1]
            res["proc_uss_peak_mb"] = max(uss_vals)
        if any("proc_handles" in s for s in self.samples):
            h_vals = [s["proc_handles"] for s in self.samples if "proc_handles" in s]
            res["proc_handles_start"] = h_vals[0]
            res["proc_handles_end"] = h_vals[-1]
            res["proc_handles_delta"] = h_vals[-1] - h_vals[0]
            res["proc_handles_peak"] = max(h_vals)
        if any("proc_tcp_established" in s for s in self.samples):
            res["proc_tcp_established_peak"] = max(
                s["proc_tcp_established"] for s in self.samples if "proc_tcp_established" in s
            )
            res["proc_tcp_close_wait_peak"] = max(
                s["proc_tcp_close_wait"] for s in self.samples if "proc_tcp_close_wait" in s
            )
            res["proc_tcp_time_wait_peak"] = max(
                s["proc_tcp_time_wait"] for s in self.samples if "proc_tcp_time_wait" in s
            )
        return res
