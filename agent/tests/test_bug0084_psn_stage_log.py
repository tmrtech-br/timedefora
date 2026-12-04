"""BUG-0084: o log precisa dizer em que etapa a conexão PS5 pela PSN falhou, sem a mensagem crua."""
import logging

from consoleagent import links
from remoteplay.psn.negotiation import NegotiationError


class _Task:
    def __init__(self, error):
        self.error = error

    def cancelled(self):
        return False

    def exception(self):
        return self.error


def test_ps5_failure_log_names_stage_and_cause_without_message(caplog):
    error = NegotiationError('console_join', 'detalhe-privado')
    error.__cause__ = TimeoutError('segredo')
    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(_Task(error))
    assert 'etapa=console_join' in caplog.text and 'causa=TimeoutError' in caplog.text
    assert 'detalhe-privado' not in caplog.text and 'segredo' not in caplog.text


def test_ps5_failure_log_ignores_unknown_stage(caplog):
    error = RuntimeError('detalhe-privado')
    error.stage = 'valor-de-fora'
    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(_Task(error))
    assert 'etapa=-' in caplog.text and 'valor-de-fora' not in caplog.text
