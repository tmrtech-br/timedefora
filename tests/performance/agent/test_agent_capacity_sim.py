"""Simulated PS5 ConsoleAgent & WebRTC capacity benchmark (1 to 6 concurrent sessions).

Uses real agent components (`consoleagent.video_encoder`, `aiortc`, `av`, `asyncio`, `psutil`, `nvidia-smi`)
without requiring physical PS5 consoles. Does NOT extrapolate simulated capacity as proven physical capacity.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psutil

if TYPE_CHECKING:
    import av
    from aiortc import MediaStreamTrack as _BaseMediaStreamTrack
else:
    try:
        from aiortc import MediaStreamTrack as _BaseMediaStreamTrack
    except ImportError:
        _BaseMediaStreamTrack = object

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENT_DIR = REPO_ROOT / "agent"
PERF_DIR = REPO_ROOT / "tests" / "performance"
sys.path.insert(0, str(AGENT_DIR))
sys.path.insert(0, str(PERF_DIR))

def _load_encoder_for():
    from consoleagent.video_encoder import encoder_for

    return encoder_for
from config.settings import PerfConfig  # noqa: E402
from helpers.charts import write_bar_line_svg  # noqa: E402
from helpers.metrics import percentile  # noqa: E402
from helpers.safety import SafetyError, assert_perf_opt_in, sanitize_message  # noqa: E402
from helpers.sys_monitor import sample_nvidia_smi  # noqa: E402


class SyntheticPs5VideoTrack(_BaseMediaStreamTrack):
    kind = "video"

    def __init__(self, width: int = 1280, height: int = 720, fps: int = 30) -> None:
        import av
        import numpy as np

        super().__init__()
        self.width = width
        self.height = height
        self.fps = fps
        self._pts = 0
        self._start = time.perf_counter()
        # Pre-allocate synthetic frame buffer to avoid measuring numpy allocation noise
        arr = np.full((height, width, 3), 64, dtype=np.uint8)
        arr[100:220, 100:320] = (180, 90, 240)
        self._base_frame = av.VideoFrame.from_ndarray(arr, format="rgb24").reformat(format="yuv420p")

    async def recv(self) -> av.VideoFrame:
        target = self._start + (self._pts / self.fps)
        now = time.perf_counter()
        if target > now:
            await asyncio.sleep(target - now)
        frame = av.VideoFrame(self.width, self.height, "yuv420p")
        for dst, src in zip(frame.planes, self._base_frame.planes):
            dst.update(bytes(src))
        frame.pts = self._pts
        frame.time_base = Fraction(1, self.fps)
        self._pts += 1
        return frame


async def _run_simulated_session(
    session_idx: int,
    duration_s: float,
    fps: int,
    bitrate_kbps: int,
    hardware: str | None,
) -> dict[str, Any]:
    from aiortc import RTCPeerConnection
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters

    encoder_for = _load_encoder_for()
    codec = RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000)
    enc = encoder_for(codec, bitrate_kbps, preset="veryfast", hardware=hardware)

    pc_send = RTCPeerConnection()
    pc_recv = RTCPeerConnection()
    track = SyntheticPs5VideoTrack(1280, 720, fps=fps)
    pc_send.addTrack(track)
    dc = pc_send.createDataChannel("controls")

    ctrl_latencies_ms: list[float] = []

    @pc_recv.on("datachannel")
    def on_dc(channel):
        @channel.on("message")
        def on_msg(msg):
            if isinstance(msg, str) and msg.startswith("t:"):
                sent = float(msg[2:])
                ctrl_latencies_ms.append((time.perf_counter() - sent) * 1000.0)

    offer = await pc_send.createOffer()
    await pc_send.setLocalDescription(offer)
    await pc_recv.setRemoteDescription(pc_send.localDescription)
    answer = await pc_recv.createAnswer()
    await pc_recv.setLocalDescription(answer)
    await pc_send.setRemoteDescription(pc_recv.localDescription)

    encode_times_ms: list[float] = []
    bytes_encoded = 0
    frames_encoded = 0
    frames_dropped = 0
    stop_at = time.perf_counter() + duration_s
    frame_budget_ms = 1000.0 / fps

    loop = asyncio.get_running_loop()

    async def encode_loop():
        nonlocal bytes_encoded, frames_encoded, frames_dropped
        while time.perf_counter() < stop_at:
            frame = await track.recv()
            t0 = time.perf_counter()
            payloads, _ = await loop.run_in_executor(None, enc.encode, frame, frames_encoded == 0)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            encode_times_ms.append(dt_ms)
            frames_encoded += 1
            if dt_ms > frame_budget_ms:
                frames_dropped += 1
            bytes_encoded += sum(len(p) for p in payloads)

    async def control_loop():
        while time.perf_counter() < stop_at:
            if dc.readyState == "open":
                dc.send(f"t:{time.perf_counter()}")
            await asyncio.sleep(0.05)

    try:
        await asyncio.wait_for(asyncio.gather(encode_loop(), control_loop()), timeout=duration_s + 5.0)
    finally:
        await pc_send.close()
        await pc_recv.close()

    encode_sorted = sorted(encode_times_ms)
    ctrl_sorted = sorted(ctrl_latencies_ms)
    return {
        "session_idx": session_idx,
        "codec_used": getattr(getattr(enc, "codec", None), "name", "unknown"),
        "hardware_requested": hardware,
        "frames_encoded": frames_encoded,
        "achieved_fps": round(frames_encoded / max(duration_s, 0.001), 2),
        "frames_over_budget": frames_dropped,
        "encode_p50_ms": percentile(encode_sorted, 50),
        "encode_p95_ms": percentile(encode_sorted, 95),
        "encode_p99_ms": percentile(encode_sorted, 99),
        "encode_max_ms": round(encode_sorted[-1], 2) if encode_sorted else 0.0,
        "upload_mbps": round((bytes_encoded * 8.0) / max(duration_s, 0.001) / 1_000_000.0, 3),
        "control_p50_ms": percentile(ctrl_sorted, 50),
        "control_p95_ms": percentile(ctrl_sorted, 95),
    }


async def benchmark_session_count(
    n_sessions: int,
    duration_s: float,
    fps: int,
    bitrate_kbps: int,
    hardware: str | None,
) -> dict[str, Any]:
    proc = psutil.Process(os.getpid())
    proc.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None)

    loop_lags_ms: list[float] = []
    loop_stalls_gt50ms = 0
    stop_at = time.perf_counter() + duration_s

    async def monitor_loop_lag():
        nonlocal loop_stalls_gt50ms
        interval = 0.02
        while time.perf_counter() < stop_at:
            t0 = time.perf_counter()
            await asyncio.sleep(interval)
            lag_ms = max(0.0, (time.perf_counter() - t0 - interval) * 1000.0)
            loop_lags_ms.append(lag_ms)
            if lag_ms > 50.0:
                loop_stalls_gt50ms += 1

    cpu_samples: list[float] = []
    ram_samples_mb: list[float] = []
    gpu_samples: list[dict[str, Any]] = []

    async def monitor_sys():
        while time.perf_counter() < stop_at:
            cpu_samples.append(psutil.cpu_percent(interval=None))
            ram_samples_mb.append(proc.memory_info().rss / (1024 * 1024))
            g = sample_nvidia_smi()
            if g:
                gpu_samples.append(g)
            await asyncio.sleep(1.0)

    session_tasks = [
        _run_simulated_session(i + 1, duration_s, fps, bitrate_kbps, hardware)
        for i in range(n_sessions)
    ]
    results = await asyncio.gather(*session_tasks, monitor_loop_lag(), monitor_sys())
    sess_results = results[:n_sessions]

    lag_sorted = sorted(loop_lags_ms)
    total_upload_mbps = round(sum(s["upload_mbps"] for s in sess_results), 3)
    avg_fps = round(statistics.mean(s["achieved_fps"] for s in sess_results), 2)
    worst_p95_encode = max(s["encode_p95_ms"] for s in sess_results)
    total_over_budget = sum(s["frames_over_budget"] for s in sess_results)

    return {
        "n_sessions": n_sessions,
        "duration_s": duration_s,
        "target_fps": fps,
        "avg_achieved_fps": avg_fps,
        "worst_encode_p95_ms": worst_p95_encode,
        "total_frames_over_budget": total_over_budget,
        "total_upload_mbps": total_upload_mbps,
        "upload_pct_of_600mbps": round(total_upload_mbps / 600.0 * 100.0, 2),
        "cpu_host_avg_pct": round(statistics.mean(cpu_samples), 2) if cpu_samples else 0.0,
        "cpu_host_peak_pct": max(cpu_samples) if cpu_samples else 0.0,
        "proc_ram_peak_mb": round(max(ram_samples_mb), 2) if ram_samples_mb else 0.0,
        "loop_lag_p50_ms": percentile(lag_sorted, 50),
        "loop_lag_p95_ms": percentile(lag_sorted, 95),
        "loop_lag_max_ms": round(lag_sorted[-1], 2) if lag_sorted else 0.0,
        "loop_stalls_gt50ms": loop_stalls_gt50ms,
        "gpu_sample_last": gpu_samples[-1] if gpu_samples else None,
        "sessions": sess_results,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Simulated PS5 Agent Capacity Benchmark")
    ap.add_argument("--max-sessions", type=int, default=2)
    ap.add_argument("--duration", type=float, default=5.0)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--bitrate-kbps", type=int, default=4000)
    ap.add_argument("--hardware", default=None, help="e.g. nvenc or None for libx264")
    args = ap.parse_args()

    try:
        assert_perf_opt_in()
        cfg = PerfConfig()
        if args.max_sessions <= 0 or args.max_sessions > cfg.max_agent_sessions_limit:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] max-sessions={args.max_sessions} excede o teto "
                f"({cfg.max_agent_sessions_limit})."
            )
        if args.duration <= 0 or args.duration > cfg.max_duration_s_limit:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] duration={args.duration}s excede o teto "
                f"({cfg.max_duration_s_limit}s)."
            )
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return 3

    levels = []
    try:
        for n in range(1, args.max_sessions + 1):
            res = asyncio.run(benchmark_session_count(n, args.duration, args.fps, args.bitrate_kbps, args.hardware))
            levels.append(res)
            print(
                f"[AGENT-SIM] sessions={n} avg_fps={res['avg_achieved_fps']}/{args.fps} "
                f"enc_p95={res['worst_encode_p95_ms']}ms over_budget={res['total_frames_over_budget']} "
                f"cpu_avg={res['cpu_host_avg_pct']}% ram={res['proc_ram_peak_mb']}MB "
                f"loop_p95={res['loop_lag_p95_ms']}ms ul={res['total_upload_mbps']}Mbps"
            )
    except KeyboardInterrupt:
        print("[INTERROMPIDO] Benchmark do agente encerrado com segurança.", file=sys.stderr)
        return 130

    report = {
        "simulated": True,
        "disclaimer": "Sessões simuladas com synthetic frames e aiortc loopback; NÃO comprova capacidade física de 6 PS5s.",
        "hardware_requested": args.hardware or "libx264-cpu",
        "levels": levels,
    }
    rep_dir = PERF_DIR / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)
    (rep_dir / "agent_capacity_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    labels = [f"{r['n_sessions']}s" for r in levels]
    write_bar_line_svg(
        rep_dir / "agent_fps.svg",
        f"Agente Simulado ({report['hardware_requested']}) - FPS Médio vs Sessões",
        labels,
        {"FPS Médio": [r["avg_achieved_fps"] for r in levels], "Meta FPS": [args.fps for _ in levels]},
        y_label="FPS",
    )
    write_bar_line_svg(
        rep_dir / "agent_encode_p95.svg",
        f"Agente Simulado ({report['hardware_requested']}) - Encode P95 & CPU",
        labels,
        {
            "Encode P95 (ms)": [r["worst_encode_p95_ms"] for r in levels],
            "CPU Host Avg (%)": [r["cpu_host_avg_pct"] for r in levels],
        },
        y_label="ms / %",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
