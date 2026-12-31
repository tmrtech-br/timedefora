"""Isolamento de itens de worker, incluindo ações agendadas após commit."""
from contextlib import contextmanager
import logging
import os

from ..core.db import isolated_savepoint

log = logging.getLogger('locaplay.worker')


def error_location(error):
    tb = error.__traceback__
    while tb and tb.tb_next:
        tb = tb.tb_next
    return f'{os.path.basename(tb.tb_frame.f_code.co_filename)}:{tb.tb_lineno}' if tb else 'desconhecido'


@contextmanager
def item(conn, kind, identifier):
    try:
        with isolated_savepoint(conn):
            yield
    except Exception as error:
        log.error('Falha no processamento de %s (%s em %s); item será tentado novamente.', kind, type(error).__name__, error_location(error))
        try:
            from . import preparation
            with isolated_savepoint(conn):
                preparation.notify_staff(conn, 'staff_incident', {
                    'incidente': 'Falha no encerramento automático',
                    'detalhe': f'Verificar {kind} {identifier}; o processamento será repetido.'},
                    dedupe=f'worker-item:{kind}:{identifier}', link='/admin/sessoes')
        except Exception as error:
            log.error('Não foi possível registrar alerta de falha do worker (%s em %s).', type(error).__name__, error_location(error))
