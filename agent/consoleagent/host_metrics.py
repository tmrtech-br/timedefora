"""Métricas do PC enviadas no heartbeat (card 547). Só leitura, sem dado de usuário.

``nvenc_used``/``nvenc_total`` são os pontos reservados por este processo (n12_slots), não o uso
medido da placa: NVENC usado por outros programas não aparece.
"""
import logging

from .n12_slots import NVENC_SLOTS

log = logging.getLogger('consoleagent.host_metrics')

try:
    import psutil
except ImportError:  # métrica é opcional: sem psutil o heartbeat segue sem CPU/RAM
    psutil = None


class Collector:
    """Chamado só pela thread do heartbeat (o psutil guarda a referência de CPU por thread)."""

    def __init__(self, state):
        self.state = state  # app.state do servidor do agente
        self._cpu_primed = False

    def __call__(self) -> dict:
        metrics = {}
        if psutil is not None:
            try:  # falha do psutil não descarta NVENC e sessões
                cpu = psutil.cpu_percent(interval=None)  # média desde o heartbeat anterior
                if self._cpu_primed:
                    metrics['cpu_pct'] = cpu
                self._cpu_primed = True
                metrics['ram_pct'] = psutil.virtual_memory().percent
            except Exception as error:  # noqa: BLE001
                log.debug('CPU/RAM indisponíveis (%s).', type(error).__name__)
        metrics['nvenc_used'] = NVENC_SLOTS.used()
        metrics['nvenc_total'] = NVENC_SLOTS.capacity
        # Um mesmo console tem vários apelidos em runtimes: conta por sessão.
        metrics['sessions'] = len({r.session_id for r in list(self.state.runtimes.values()) if r.session_id})
        watchdog = getattr(self.state, 'loop_watchdog', None)  # só existe quando ligado no config
        if watchdog is not None:
            metrics['loop_stalls'] = watchdog.total
        return metrics
