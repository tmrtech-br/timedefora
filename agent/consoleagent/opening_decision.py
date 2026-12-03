"""Decisão pura de identidade/contexto para a etapa 5 (ainda sem consumidores).

Os adaptadores devem fornecer tempos de um MESMO relógio monotônico e geração
local, nunca timestamps de parede/da Sony. Tela refere-se ao Remote Play vinculado
ao aparelho; PSN continua evidência da conta e não identifica console físico.
Não envia comandos, não autoriza BOOT e não implementa recuperação/retomada.
"""
from __future__ import annotations

import ipaddress
import math
from dataclasses import dataclass

from .discovery import ConsoleInfo, matches_identity
from .identity import device_id, IdentityError
from .presence import normalize_title


@dataclass(frozen=True)
class Expected:
    address: str
    host_id: str
    platform: str
    title_id: str
    generation: int
    started_at: float


@dataclass(frozen=True)
class Observation:
    source: str                  # ddp | psn | screen
    result: str                  # ok | absent | timeout | invalid | unavailable
    requested_at: float
    received_at: float
    generation: int
    platform: str = ''
    title_id: str = ''
    address: str = ''
    host_id: str = ''
    status_code: str = ''
    context: str = ''
    frame_at: float | None = None


@dataclass(frozen=True)
class Sample:
    ddp: Observation
    screen: Observation


@dataclass(frozen=True)
class Decision:
    state: str                  # confirmed | blocked | inconclusive
    reason: str                 # código fixo, sem payload/identificadores pessoais

    @property
    def reuse_running(self) -> bool:
        return self.state == 'confirmed'


_SAFE = frozenset({'gameplay', 'loading', 'cutscene'})
_UNSAFE = frozenset({'menu', 'central', 'store', 'profiles', 'personal_overlay',
                     'wrong_profile', 'crash', 'error', 'license', 'closed'})


def _number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _timed(o: Observation, source: str, expected: Expected, now: float, ttl: float) -> bool:
    return (o.source == source and type(o.generation) is int and o.generation == expected.generation
            and _number(o.requested_at) and _number(o.received_at)
            and expected.started_at <= o.requested_at <= o.received_at <= now
            # A recepção tardia não renova uma solicitação antiga.
            and now - o.requested_at <= ttl)


def _physical(o: Observation, expected: Expected) -> Decision | None:
    if not o.address or not o.host_id or not o.platform:
        return Decision('inconclusive', 'identity_missing')
    info = ConsoleInfo(o.address, '', o.status_code, host_id=o.host_id, host_type=o.platform)
    if not matches_identity(info, expected.address, expected.host_id, expected.platform):
        return Decision('blocked', 'identity_mismatch')
    return None


def _sample(sample: Sample, expected: Expected, now: float) -> Decision | None:
    ddp, screen = sample.ddp, sample.screen
    # Perigo visual positivo prevalece mesmo se o sinal DDP estiver ausente.
    if (_timed(screen, 'screen', expected, now, 1.5) and screen.result == 'ok'
            and _number(screen.frame_at) and screen.requested_at <= screen.frame_at <= screen.received_at
            and screen.context in _UNSAFE):
        return Decision('blocked', 'unsafe_context')
    for observation, source, ttl in ((ddp, 'ddp', 3.0), (screen, 'screen', 1.5)):
        if not _timed(observation, source, expected, now, ttl):
            return Decision('inconclusive', source + '_stale_or_invalid')
        if observation.result != 'ok':
            return Decision('inconclusive', source + '_unavailable')
        identity = _physical(observation, expected)
        if identity:
            return identity
    if ddp.status_code != '200':
        return Decision('inconclusive', 'ddp_not_running')
    title = normalize_title(ddp.title_id) if isinstance(ddp.title_id, str) else ''
    if not title:
        return Decision('inconclusive', 'ddp_title_missing')
    if title != normalize_title(expected.title_id):
        return Decision('blocked', 'ddp_title_mismatch')
    if (not _number(screen.frame_at) or not screen.requested_at <= screen.frame_at <= screen.received_at
            or now - screen.frame_at > 1.5):
        return Decision('inconclusive', 'frame_stale_or_invalid')
    if screen.context not in _SAFE:
        return Decision('inconclusive', 'context_unknown')
    return None


def decide(expected: Expected, current: Sample, *, now: float, authorized: bool,
           profile_valid: bool, command_pending: bool, previous: Sample | None = None,
           psn: Observation | None = None, allow_ps4_without_psn: bool = False) -> Decision:
    """Exige dois pares distintos/coerentes em até 2 s; ausência nunca é fechamento.

    A confirmação só vale para este snapshot. Não restaura gates nem substitui
    fencing/lease no consumidor. A etapa 5 cuidará de polling, latch e degradação;
    aqui qualquer perda/unknown impede confirmar. PSN opcional somente por política
    PS4 LAN explícita; divergência fresca sempre bloqueia, sem escolher o favorável.
    """
    if authorized is not True or profile_valid is not True or command_pending is not False:
        return Decision('blocked', 'authority_or_pending')
    try:
        address = ipaddress.IPv4Address(expected.address)
        device_id(expected.host_id)
        valid = (not address.is_multicast and not address.is_unspecified and str(address) != '255.255.255.255'
                 and expected.platform in {'PS4', 'PS5'} and isinstance(expected.title_id, str)
                 and bool(normalize_title(expected.title_id)) and type(expected.generation) is int
                 and expected.generation >= 0 and _number(expected.started_at))
    except (ValueError, IdentityError):
        valid = False
    if not valid:
        return Decision('inconclusive', 'expected_invalid')
    if not _number(now) or now < expected.started_at:
        return Decision('inconclusive', 'clock_invalid')
    problem = _sample(current, expected, now)
    if problem:
        return problem
    optional_psn = expected.platform == 'PS4' and allow_ps4_without_psn is True
    if psn is None:
        if not optional_psn:
            return Decision('inconclusive', 'psn_missing')
    else:
        if not _timed(psn, 'psn', expected, now, 5.0):
            return Decision('inconclusive', 'psn_stale_or_invalid')
        if psn.result in {'unavailable', 'timeout', 'absent'}:
            if not optional_psn:
                return Decision('inconclusive', 'psn_unavailable')
        elif psn.result != 'ok':
            return Decision('inconclusive', 'psn_invalid')
        else:
            title = normalize_title(psn.title_id) if isinstance(psn.title_id, str) else ''
            if not title or not psn.platform:
                return Decision('inconclusive', 'psn_title_or_platform_missing')
            if psn.platform != expected.platform or title != normalize_title(expected.title_id):
                return Decision('blocked', 'psn_divergent')
    if previous is None:
        return Decision('inconclusive', 'second_sample_required')
    # A amostra anterior também precisa pertencer à operação e ao contexto seguro.
    problem = _sample(previous, expected, now)
    if problem:
        return problem
    if not (0 < current.ddp.requested_at - previous.ddp.requested_at <= 2.0
            and previous.ddp.received_at < current.ddp.received_at
            and 0 < current.screen.frame_at - previous.screen.frame_at <= 2.0
            and previous.screen.requested_at < current.screen.requested_at
            and previous.screen.received_at < current.screen.received_at):
        return Decision('inconclusive', 'samples_not_distinct_or_coherent')
    return Decision('confirmed', 'physical_title_and_safe_context')
