"""Orçamento local opt-in (#268), sem descoberta de capacidade física.

API #269/#271: ResourceBudget.admit() devolve Lease exclusiva por peer;
Lease.software() reserva fallback ANTES de abrir libx264; release() somente
depois de comprovar encerramento de transporte E encoder. pressure() recebe
frações medidas de CPU/GPU/RAM do host (não estimativas por jogador).
quality_signal() sugere UMA lease por vez, em rodízio; #271 aplica a qualidade.
snapshot() expõe decisão/custos sem identificadores de console ou jogador.

Unidades explícitas da política: CPU em unidades calibradas, encoder em slots,
memória em MiB e filas em slots reservados (incluídos na estimativa de memória).
Não são percentuais inferidos do PS5. Uma instância por processo/host; múltiplos
processos precisam de arbitragem externa. Nenhum limite padrão de hardware.
"""
from dataclasses import asdict, dataclass
import math
import threading
import time
from collections import Counter


class ResourceDenied(RuntimeError):
    """Falha fechada: não altera peers existentes nem reservas comerciais."""


@dataclass(frozen=True)
class Resources:
    cpu: float
    encoder: float
    memory: float
    queues: float

    def __post_init__(self):
        for value in asdict(self).values():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError('Recursos devem ser finitos e não negativos.')

    def plus(self, other):
        return Resources(*(a + b for a, b in zip(asdict(self).values(), asdict(other).values())))

    def fits(self, total):
        return all(a <= b for a, b in zip(asdict(self).values(), asdict(total).values()))


@dataclass(frozen=True)
class BudgetPolicy:
    total: Resources
    per_session: Resources
    software_extra: Resources
    software_limit: int
    max_sessions: int
    max_inflight: int
    extra_sessions_approved: bool = False
    pressure_limit: float = .8
    sample_max_age: float = 30.0

    def __post_init__(self):
        if any(not isinstance(x, Resources) for x in (self.total, self.per_session, self.software_extra)):
            raise ValueError('Orçamentos devem usar Resources.')
        for name in ('software_limit', 'max_sessions', 'max_inflight'):
            value = getattr(self, name)
            if type(value) is not int or value < (0 if name == 'software_limit' else 1):
                raise ValueError(f'{name} inválido')
        if type(self.extra_sessions_approved) is not bool:
            raise ValueError('Aprovação deve ser booleana explícita.')
        if self.max_sessions > 5 and not self.extra_sessions_approved:
            raise ValueError('Sexta sessão exige política aprovada.')
        for value in (self.pressure_limit, self.sample_max_age):
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError('Política de pressão inválida.')
        if self.pressure_limit > 1 or self.per_session.queues < self.max_inflight:
            raise ValueError('Pressão ou reserva de filas inválida.')
        if not self.per_session.fits(self.total):
            raise ValueError('Sessão não cabe no orçamento.')


class ResourceBudget:
    def __init__(self, policy, *, clock=time.monotonic):
        self.policy = policy
        self._clock = clock
        self._lock = threading.RLock()
        self._leases = {}
        self._serial = 0
        self._pressure = None
        self._sample_at = None
        self._last_quality = 0
        self._decisions = Counter()
        self._last_decision = 'initial'

    def _decision(self, reason):
        self._last_decision = reason
        self._decisions[reason] += 1

    def _deny(self, reason):
        self._decision(reason)
        raise ResourceDenied(reason)

    def pressure(self, *, cpu, gpu, memory):
        """Amostra inválida torna o estado desconhecido; não libera recursos."""
        with self._lock:
            values = (cpu, gpu, memory)
            valid = all(type(x) in (int, float) and math.isfinite(x) and 0 <= x <= 1 for x in values)
            self._pressure = max(values) if valid else None
            self._sample_at = self._clock()

    def _pressure_reason(self):
        if self._pressure is None:
            return 'pressure_unknown'
        age = self._clock() - self._sample_at
        if age < 0 or age > self.policy.sample_max_age:
            return 'pressure_stale'
        if self._pressure >= self.policy.pressure_limit:
            return 'pressure_high'
        return None

    def _allocated(self):
        result = Resources(0, 0, 0, 0)
        for lease in self._leases.values():
            result = result.plus(lease.resources)
        return result

    def admit(self, *, software=False):
        """Reserva atômica por peer, inclusive negociação e fechamento pendente."""
        with self._lock:
            if type(software) is not bool:
                raise ValueError('Modo software deve ser booleano.')
            if len(self._leases) >= self.policy.max_sessions:
                self._deny('session_limit')
            reason = self._pressure_reason()
            if reason:
                self._deny(reason)
            if not self._allocated().plus(self.policy.per_session).fits(self.policy.total):
                self._deny('resources')
            self._serial += 1
            lease = Lease(self, self._serial, self.policy.per_session)
            self._leases[lease.token] = lease
            if software:
                try:
                    lease.software()
                except ResourceDenied:
                    self._leases.pop(lease.token)
                    lease._closed = True
                    raise
            self._decision('admitted')
            return lease

    def quality_signal(self):
        """Uma recomendação justa por chamada sob pressão; não muda qualidade.

        Retorna token opaco para #271 mapear à trilha local. Cabe ao consumidor
        aplicar histerese/cooldown e priorizar suas medições por sessão.
        """
        with self._lock:
            if self._pressure_reason() != 'pressure_high' or not self._leases:
                return None
            tokens = sorted(self._leases)
            token = next((x for x in tokens if x > self._last_quality), tokens[0])
            self._last_quality = token
            return token

    def snapshot(self):
        with self._lock:
            return dict(sessions=len(self._leases), allocated=asdict(self._allocated()),
                        total=asdict(self.policy.total),
                        software_sessions=sum(x._software for x in self._leases.values()),
                        inflight=sum(x._inflight for x in self._leases.values()),
                        cleanup_pending=sum(x._cleanup_pending for x in self._leases.values()),
                        pressure=self._pressure_reason() or 'normal',
                        last_decision=self._last_decision, decisions=dict(self._decisions),
                        max_sessions=self.policy.max_sessions,
                        extra_sessions_approved=self.policy.extra_sessions_approved)


class Lease:
    def __init__(self, owner, token, resources):
        self._owner, self.token, self.resources = owner, token, resources
        self._software = False
        self._inflight = 0
        self._closed = False
        self._retiring = False
        self._replacement = False
        self._cleanup_proven = False
        self._cleanup_pending = False

    def mark_cleanup_pending(self):
        """Watchdog põe reserva em quarentena; timeout nunca é prova de cleanup."""
        with self._owner._lock:
            if self._closed or self.replacement_ready() or self._cleanup_pending:
                return False
            self._cleanup_pending = True
            self._owner._decision('cleanup_quarantined')
            return True

    def hold_replacement(self):
        """Conserva o slot durante cleanup; nunca permite sobreposição de peers."""
        with self._owner._lock:
            if self._closed or self._replacement:
                raise ResourceDenied('replacement_unavailable')
            self._replacement = True

    def replacement_ready(self):
        with self._owner._lock:
            return self._cleanup_proven and not self._inflight

    def replace(self):
        """Transfere custo já reservado após prova de cleanup, sem readmissão."""
        owner = self._owner
        with owner._lock:
            if not self._replacement or self._closed or not self.replacement_ready():
                raise ResourceDenied('replacement_pending')
            owner._serial += 1
            successor = Lease(owner, owner._serial, self.resources)
            successor._software = self._software
            owner._leases.pop(self.token)
            self._closed = True
            owner._leases[successor.token] = successor
            owner._decision('replaced')
            return successor

    def cancel_replacement(self):
        with self._owner._lock:
            self._replacement = False
            if self._cleanup_proven:
                self.release()

    def software(self):
        """Idempotente; conserva reserva GPU até fechamento comprovado."""
        owner = self._owner
        with owner._lock:
            if self._closed:
                owner._deny('lease_closed')
            if self._software:
                return
            reason = owner._pressure_reason()
            if reason == 'pressure_high':
                owner._deny(reason)
            if reason in ('pressure_stale', 'pressure_unknown'):
                # Falta de telemetria não é evidência de sobrecarga de peer ativo.
                # Admissão continua fail-closed; limites estáticos seguem obrigatórios.
                owner._decision('active_pressure_unknown')
            if sum(x._software for x in owner._leases.values()) >= owner.policy.software_limit:
                owner._deny('software_limit')
            extra = owner.policy.software_extra
            if not owner._allocated().plus(extra).fits(owner.policy.total):
                owner._deny('software_resources')
            self.resources = self.resources.plus(extra)
            self._software = True
            owner._decision('software_admitted')

    def begin_frame(self):
        with self._owner._lock:
            if self._closed or self._retiring or self._inflight >= self._owner.policy.max_inflight:
                self._owner._decision('frame_dropped')
                return False
            self._inflight += 1
            return True

    def end_frame(self):
        with self._owner._lock:
            if self._inflight <= 0:
                raise RuntimeError('Frame sem reserva.')
            self._inflight -= 1
            if self._retiring and not self._inflight:
                self.release()

    def release(self):
        """Somente chamador que comprovou cleanup pode liberar; nunca por timeout."""
        with self._owner._lock:
            self._retiring = True
            self._cleanup_proven = True
            if self._replacement:
                return False
            if self._inflight:
                self._owner._decision('release_pending')
                return False
            if not self._closed:
                self._owner._leases.pop(self.token, None)
                self._closed = True
                self._owner._decision('released')
            return True


class BudgetedEncoder:
    """Adaptador de encoder: fila limitada e software reservado antes do uso.

    Sem fila própria; excesso é descartado. O sender aiortc serializa encode.
    Não limita o decoder Remote Play; sua memória deve constar em per_session.
    """
    def __init__(self, encoder, lease):
        self.encoder, self.lease = encoder, lease
        # HardwareH264 consulta este gancho antes do fallback, sem mudar level.
        encoder.resource_lease = lease

    def __getattr__(self, name):
        return getattr(self.encoder, name)

    @property
    def target_bitrate(self):
        return self.encoder.target_bitrate

    @target_bitrate.setter
    def target_bitrate(self, value):
        self.encoder.target_bitrate = value

    def encode(self, frame, force_keyframe=False):
        if not self.lease.begin_frame():
            return [], int(frame.pts * frame.time_base * 90000)
        try:
            if not getattr(self.encoder, 'hardware', None):
                self.lease.software()
            return self.encoder.encode(frame, force_keyframe)
        finally:
            self.lease.end_frame()

    def pack(self, packet):
        return self.encoder.pack(packet)
