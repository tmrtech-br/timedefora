# SPDX-License-Identifier: AGPL-3.0-only
"""Suprime logs das bibliotecas no contexto PS5 PSN, sem afetar PS4/LAN."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from threading import Lock

_private = ContextVar('ps5_psn_private_logs', default=False)
_lock = Lock()


class _PrivateFilter(logging.Filter):
    def filter(self, record):
        return not _private.get()


_filter = _PrivateFilter()


@contextmanager
def private_ps5_logs():
    # As bibliotecas já foram importadas pela Session antes desta entrada.
    # log_bytes cria loggers por módulo: incluir explicitamente os que guardam chaves.
    with _lock:
        names = set(logging.Logger.manager.loggerDict) | {
            'pyremoteplay.crypt', 'pyremoteplay.stream_packets', 'pyremoteplay.protobuf',
            'pyremoteplay.stream', 'pyremoteplay.session', 'httpx',
        }
        for name in names:
            if name.startswith(('pyremoteplay.', 'remoteplay.', 'httpx', 'httpcore.', 'aiohttp.')):
                logger = logging.getLogger(name)
                if _filter not in logger.filters:
                    logger.addFilter(_filter)
    token = _private.set(True)
    try:
        yield
    finally:
        _private.reset(token)
