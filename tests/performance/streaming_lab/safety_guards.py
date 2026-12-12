"""Fail-closed QA safety guards for the Streaming Lab (Card #273)."""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Sequence

from helpers.safety import (
    SafetyError,
    _is_production_directory,
    assert_no_external_proxy,
    assert_no_real_credentials,
    assert_perf_opt_in,
)

ABSOLUTE_MAX_SESSIONS = 8
ABSOLUTE_MAX_DURATION_S = 60
ABSOLUTE_MAX_WARMUP_S = 15
ABSOLUTE_MAX_FPS = 60
ABSOLUTE_MIN_BITRATE_KBPS = 500
ABSOLUTE_MAX_BITRATE_KBPS = 25_000
DEFAULT_RAM_ABORT_PCT = 88.0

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
    return {
        "opt_in": True,
        "loopback_only": True,
        "physical_hardware": False,
        "sessions": sessions,
        "duration_s": duration_s,
        "warmup_s": warmup_s,
        "fps": fps,
        "bitrate_kbps": bitrate_kbps,
    }
