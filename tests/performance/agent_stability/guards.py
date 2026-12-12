"""Fail-closed safety and authorization guards for 5-session PS5 ConsoleAgent stability QA (Card #274)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from helpers.agent_bench import (
    DEFAULT_PRELOAD_MAX_CPU_PCT,
    DEFAULT_PRELOAD_MAX_RAM_PCT,
    assert_host_ready_for_benchmark,
)
from helpers.safety import SafetyError, _is_production_directory, assert_perf_opt_in

STABILITY_LONG_STAGES: dict[str, int] = {
    "30m": 30 * 60,
    "2h": 2 * 60 * 60,
    "4h": 4 * 60 * 60,
}
SHORT_WINDOW_MAX_SECONDS = 120
DEFAULT_TARGET_SESSIONS = 5
ABSOLUTE_MAX_STABILITY_SESSIONS = 6
DEFAULT_MAX_ROTATION_CYCLES = 20
ABSOLUTE_MAX_ROTATION_CYCLES = 100

LONG_STAGE_AUTH_ENV = "PERF_STABILITY_LONG_AUTH"
PHYSICAL_BENCH_AUTH_ENV = "PERF_STABILITY_PHYSICAL_BENCH_AUTH"
BLOCKED_LONG_STAGE_STATUS = "BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA"
ROTATION_PASS_QUALIFIER = "3 ciclos sinteticos em loopback, sem PS5 fisico"
_PID_PATTERN = re.compile(r"\bpid=\d+\b", re.IGNORECASE)


def format_rotation_pass_qualifier(cycles: int = 3) -> str:
    """Return explicit scope qualifier for synthetic loopback rotation PASSOU/PASSED labels."""
    if cycles == 3:
        return ROTATION_PASS_QUALIFIER
    return f"{cycles} ciclos sinteticos em loopback, sem PS5 fisico"


def sanitize_host_guard_reason(reason: str | None) -> str | None:
    """Anonymize host-specific numeric PIDs (e.g. pid=16064) before logging or persisting reports."""
    if reason is None:
        return None
    return _PID_PATTERN.sub("pid=<anonimizado>", reason)

STABILITY_QA_DISCLAIMER = (
    "Validação automatizada de QA isolado (offline/unitário e, quando o host estiver livre, "
    "loopback local aiortc sem STUN externo). NÃO substitui nem aprova bancada física de 5 consoles PS5 "
    "reais nem janelas prolongadas de 30min, 2h e 4h, que permanecem BLOQUEADAS até autorização e hardware."
)


def assert_stability_opt_in(env: Mapping[str, str] | None = None) -> None:
    """Block load/loopback stability execution unless PERF_QA_OPT_IN=1 and outside production tree."""
    cwd = str(Path.cwd().resolve())
    here = str(Path(__file__).resolve())
    if _is_production_directory(cwd) or _is_production_directory(here):
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Execução de estabilidade proibida dentro do diretório de produção."
        )
    if env is None:
        assert_perf_opt_in()
        return
    raw = env.get("PERF_QA_OPT_IN")
    if raw is None or raw.strip() != "1":
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Execução de estabilidade bloqueada por padrão. "
            "Defina PERF_QA_OPT_IN=1 explicitamente para autorizar QA em ambiente local isolado."
        )


def normalize_stage_name(stage: str) -> str:
    raw = str(stage or "").strip().lower()
    aliases = {
        "30min": "30m",
        "30m": "30m",
        "2h": "2h",
        "120m": "2h",
        "120min": "2h",
        "4h": "4h",
        "240m": "4h",
        "240min": "4h",
        "short": "short",
        "offline": "offline",
        "loopback": "loopback",
        "physical_5ps5": "physical_5ps5",
    }
    if raw not in aliases:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Etapa de estabilidade desconhecida: {stage!r}."
        )
    return aliases[raw]


def assert_long_stage_authorized(
    stage: str,
    *,
    duration_s: float | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Fail-closed authorization gate for long stability windows (30m/2h/4h) and physical 5-PS5 bench.

    Rules:
    - Any stage in {'30m', '2h', '4h'} or duration_s > 120s requires BOTH:
      1) PERF_QA_OPT_IN=1
      2) PERF_STABILITY_LONG_AUTH set to '1', 'all', or the exact stage name (e.g., '30m').
    - 'physical_5ps5' additionally requires PERF_STABILITY_PHYSICAL_BENCH_AUTH=1.
    - Missing/false/empty values ALWAYS fail closed with SafetyError.
    """
    source = os.environ if env is None else env
    norm = normalize_stage_name(stage)

    if duration_s is not None:
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or duration_s <= 0:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Duração inválida para etapa {norm!r}: {duration_s!r}."
            )

    requires_long_gate = norm in STABILITY_LONG_STAGES or norm == "physical_5ps5" or (
        duration_s is not None and float(duration_s) > SHORT_WINDOW_MAX_SECONDS
    )

    if not requires_long_gate:
        return {
            "stage": norm,
            "authorized": True,
            "long_gate_required": False,
            "duration_s": duration_s,
        }

    assert_stability_opt_in(source)

    raw_auth = (source.get(LONG_STAGE_AUTH_ENV) or "").strip().lower()
    allowed_tokens = {"1", "all"}
    if norm in STABILITY_LONG_STAGES:
        allowed_tokens.add(norm)
        if norm == "30m":
            allowed_tokens.add("30min")
    elif norm == "physical_5ps5":
        allowed_tokens.add("physical_5ps5")

    if raw_auth not in allowed_tokens:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Etapa prolongada '{norm}' ({BLOCKED_LONG_STAGE_STATUS}). "
            f"Defina {LONG_STAGE_AUTH_ENV}={norm if norm in STABILITY_LONG_STAGES else '1'} "
            "somente com janela dedicada e autorização expressa do owner."
        )

    if norm == "physical_5ps5":
        hw_auth = (source.get(PHYSICAL_BENCH_AUTH_ENV) or "").strip()
        if hw_auth != "1":
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Bancada física de 5 PS5 ({BLOCKED_LONG_STAGE_STATUS}). "
                f"Defina {PHYSICAL_BENCH_AUTH_ENV}=1 somente com 5 consoles PS5 físicos e autorização do owner."
            )

    expected_duration = STABILITY_LONG_STAGES.get(norm, duration_s)
    return {
        "stage": norm,
        "authorized": True,
        "long_gate_required": True,
        "auth_token_matched": raw_auth,
        "duration_s": expected_duration,
    }


def check_host_readiness_for_stability(
    *,
    raise_on_blocked: bool = False,
    max_cpu_pct: float = DEFAULT_PRELOAD_MAX_CPU_PCT,
    max_ram_pct: float = DEFAULT_PRELOAD_MAX_RAM_PCT,
    cpu_sampler: Callable[[], float] | None = None,
    ram_sampler: Callable[[], float] | None = None,
    gpu_sampler: Callable[[], dict[str, Any] | None] | None = None,
    nvidia_smi_available: Callable[[], bool] | None = None,
    process_iter: Callable[[], Iterable[Any]] | None = None,
    current_pid: int | None = None,
) -> dict[str, Any]:
    """Delegate host readiness to helpers.agent_bench.assert_host_ready_for_benchmark (fail-closed)."""
    try:
        snap = assert_host_ready_for_benchmark(
            max_cpu_pct=max_cpu_pct,
            max_ram_pct=max_ram_pct,
            cpu_sampler=cpu_sampler,
            ram_sampler=ram_sampler,
            gpu_sampler=gpu_sampler,
            nvidia_smi_available=nvidia_smi_available,
            process_iter=process_iter,
            current_pid=current_pid,
        )
        return {"ready": True, "status": "READY", "reason": None, "snapshot": snap}
    except SafetyError as exc:
        sanitized = sanitize_host_guard_reason(str(exc)) or str(exc)
        if raise_on_blocked:
            raise SafetyError(sanitized) from exc
        return {
            "ready": False,
            "status": "BLOCKED",
            "reason": sanitized,
            "snapshot": None,
        }


def build_blocked_long_stages_matrix() -> list[dict[str, Any]]:
    """Canonical declaration of long-duration and physical hardware stages (never approved by mock)."""
    return [
        {
            "stage": "30min",
            "duration_s": STABILITY_LONG_STAGES["30m"],
            "sessions": 5,
            "status": BLOCKED_LONG_STAGE_STATUS,
            "approved": False,
            "mock_approved": False,
            "required_gate": f"PERF_QA_OPT_IN=1 + {LONG_STAGE_AUTH_ENV}=30m (ou 1) + host livre sem ConsoleAgent",
            "reason": (
                "Janela contínua de 30 minutos com 5 sessões reais/dedicadas não autorizada neste ciclo "
                "e bloqueada enquanto o guarda fail-closed detectar processo compatível com ConsoleAgent no host (inferência por nome/cmdline)."
            ),
        },
        {
            "stage": "2h",
            "duration_s": STABILITY_LONG_STAGES["2h"],
            "sessions": 5,
            "status": BLOCKED_LONG_STAGE_STATUS,
            "approved": False,
            "mock_approved": False,
            "required_gate": f"PERF_QA_OPT_IN=1 + {LONG_STAGE_AUTH_ENV}=2h (ou 1) + host livre sem ConsoleAgent",
            "reason": (
                "Janela prolongada de 2 horas para detecção de drift lento de RAM/VRAM/handles/FDs "
                "pendente de janela dedicada autorizada pelo owner."
            ),
        },
        {
            "stage": "4h",
            "duration_s": STABILITY_LONG_STAGES["4h"],
            "sessions": 5,
            "status": BLOCKED_LONG_STAGE_STATUS,
            "approved": False,
            "mock_approved": False,
            "required_gate": f"PERF_QA_OPT_IN=1 + {LONG_STAGE_AUTH_ENV}=4h (ou 1) + host livre sem ConsoleAgent",
            "reason": (
                "Janela de resistência estendida de 4 horas pendente de janela dedicada e autorização do owner."
            ),
        },
        {
            "stage": "bancada_fisica_5_ps5",
            "duration_s": None,
            "sessions": 5,
            "status": BLOCKED_LONG_STAGE_STATUS,
            "approved": False,
            "mock_approved": False,
            "required_gate": (
                f"PERF_QA_OPT_IN=1 + {LONG_STAGE_AUTH_ENV}=1 + {PHYSICAL_BENCH_AUTH_ENV}=1 + "
                "5 consoles PS5 físicos em bancada autorizada pelo owner"
            ),
            "reason": (
                "Proibido usar rede de clientes ou hardware físico sem autorização expressa; "
                "testes offline/loopback nunca substituem nem aprovam validação física de 5 PS5."
            ),
        },
    ]
