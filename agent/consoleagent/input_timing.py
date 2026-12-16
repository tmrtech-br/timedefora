"""Tempos locais: O(1) por amostra, memória limitada, sem conteúdo de comandos."""
from collections import deque
import logging
import math
import threading
import time

LOG = logging.getLogger('consoleagent.lifecycle')


class InputTiming:
    REPORT_SECONDS = 10

    def __init__(self, metric, *, capacity=8192):
        if metric not in ('receive_interval', 'input_lock_wait', 'console_send_interval',
                          'console_keepalive_interval', 'console_idle_interval'):
            raise ValueError('Métrica de controle desconhecida')
        self.metric = metric
        self.samples = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._previous = self._since = None
        self._count = 0
        self._max = 0.0

    def _add(self, milliseconds, now):
        if self._since is None:
            self._since = now
        self.samples.append(milliseconds)
        self._count += 1
        self._max = max(self._max, milliseconds)
        if now - self._since < self.REPORT_SECONDS:
            return None
        values = sorted(self.samples)
        result = (len(values), self._count, values[math.ceil(len(values) * .5) - 1],
                  values[math.ceil(len(values) * .95) - 1], self._max)
        self.samples.clear()
        self._count, self._max, self._since = 0, 0.0, now
        return result

    def _report(self, summary):
        if summary is not None:
            LOG.info('event=input.timing metric=%s samples=%d count=%d '
                     'p50_ms=%.3f p95_ms=%.3f max_ms=%.3f', self.metric, *summary)

    def observe(self, milliseconds, *, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            summary = self._add(max(0.0, milliseconds), now)
        self._report(summary)

    def interval(self, now, *, idle=None, idle_seconds=0.1):
        idle_ms = None
        with self._lock:
            summary = None
            if self._previous is not None:
                elapsed = max(0.0, now - self._previous)
                if idle is not None and elapsed > idle_seconds:
                    idle_ms = elapsed * 1000
                else:
                    summary = self._add(elapsed * 1000, now)
            self._previous = now
        if idle_ms is not None:
            idle.observe(idle_ms, now=now)
        self._report(summary)
