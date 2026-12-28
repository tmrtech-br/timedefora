"""Ciclo de vida em disco: campos permitidos, sem mensagens livres de bibliotecas."""
import asyncio
import atexit
import copy
from contextvars import ContextVar
import logging
import math
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path
import queue
import re
import sys
import threading
import time

LOG = logging.getLogger('consoleagent.lifecycle')
stage_context = ContextVar('lifecycle_stage_context', default=None)
_lock = threading.RLock()
_listener = None
_queue_handler = None


class NonBlockingQueueHandler(QueueHandler):
    """Only formatting and bounded, nonblocking enqueue run on the caller."""

    def __init__(self, records, mask):
        super().__init__(records)
        self.addFilter(mask)
        self.dropped_count = 0
        self.dropped_by_level = dict.fromkeys(('INFO', 'WARNING', 'ERROR+'), 0)
        self._reported_by_level = self.dropped_by_level.copy()
        self.pending_count = 0
        self._last_report = float('-inf')
        self._count_lock = threading.Lock()
        self.accepting = True

    def prepare(self, record):
        # Keep exception text separate: the friendly console hides tracebacks.
        record = copy.copy(record)
        record.msg, record.args = record.getMessage(), None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        record.exc_info = None
        for mask in self.filters:
            mask.filter(record)
        return record

    def _count_drop(self, record):
        level = ('ERROR+' if record.levelno >= logging.ERROR else
                 'WARNING' if record.levelno >= logging.WARNING else 'INFO')
        self.dropped_by_level[level] += 1
        self.dropped_count += 1

    def enqueue(self, record):
        # Serialize eviction + replacement, including direct concurrent callers.
        # This lock never covers handler I/O or a blocking queue operation.
        with self._count_lock:
            if not self.accepting:
                return
            try:
                self.queue.put_nowait(record)
            except queue.Full:
                if record.levelno < logging.WARNING:
                    self._count_drop(record)
                    return
                try:
                    oldest = self.queue.get_nowait()
                except queue.Empty:
                    pass  # The listener made space since put_nowait.
                else:
                    self.queue.task_done()
                    self.pending_count -= 1
                    self._count_drop(oldest)
                self.queue.put_nowait(record)
            self.pending_count += 1

    def drop_warning(self):
        now = time.monotonic()
        with self._count_lock:
            counts = {level: count - self._reported_by_level[level]
                      for level, count in self.dropped_by_level.items()}
            count = sum(counts.values())
            if not count or now - self._last_report < 60:
                return None
            self._reported_by_level = self.dropped_by_level.copy()
            self._last_report = now
        return logging.LogRecord('consoleagent.telemetry', logging.WARNING, __file__, 0,
                                 'log_queue_dropped=%s INFO=%s WARNING=%s ERROR+=%s',
                                 (count, counts['INFO'], counts['WARNING'], counts['ERROR+']), None)


class DrainingQueueListener(QueueListener):
    def __init__(self, source, *handlers):
        super().__init__(source.queue, *handlers, respect_handler_level=True)
        self.source = source
        self._stopping = threading.Event()
        self._shutdown_done = threading.Event()

    def enqueue_sentinel(self, timeout=5.0):
        self.queue.put(self._sentinel, timeout=timeout)

    def stop(self, *, timeout=5.0):
        deadline = time.monotonic() + timeout
        self._stopping.set()
        try:
            self.enqueue_sentinel(timeout=max(0, deadline - time.monotonic()))
        except queue.Full:
            # dequeue also terminates once the pending records have drained.
            pass
        self._thread.join(max(0, deadline - time.monotonic()))
        return not self._thread.is_alive()

    def handle(self, record):
        super().handle(record)
        with self.source._count_lock:
            self.source.pending_count -= 1
        self._report_drops()

    def dequeue(self, block):
        while True:
            try:
                return self.queue.get(block, timeout=.1 if block else None)
            except queue.Empty:
                self._report_drops()
                if self._stopping.is_set():
                    # Balance QueueListener._monitor's task_done for the sentinel.
                    self.queue.put_nowait(self._sentinel)
                    return self.queue.get_nowait()
                if not block:
                    raise

    def _report_drops(self):
        warning = self.source.drop_warning()
        if warning is not None:
            # Direct dispatch on the listener thread, never through root/queue.
            super().handle(warning)


def configure_queued_logging(mask, console_formatter, *, queue_size=10000):
    global _listener, _queue_handler
    if queue_size <= 0:
        raise ValueError('queue_size must be positive')
    with _lock:
        if _listener is not None:
            return
        root = logging.getLogger()
        if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
                   for h in root.handlers):
            console = logging.StreamHandler()
            console.setLevel(logging.INFO)
            console.setFormatter(console_formatter)
            root.addHandler(console)
        configure_file_logging()
        configure_technical_file_logging()
        handlers = tuple(root.handlers)
        for handler in handlers:
            handler.addFilter(mask)
        source = NonBlockingQueueHandler(queue.Queue(maxsize=queue_size), mask)
        listener = DrainingQueueListener(source, *handlers)
        listener.start()
        root.handlers = [source]
        _queue_handler, _listener = source, listener


def shutdown_logging(*, timeout=5.0):
    """Drain and close off-loop, bounded by one deadline including handler close."""
    global _listener, _queue_handler
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError('timeout must be finite and nonnegative')
    deadline = time.monotonic() + timeout
    with _lock:
        if _listener is None:
            return
        source, listener = _queue_handler, _listener
        with source._count_lock:
            source.accepting = False
        logging.getLogger().removeHandler(source)
        _queue_handler = _listener = None

    reported = threading.Event()
    report_lock = threading.Lock()

    def report_timeout():
        with report_lock:
            if reported.is_set():
                return
            reported.set()
            with source._count_lock:
                pending = source.pending_count
            # logging.shutdown (registered by stdlib at exit) must not reacquire
            # the same stuck handlers after our deadline. The daemon owns their
            # eventual flush/close. There is no public per-handler unregister API.
            with logging._lock:
                for ref in logging._handlerList[:]:
                    if ref() in listener.handlers:
                        logging._handlerList.remove(ref)
            # Bypass the blocked file handler and the detached queue.
            try:
                sys.stderr.write(f'log_shutdown_timeout log_shutdown_unpersisted={pending}\n')
            except Exception:
                pass

    def finish():
        try:
            stopped = listener.stop(timeout=max(0, deadline - time.monotonic()))
            if not stopped:
                report_timeout()
                # Only this daemon may wait indefinitely for a stuck handler.
                listener._thread.join()
            for handler in listener.handlers:
                try:
                    handler.flush()
                finally:
                    handler.close()
        finally:
            source.close()
            listener._shutdown_done.set()

    threading.Thread(target=finish, name='logging-shutdown', daemon=True).start()

    def wait_for_shutdown():
        if not listener._shutdown_done.wait(max(0, deadline - time.monotonic())):
            report_timeout()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        wait_for_shutdown()
    else:
        # Even sentinel insertion, joining and handler cleanup stay off-loop.
        threading.Thread(target=wait_for_shutdown, name='logging-deadline', daemon=True).start()


atexit.register(shutdown_logging)


def _output_handlers():
    return _listener.handlers if _listener is not None else logging.getLogger().handlers


def _add_output_handler(handler):
    if _listener is None:
        logging.getLogger().addHandler(handler)
    else:
        for mask in _queue_handler.filters:
            handler.addFilter(mask)
        _listener.handlers += (handler,)


def _label(value, limit=80):
    return re.sub(r'[^a-zA-Z0-9_-]', '', str(value or ''))[:limit] or '-'


def event(action, *, console_id='', slug='', reservation_id='', session_id='', result='', generation=None, duration_ms=None):
    extra = ''
    if type(generation) is int and generation >= 0:
        extra += ' generation=' + str(generation)
    if type(duration_ms) is int and duration_ms >= 0:
        extra += ' duration_ms=' + str(duration_ms)
    LOG.info('event=%s console_id=%s slug=%s reservation=%s session=%s result=%s',
             action, _label(console_id), _label(slug), _label(reservation_id, 8),
             _label(session_id, 8), _label(result) + extra)


def profile_observed(result, names):
    """Evento interno; nunca anexar nomes a mensagens ou respostas ao cliente."""
    import json
    # JSON escapa novas linhas/controles; tamanho limitado, sem OCR da tela inteira.
    LOG.info('event=profile.observed result=%s names=%s', _label(result),
             json.dumps([str(n)[:80] for n in names[:8]], ensure_ascii=True))


def resume_skipped(reason, *, focus='', expected=''):
    """Diagnóstico no agent.log sem gravar texto arbitrário de OCR/perfil."""
    from .vision import normalize
    name = normalize(focus)
    public = {'novidades', 'what s new', 'playstation store', 'biblioteca', 'library'}
    if name in public or (expected and name == normalize(expected)):
        label = name.replace(' ', '_')[:80]
    else:
        label = 'nao_reconhecido'
    LOG.info('event=resume.skipped reason=%s focus=%s', _label(reason), label)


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
        for handler in _output_handlers():
            if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == path:
                return handler
        handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s', '%Y-%m-%d %H:%M:%S'))
        handler.addFilter(LifecycleOnly())
        _add_output_handler(handler)
        LOG.setLevel(logging.INFO)
        return handler


def recent_logs(folder=None, *, max_bytes=256 * 1024):
    """Card 574: cauda de agent.log e agent-tecnico.log. Só esses dois; a redação é feita na API."""
    folder = Path(folder) if folder is not None else Path(__file__).resolve().parents[1] / 'logs'
    files = {}
    for name in ('agent.log', 'agent-tecnico.log'):
        try:
            with open(folder / name, 'rb') as handle:
                size = handle.seek(0, 2)
                handle.seek(max(0, size - max_bytes))
                data = handle.read(max_bytes)
        except OSError:
            continue
        if size > max_bytes:
            data = data.partition(b'\n')[2]  # a primeira linha veio cortada
        files[name] = data.decode('utf-8', 'replace')
    return files


def configure_technical_file_logging(folder=None, *, max_bytes=5 * 1024 * 1024, backup_count=3):
    """Registra log técnico completo (com tracebacks) em logs/agent-tecnico.log, fora do terminal."""
    folder = Path(folder) if folder is not None else Path(__file__).resolve().parents[1] / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    path = (folder / 'agent-tecnico.log').resolve()
    with _lock:
        for handler in _output_handlers():
            if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == path:
                return handler
        handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s', '%Y-%m-%d %H:%M:%S'))
        _add_output_handler(handler)
        return handler
