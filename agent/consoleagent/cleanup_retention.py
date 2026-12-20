"""Card 420: registra por que o recibo de limpeza ficou retido. Só observa.

Não decide nem libera nada. Grava apenas prefixo do console, geração, etapa e
estados fechados: sem sessão, reserva, binding, recursos ou mensagens de erro.
"""
import logging
import time

log = logging.getLogger('consoleagent')

REPEAT_SECONDS = 60


class CleanupRetention:
    """Uma linha por situação nova e, enquanto persistir, no máximo uma por minuto."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.rows = {}

    def report(self, console_id, generation, stage, state, started=None):
        now = self.clock()
        row = self.rows.get(console_id)
        if row is None or row['generation'] != generation:
            row = self.rows[console_id] = dict(generation=generation, logged={},
                                               since=now if started is None else started)
        situation = (stage, *sorted(state.items()))
        last = row['logged'].get(situation)
        if last is not None and now - last < REPEAT_SECONDS:
            return
        row['logged'][situation] = now
        log.warning('event=limpeza.recibo_retido console=%s geracao=%s etapa=%s retido_s=%d %s',
                    console_id[:8], generation, stage, now - row['since'],
                    ' '.join(f'{key}={value}' for key, value in state.items()))

    def delivered(self, console_id, generation):
        row = self.rows.pop(console_id, None)
        if row is not None and row['generation'] == generation:
            log.info('event=limpeza.recibo_liberado console=%s geracao=%s retido_s=%d',
                     console_id[:8], generation, self.clock() - row['since'])
