"""Intervalo crescente para laços de trabalho em segundo plano que ficam ociosos (card 340, fase E).

Cada consulta vazia de um worker custa bytes de protocolo (RowDescription, ReadyForQuery) e conta no egress do
Supabase. Com trabalho, o laço mantém o intervalo base; ociosos, o intervalo dobra até um teto curto. O primeiro
ciclo com trabalho volta ao intervalo base, e eventos conhecidos (`threading.Event`) acordam o laço na hora.
"""
import os
import threading

_FALSE = ('0', 'false', 'no', 'off')


def enabled() -> bool:
    """WORKER_IDLE_BACKOFF=false desliga tudo (rollback sem reverter código)."""
    return os.getenv('WORKER_IDLE_BACKOFF', 'true').strip().lower() not in _FALSE


def ceiling(default: float) -> float:
    """Teto global opcional WORKER_IDLE_MAX_SECONDS; nunca acima do teto próprio do worker nem abaixo de 0,1 s."""
    try:
        value = float(os.getenv('WORKER_IDLE_MAX_SECONDS', ''))
        if value == value and value > 0:
            return min(default, max(0.1, value))
    except ValueError:
        pass
    return default


class IdleBackoff:
    def __init__(self, base: float, max_interval: float, factor: float = 2.0):
        self.base = base
        self.max_interval = max(base, ceiling(max_interval)) if enabled() else base
        self.factor = factor
        self._current = base

    def next_wait(self, had_work: bool) -> float:
        """Intervalo até o próximo ciclo: base com trabalho; ocioso, base, 2x, 4x... até o teto."""
        if had_work or self.max_interval <= self.base:
            self._current = self.base
            return self.base
        wait = self._current
        self._current = min(self.max_interval, self._current * self.factor)
        return wait

    def wait(self, event: threading.Event, had_work: bool) -> bool:
        return event.wait(self.next_wait(had_work))
