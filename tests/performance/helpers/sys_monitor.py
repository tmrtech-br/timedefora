"""System, process, and GPU (nvidia-smi) telemetry sampler."""
from __future__ import annotations

import shutil
import statistics
import subprocess
import time
from typing import Any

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


class SysMonitor:
    def __init__(self, target_pid: int | None = None) -> None:
        self.target_pid = target_pid
        self._proc: psutil.Process | None = None
        if target_pid:
            try:
                self._proc = psutil.Process(target_pid)
                self._proc.cpu_percent(interval=None)
            except psutil.NoSuchProcess:
                self._proc = None
        psutil.cpu_percent(interval=None)
        self._net_prev = psutil.net_io_counters()
        self._disk_prev = psutil.disk_io_counters()
        self._ts_prev = time.monotonic()
        self.samples: list[dict[str, Any]] = []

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

        proc_info: dict[str, Any] = {}
        if self._proc is not None:
            try:
                with self._proc.oneshot():
                    proc_info = {
                        "proc_cpu_pct": round(self._proc.cpu_percent(interval=None), 2),
                        "proc_rss_mb": round(self._proc.memory_info().rss / (1024 * 1024), 2),
                        "proc_threads": self._proc.num_threads(),
                    }
            except psutil.NoSuchProcess:
                self._proc = None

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
        }
        if any("proc_rss_mb" in s for s in self.samples):
            res["proc_rss_start_mb"] = next(s["proc_rss_mb"] for s in self.samples if "proc_rss_mb" in s)
            res["proc_rss_end_mb"] = [s["proc_rss_mb"] for s in self.samples if "proc_rss_mb" in s][-1]
            res["proc_rss_peak_mb"] = max(s["proc_rss_mb"] for s in self.samples if "proc_rss_mb" in s)
            res["proc_cpu_peak_pct"] = max(s["proc_cpu_pct"] for s in self.samples if "proc_cpu_pct" in s)
            res["proc_threads_peak"] = max(s["proc_threads"] for s in self.samples if "proc_threads" in s)
        return res
