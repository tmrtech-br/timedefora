"""Ciclo de vida em disco: campos permitidos, sem mensagens livres de bibliotecas."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import threading

LOG = logging.getLogger('consoleagent.lifecycle')
_lock = threading.Lock()


def _label(value, limit=80):
    return re.sub(r'[^a-zA-Z0-9_-]', '', str(value or ''))[:limit] or '-'


def event(action, *, console_id='', slug='', reservation_id='', session_id='', result=''):
    LOG.info('event=%s console_id=%s slug=%s reservation=%s session=%s result=%s',
             action, _label(console_id), _label(slug), _label(reservation_id, 8),
             _label(session_id, 8), _label(result))


class LifecycleOnly(logging.Filter):
    def filter(self, record):
        # Tracebacks/mensagens de rede podem conter tokens, contas e endereços.
        # O arquivo recebe apenas eventos estruturados emitidos acima.
        return record.name == LOG.name


def configure_file_logging(folder=None, *, max_bytes=2 * 1024 * 1024, backup_count=3):
    folder = Path(folder) if folder is not None else Path(__file__).resolve().parents[1] / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    path = (folder / 'agent.log').resolve()
    with _lock:
        root = logging.getLogger()
        for handler in root.handlers:
            if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == path:
                return handler
        handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s', '%Y-%m-%d %H:%M:%S'))
        handler.addFilter(LifecycleOnly())
        root.addHandler(handler)
        LOG.setLevel(logging.INFO)
        return handler
