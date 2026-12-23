# SPDX-License-Identifier: AGPL-3.0-only
"""Em qual etapa o encerramento da sessão PSN está e há quanto tempo.

Só nomes fixos de etapa e durações: nenhum endereço, conta ou chave vai para o log.
"""
from contextvars import ContextVar
import logging
import time

# Fora do prefixo "remoteplay.": os logs privados do PS5 não podem suprimir este.
log = logging.getLogger('consoleagent.psn_close')
SLOW_STEP_MS = 1000

current: ContextVar['CloseTrace | None'] = ContextVar('psn_close_trace', default=None)


class CloseTrace:
    def __init__(self):
        self._step = None
        self._since = 0.0

    def pending(self) -> tuple[str | None, int]:
        step, since = self._step, self._since
        return step, int((time.monotonic() - since) * 1000) if step else 0

    def enter(self, step: str | None) -> None:
        previous, elapsed = self.pending()
        if previous and elapsed >= SLOW_STEP_MS:
            log.warning('Encerramento PSN: etapa lenta etapa=%s tempo_ms=%d', previous, elapsed)
        self._step, self._since = step, time.monotonic()

    def finish(self) -> None:
        self.enter(None)

    def report_stuck(self, total_ms: int, error: BaseException) -> None:
        step, elapsed = self.pending()
        log.warning('Encerramento PSN não confirmado etapa=%s etapa_ms=%d tempo_ms=%d erro=%s',
                    step or 'desconhecida', elapsed, total_ms, type(error).__name__)
