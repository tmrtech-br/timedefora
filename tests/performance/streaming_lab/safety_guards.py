"""Fail-closed QA safety guards for the Streaming Lab (Card #273)."""
from __future__ import annotations

import math
import os
import shutil
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import psutil

from helpers.safety import (
    SafetyError,
    _is_production_directory,
    assert_no_external_proxy,
    assert_no_real_credentials,
    assert_perf_opt_in,
)
from helpers.sys_monitor import sample_nvidia_smi

ABSOLUTE_MAX_SESSIONS = 8
ABSOLUTE_MAX_DURATION_S = 60
ABSOLUTE_MAX_WARMUP_S = 15
ABSOLUTE_MAX_FPS = 60
ABSOLUTE_MIN_BITRATE_KBPS = 500
ABSOLUTE_MAX_BITRATE_KBPS = 25_000
DEFAULT_RAM_ABORT_PCT = 88.0

DEFAULT_PRELOAD_MAX_GPU_UTIL_PCT = 50.0
ABSOLUTE_PRELOAD_MAX_GPU_UTIL_PCT = 80.0
DEFAULT_PRELOAD_MAX_CPU_PCT = 80.0
ABSOLUTE_PRELOAD_MAX_CPU_PCT = 85.0
DEFAULT_PRELOAD_MAX_RAM_PCT = 85.0
ABSOLUTE_PRELOAD_MAX_RAM_PCT = 90.0
ACTIVE_CONSOLE_PROCESS_NAMES = ("chiaki", "chiaki-ng", "consoleagent", "remoteplay")
ACTIVE_CONSOLE_CMDLINE_MARKERS = (
    "-m consoleagent",
    "consoleagent.server",
    "consoleagent.runtime",
    "consoleagent/__main__.py",
    "consoleagent\\__main__.py",
    "iniciar-agente",
)
ACTIVE_CONCURRENT_RUNNER_CMDLINE_MARKERS = (
    "-m streaming_lab",
    "streaming_lab.runner",
    "streaming_lab/__main__.py",
    "streaming_lab\\__main__.py",
    "streaming_lab/runner.py",
    "streaming_lab\\runner.py",
)

SUPPORTED_PROFILES: dict[str, tuple[int, int, int, int]] = {
    # profile_name: (width, height, fps, default_bitrate_kbps)
    "720p30": (1280, 720, 30, 4000),
    "720p60": (1280, 720, 60, 5000),
    "1080p60": (1920, 1080, 60, 8000),
}


def normalize_encoder_mode(mode: str | None) -> str:
    """Normalize encoder mode to 'libx264' or 'nvenc' (fail-closed on unknown values)."""
    if mode is None:
        return "libx264"
    val = str(mode).strip().lower()
    if val in ("", "cpu", "software", "libx264", "x264"):
        return "libx264"
    if val in ("nvenc", "h264_nvenc", "gpu", "nvidia"):
        return "nvenc"
    raise SafetyError(
        f"[BLOQUEADO POR SEGURANÇA] Encoder inválido: {mode!r}. Valores aceitos: 'libx264' ou 'nvenc'."
    )


def assert_loopback_ice_only(ice_servers: Sequence[Any] | None) -> None:
    """Block any external STUN/TURN server; QA Streaming Lab must stay strictly in local loopback."""
    if ice_servers:
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Servidores ICE/STUN/TURN externos são proibidos no QA Streaming Lab. "
            "Use RTCConfiguration(iceServers=[]) em loopback local isolado."
        )


def assert_no_physical_hardware_target(
    *,
    use_physical_ps5: bool = False,
    use_hdmi_capture: bool = False,
    client_network_target: str | None = None,
) -> None:
    """Block execution against physical PS5, HDMI testbench, or client networks (fail-closed)."""
    if use_physical_ps5 or use_hdmi_capture:
        raise SafetyError(
            "[BLOQUEADO - aguarda hardware autorizado] Cenários de PS5 físico / bancada HDMI "
            "não podem ser executados sem autorização expressa do owner."
        )
    if client_network_target:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Alvo de rede externa/cliente proibido ({client_network_target!r}). "
            "Apenas loopback local isolado é permitido."
        )


def assert_not_in_production_tree(cwd: str | Path | None = None) -> None:
    """Block execution if running inside production directory E:\\LocadoraOnline\\locaplay."""
    target = str(Path(cwd).resolve()) if cwd is not None else str(Path.cwd().resolve())
    if _is_production_directory(target):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Diretório de produção detectado ({target}). "
            "Execute somente em worktree isolada de QA."
        )


def assert_valid_lab_params(
    *,
    sessions: int,
    duration_s: float,
    warmup_s: float,
    fps: int,
    bitrate_kbps: int,
    loss_pct: float = 0.0,
    jitter_ms: float = 0.0,
    added_rtt_ms: float = 0.0,
    bandwidth_kbps: float | None = None,
    max_sessions_env: int | None = None,
) -> None:
    """Validate all Streaming Lab parameters fail-closed against absolute and configured ceilings."""
    if isinstance(sessions, bool) or not isinstance(sessions, int) or sessions <= 0:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Número de sessões inválido: {sessions!r}.")
    if sessions > ABSOLUTE_MAX_SESSIONS:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Sessões ({sessions}) excede teto absoluto ({ABSOLUTE_MAX_SESSIONS})."
        )
    if max_sessions_env is not None and sessions > max_sessions_env:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Sessões ({sessions}) excede teto configurado ({max_sessions_env})."
        )

    for name, val, cap, allow_zero in (
        ("duration_s", duration_s, ABSOLUTE_MAX_DURATION_S, False),
        ("warmup_s", warmup_s, ABSOLUTE_MAX_WARMUP_S, True),
        ("loss_pct", loss_pct, 50.0, True),
        ("jitter_ms", jitter_ms, 500.0, True),
        ("added_rtt_ms", added_rtt_ms, 2000.0, True),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Parâmetro {name} inválido: {val!r}.")
        fval = float(val)
        if fval < 0.0 or (not allow_zero and fval <= 0.0):
            raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Parâmetro {name} deve ser positivo: {val!r}.")
        if fval > cap:
            raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Parâmetro {name}={val} excede limite ({cap}).")

    if isinstance(fps, bool) or not isinstance(fps, int) or fps <= 0 or fps > ABSOLUTE_MAX_FPS:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] FPS inválido: {fps!r} (permitido 1..{ABSOLUTE_MAX_FPS})."
        )
    if (
        isinstance(bitrate_kbps, bool)
        or not isinstance(bitrate_kbps, int)
        or bitrate_kbps < ABSOLUTE_MIN_BITRATE_KBPS
        or bitrate_kbps > ABSOLUTE_MAX_BITRATE_KBPS
    ):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Bitrate inválido: {bitrate_kbps!r} kbps "
            f"(permitido {ABSOLUTE_MIN_BITRATE_KBPS}..{ABSOLUTE_MAX_BITRATE_KBPS})."
        )
    if bandwidth_kbps is not None:
        if (
            isinstance(bandwidth_kbps, bool)
            or not isinstance(bandwidth_kbps, (int, float))
            or not math.isfinite(float(bandwidth_kbps))
            or float(bandwidth_kbps) <= 0.0
        ):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] bandwidth_kbps inválido: {bandwidth_kbps!r}."
            )


def _validate_preload_ceiling(name: str, val: float, absolute_cap: float) -> float:
    if (
        isinstance(val, bool)
        or not isinstance(val, (int, float))
        or not math.isfinite(float(val))
        or float(val) <= 0.0
        or float(val) > absolute_cap
    ):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Limite pré-execução {name} inválido: {val!r} "
            f"(permitido: >0..{absolute_cap}%)."
        )
    return float(val)


def _collect_self_and_ancestor_pids(
    self_pid: int,
    proc_infos: Sequence[dict[str, Any]],
    *,
    use_os_tree: bool,
    explicit_ancestors: Iterable[int] | None = None,
) -> set[int]:
    """Return {self_pid} union its ancestors in the process tree (no cmdline substring exclusion)."""
    excluded: set[int] = {self_pid}
    if explicit_ancestors is not None:
        for apid in explicit_ancestors:
            if isinstance(apid, int) and not isinstance(apid, bool) and apid > 0:
                excluded.add(apid)
        return excluded

    if use_os_tree:
        try:
            cur_proc: psutil.Process | None = psutil.Process(self_pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            cur_proc = None
        depth = 0
        while cur_proc is not None and depth < 64:
            depth += 1
            try:
                parent_proc = cur_proc.parent()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                break
            if parent_proc is None or parent_proc.pid in excluded:
                break
            excluded.add(parent_proc.pid)
            cur_proc = parent_proc
        return excluded

    ppid_by_pid: dict[int, int] = {}
    for info in proc_infos:
        p = info.get("pid")
        pp = info.get("ppid")
        if (
            isinstance(p, int)
            and not isinstance(p, bool)
            and isinstance(pp, int)
            and not isinstance(pp, bool)
            and pp > 0
            and pp != p
        ):
            ppid_by_pid[p] = pp

    cur = self_pid
    depth = 0
    while cur in ppid_by_pid and depth < 64:
        depth += 1
        parent_pid = ppid_by_pid[cur]
        if parent_pid in excluded:
            break
        excluded.add(parent_pid)
        cur = parent_pid
    return excluded


def assert_host_ready_for_streaming_lab(
    *,
    max_gpu_util_pct: float = DEFAULT_PRELOAD_MAX_GPU_UTIL_PCT,
    max_cpu_pct: float = DEFAULT_PRELOAD_MAX_CPU_PCT,
    max_ram_pct: float = DEFAULT_PRELOAD_MAX_RAM_PCT,
    gpu_sampler: Callable[[], dict[str, Any] | None] | None = None,
    nvidia_smi_available: Callable[[], bool] | None = None,
    cpu_sampler: Callable[[], float] | None = None,
    ram_sampler: Callable[[], float] | None = None,
    process_iter: Callable[[], Iterable[Any]] | None = None,
    current_pid: int | None = None,
    ancestor_pids: Iterable[int] | None = None,
) -> dict[str, Any]:
    """Fail-closed pre-run host guard: blocks active NVENC, high GPU/CPU/RAM, or active ConsoleAgent/Chiaki."""
    gpu_cap = _validate_preload_ceiling("max_gpu_util_pct", max_gpu_util_pct, ABSOLUTE_PRELOAD_MAX_GPU_UTIL_PCT)
    cpu_cap = _validate_preload_ceiling("max_cpu_pct", max_cpu_pct, ABSOLUTE_PRELOAD_MAX_CPU_PCT)
    ram_cap = _validate_preload_ceiling("max_ram_pct", max_ram_pct, ABSOLUTE_PRELOAD_MAX_RAM_PCT)

    try:
        raw_cpu = cpu_sampler() if cpu_sampler is not None else psutil.cpu_percent(interval=0.2)
        if isinstance(raw_cpu, bool):
            raise ValueError(f"bool inválido para CPU: {raw_cpu!r}")
        cpu_pct = float(raw_cpu)
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao medir CPU do host antes da execução (fail-closed): "
            f"{type(exc).__name__}."
        ) from exc
    if not math.isfinite(cpu_pct) or cpu_pct < 0.0:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Leitura inválida de CPU do host antes da execução: {cpu_pct!r}."
        )
    if cpu_pct >= cpu_cap:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Pressão de CPU do host alta antes da execução "
            f"({cpu_pct:.1f}% >= {cpu_cap:.1f}%). Aborte para proteger jogadores."
        )

    try:
        raw_ram = ram_sampler() if ram_sampler is not None else float(psutil.virtual_memory().percent)
        if isinstance(raw_ram, bool):
            raise ValueError(f"bool inválido para RAM: {raw_ram!r}")
        ram_pct = float(raw_ram)
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao medir RAM do host antes da execução (fail-closed): "
            f"{type(exc).__name__}."
        ) from exc
    if not math.isfinite(ram_pct) or ram_pct < 0.0:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Leitura inválida de RAM do host antes da execução: {ram_pct!r}."
        )
    if ram_pct >= ram_cap:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Pressão de RAM do host alta antes da execução "
            f"({ram_pct:.1f}% >= {ram_cap:.1f}%). Aborte para proteger jogadores."
        )

    try:
        has_nvidia_smi = (
            bool(nvidia_smi_available())
            if nvidia_smi_available is not None
            else (shutil.which("nvidia-smi") is not None)
        )
        gpu_snapshot = gpu_sampler() if gpu_sampler is not None else sample_nvidia_smi()
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao consultar GPU/NVENC antes da execução (fail-closed): "
            f"{type(exc).__name__}."
        ) from exc

    nvenc_sessions_val = 0
    gpu_util_val: float | None = None
    if gpu_snapshot is None:
        if has_nvidia_smi:
            raise SafetyError(
                "[BLOQUEADO POR SEGURANÇA] nvidia-smi detectado mas falhou/retornou vazio ao verificar "
                "GPU e sessões NVENC ativas antes da execução (fail-closed)."
            )
    elif isinstance(gpu_snapshot, dict):
        raw_nv = gpu_snapshot.get("nvenc_sessions")
        if raw_nv is None or isinstance(raw_nv, bool):
            raise SafetyError(
                "[BLOQUEADO POR SEGURANÇA] Telemetria nvidia-smi não informou 'nvenc_sessions' "
                "antes da execução (fail-closed)."
            )
        try:
            nvenc_sessions_val = int(raw_nv)
        except (TypeError, ValueError) as exc:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Valor inválido de nvenc_sessions: {raw_nv!r}."
            ) from exc
        if nvenc_sessions_val < 0:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Valor negativo de nvenc_sessions: {nvenc_sessions_val}."
            )
        if nvenc_sessions_val > 0:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Sessão NVENC ativa detectada no host "
                f"(nvenc_sessions={nvenc_sessions_val}). Aborte para proteger jogadores em andamento."
            )

        raw_gpu_util = gpu_snapshot.get("gpu_util_pct")
        if raw_gpu_util is None or isinstance(raw_gpu_util, bool):
            raise SafetyError(
                "[BLOQUEADO POR SEGURANÇA] Telemetria nvidia-smi não informou 'gpu_util_pct' "
                "antes da execução (fail-closed)."
            )
        try:
            gpu_util_val = float(raw_gpu_util)
        except (TypeError, ValueError) as exc:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Valor inválido de gpu_util_pct: {raw_gpu_util!r}."
            ) from exc
        if not math.isfinite(gpu_util_val) or gpu_util_val < 0.0:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Leitura inválida de gpu_util_pct: {gpu_util_val!r}."
            )
        if gpu_util_val >= gpu_cap:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Utilização de GPU acima do teto antes da execução "
                f"(gpu_util_pct={gpu_util_val:.1f}% >= {gpu_cap:.1f}%). Aborte para proteger jogadores."
            )
    else:
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Resposta inválida de telemetria GPU antes da execução (fail-closed)."
        )

    self_pid = os.getpid() if current_pid is None else current_pid
    if isinstance(self_pid, bool) or not isinstance(self_pid, int) or self_pid <= 0:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] PID atual inválido ao inspecionar processos do host: {self_pid!r}."
        )
    try:
        raw_procs = (
            process_iter()
            if process_iter is not None
            else psutil.process_iter(["pid", "ppid", "name", "cmdline"])
        )
        proc_infos: list[dict[str, Any]] = []
        for proc in raw_procs:
            try:
                info = proc if isinstance(proc, dict) else proc.info
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
            if isinstance(info, dict):
                proc_infos.append(info)

        excluded_pids = _collect_self_and_ancestor_pids(
            self_pid,
            proc_infos,
            use_os_tree=(process_iter is None),
            explicit_ancestors=ancestor_pids,
        )

        for info in proc_infos:
            pid = info.get("pid")
            if isinstance(pid, int) and not isinstance(pid, bool) and pid in excluded_pids:
                continue
            raw_name = str(info.get("name") or "").strip()
            stem = raw_name.lower()
            if stem.endswith(".exe"):
                stem = stem[:-4]
            raw_cmd = info.get("cmdline")
            if isinstance(raw_cmd, (list, tuple)):
                cmdline_str = " ".join(str(part) for part in raw_cmd).lower()
            elif isinstance(raw_cmd, str):
                cmdline_str = " ".join(raw_cmd.split()).lower()
            else:
                cmdline_str = ""
            is_name_match = stem in ACTIVE_CONSOLE_PROCESS_NAMES
            if is_name_match or any(marker in cmdline_str for marker in ACTIVE_CONSOLE_CMDLINE_MARKERS):
                raise SafetyError(
                    f"[BLOQUEADO POR SEGURANÇA] Processo ativo de ConsoleAgent/Chiaki detectado no host "
                    f"(pid={pid}, name={raw_name!r}). Aborte para proteger jogadores."
                )
            if any(marker in cmdline_str for marker in ACTIVE_CONCURRENT_RUNNER_CMDLINE_MARKERS):
                raise SafetyError(
                    f"[BLOQUEADO POR SEGURANÇA] Outro runner concorrente do Streaming Lab detectado no host "
                    f"(pid={pid}, name={raw_name!r}). Aborte para evitar contenda de recursos."
                )
    except SafetyError:
        raise
    except Exception as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao inspecionar processos ConsoleAgent/Chiaki ativos "
            f"(fail-closed): {type(exc).__name__}."
        ) from exc

    return {
        "cpu_pct": round(cpu_pct, 2),
        "ram_pct": round(ram_pct, 2),
        "gpu_util_pct": round(gpu_util_val, 2) if gpu_util_val is not None else None,
        "nvenc_sessions": nvenc_sessions_val,
        "max_cpu_pct": cpu_cap,
        "max_ram_pct": ram_cap,
        "max_gpu_util_pct": gpu_cap,
        "nvidia_smi_checked": bool(gpu_snapshot is not None),
        "active_console_processes": [],
    }


def assert_streaming_lab_safe(
    *,
    sessions: int,
    duration_s: float,
    warmup_s: float,
    fps: int,
    bitrate_kbps: int,
    ice_servers: Sequence[Any] | None = None,
    use_physical_ps5: bool = False,
    use_hdmi_capture: bool = False,
    client_network_target: str | None = None,
    loss_pct: float = 0.0,
    jitter_ms: float = 0.0,
    added_rtt_ms: float = 0.0,
    bandwidth_kbps: float | None = None,
    cwd: str | Path | None = None,
    max_gpu_util_pct: float = DEFAULT_PRELOAD_MAX_GPU_UTIL_PCT,
    max_cpu_pct: float = DEFAULT_PRELOAD_MAX_CPU_PCT,
    max_ram_pct: float = DEFAULT_PRELOAD_MAX_RAM_PCT,
) -> dict[str, Any]:
    """Run complete fail-closed safety gate before starting any real loopback streaming run."""
    assert_perf_opt_in()
    assert_not_in_production_tree(cwd=cwd)
    assert_no_external_proxy()
    assert_no_real_credentials()
    assert_loopback_ice_only(ice_servers)
    assert_no_physical_hardware_target(
        use_physical_ps5=use_physical_ps5,
        use_hdmi_capture=use_hdmi_capture,
        client_network_target=client_network_target,
    )

    max_sessions_env = None
    raw_cap = os.getenv("PERF_STREAMING_LAB_MAX_SESSIONS") or os.getenv("PERF_AGENT_MAX_SESSIONS")
    if raw_cap is not None and raw_cap.strip() != "":
        try:
            max_sessions_env = int(raw_cap.strip())
        except ValueError as exc:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] PERF_STREAMING_LAB_MAX_SESSIONS inválido: {raw_cap!r}"
            ) from exc

    assert_valid_lab_params(
        sessions=sessions,
        duration_s=duration_s,
        warmup_s=warmup_s,
        fps=fps,
        bitrate_kbps=bitrate_kbps,
        loss_pct=loss_pct,
        jitter_ms=jitter_ms,
        added_rtt_ms=added_rtt_ms,
        bandwidth_kbps=bandwidth_kbps,
        max_sessions_env=max_sessions_env,
    )
    host_guard = assert_host_ready_for_streaming_lab(
        max_gpu_util_pct=max_gpu_util_pct,
        max_cpu_pct=max_cpu_pct,
        max_ram_pct=max_ram_pct,
    )
    return {
        "opt_in": True,
        "loopback_only": True,
        "physical_hardware": False,
        "sessions": sessions,
        "duration_s": duration_s,
        "warmup_s": warmup_s,
        "fps": fps,
        "bitrate_kbps": bitrate_kbps,
        "host_guard": host_guard,
    }
