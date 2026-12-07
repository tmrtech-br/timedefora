"""BUG-0101: isolated logging tests; no console, network or production files."""
import io
import logging
from logging.handlers import QueueHandler
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent import __main__ as entry, telemetry


class QueuedLoggingTests(unittest.TestCase):
    def setUp(self):
        self.root = logging.getLogger()
        self.old_handlers, self.old_level = self.root.handlers[:], self.root.level
        self.old_levels = {name: logging.getLogger(name).level for name in
                           ('aioice', 'httpx', telemetry.LOG.name)}
        self.root.handlers = []
        self.folder = tempfile.TemporaryDirectory()
        self.console = io.StringIO()
        self.patches = [patch('sys.stderr', self.console),
                        patch.object(telemetry, '_listener', None),
                        patch.object(telemetry, '_queue_handler', None)]
        for name in ('configure_file_logging', 'configure_technical_file_logging'):
            original = getattr(telemetry, name)
            self.patches.append(patch.object(telemetry, name,
                side_effect=lambda *a, _fn=original, **kw: _fn(self.folder.name, **kw)))
        for p in self.patches:
            p.start()
        self.addCleanup(self.cleanup_logging)

    def cleanup_logging(self):
        if hasattr(telemetry, 'shutdown_logging'):
            telemetry.shutdown_logging()
        for handler in self.root.handlers[:]:
            handler.close()
        self.root.handlers = self.old_handlers
        self.root.setLevel(self.old_level)
        for name, level in self.old_levels.items():
            logging.getLogger(name).setLevel(level)
        for p in reversed(self.patches):
            p.stop()
        self.folder.cleanup()

    def text(self, name):
        return (Path(self.folder.name) / name).read_text(encoding='utf-8')

    def test_slow_file_does_not_block_caller(self):
        entry.configure_logging()
        original = logging.handlers.RotatingFileHandler.emit
        def slow(handler, record):
            time.sleep(.5)
            original(handler, record)
        with patch.object(logging.handlers.RotatingFileHandler, 'emit', slow):
            start = time.perf_counter()
            logging.getLogger('consoleagent').info('slow disk')
            elapsed = time.perf_counter() - start
            self.assertLess(elapsed, .005)
            telemetry.shutdown_logging()
        self.assertIn('slow disk', self.text('agent-tecnico.log'))

    def test_order_formats_masking_levels_and_double_configuration(self):
        entry.configure_logging()
        handler = self.root.handlers[0]
        entry.configure_logging()
        self.assertEqual(self.root.handlers, [handler])
        self.assertIsInstance(handler, QueueHandler)
        listener = telemetry._listener
        self.assertEqual(len(listener.handlers), 3)
        for i in range(12):
            telemetry.LOG.info('event=item%s host=%s', i, '192.0.2.15')
        logging.getLogger('consoleagent').warning('technical only 2001:db8::1')
        logging.getLogger('consoleagent').debug('excluded debug')
        try:
            raise ValueError('failed at 192.0.2.15')
        except ValueError:
            logging.getLogger('consoleagent').exception('failure')
        telemetry.shutdown_logging()
        telemetry.shutdown_logging()
        lifecycle, technical = self.text('agent.log'), self.text('agent-tecnico.log')
        lines = lifecycle.splitlines()
        self.assertEqual(len(lines), 12)
        for i, line in enumerate(lines):
            self.assertRegex(line, rf'^\d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}}:\d{{2}} INFO event=item{i} host=<ip>$')
        self.assertRegex(technical, r'INFO consoleagent.lifecycle: event=item0 host=<ip>')
        self.assertIn('Traceback', technical)
        self.assertIn('ValueError: failed at <ip>', technical)
        self.assertNotIn('technical only', lifecycle)
        self.assertIn('[INFO] event=item0 host=<ip>', self.console.getvalue())
        self.assertNotIn('Traceback', self.console.getvalue())
        self.assertIn('detalhes técnicos em logs/agent-tecnico.log', self.console.getvalue())
        for text in (lifecycle, technical, self.console.getvalue()):
            self.assertNotIn('192.0.2.15', text)
            self.assertNotIn('2001:db8::1', text)
            self.assertNotIn('excluded debug', text)

    def test_full_queue_drops_and_shutdown_drains_pending(self):
        entry.configure_logging(queue_size=2)
        queue_handler = self.root.handlers[0]
        entered, release = threading.Event(), threading.Event()
        console_handler = telemetry._listener.handlers[0]
        original = console_handler.emit
        def blocked(record):
            entered.set()
            if not release.wait(5):
                raise AssertionError('listener was not released')
            original(record)
        console_handler.emit = blocked
        log = logging.getLogger('consoleagent')
        log.info('first')
        self.assertTrue(entered.wait(2))
        try:
            log.info('pending one')
            log.info('pending two')
            start = time.perf_counter()
            for _ in range(7):
                log.info('discarded')
            self.assertLess(time.perf_counter() - start, .005)
            self.assertEqual(queue_handler.dropped_count, 7)
            queued = list(queue_handler.queue.queue)
            self.assertEqual([r.getMessage() for r in queued], ['pending one', 'pending two'])
            stopper = threading.Thread(target=telemetry.shutdown_logging)
            stopper.start()
            self.assertTrue(stopper.is_alive())
        finally:
            release.set()
        stopper.join(3)
        self.assertFalse(stopper.is_alive())
        text = self.text('agent-tecnico.log')
        self.assertLess(text.index('first'), text.index('pending one'))
        self.assertLess(text.index('pending one'), text.index('pending two'))
        self.assertNotIn('discarded', text)
        self.assertEqual(text.count('WARNING consoleagent.telemetry: log_queue_dropped=7'), 1)

    def test_drop_warning_is_rate_limited_without_recursive_logging(self):
        import queue
        source = telemetry.NonBlockingQueueHandler(queue.Queue(1), entry.MaskAddresses())
        self.addCleanup(source.close)
        record = logging.makeLogRecord({'msg': 'message', 'levelno': logging.INFO})
        source.enqueue(record)
        with patch.object(telemetry.time, 'monotonic', return_value=100) as clock:
            for _ in range(4):
                source.enqueue(record)
            first = source.drop_warning()
            self.assertEqual(first.getMessage(), 'log_queue_dropped=4 INFO=4 WARNING=0 ERROR+=0')
            self.assertEqual(first.levelno, logging.WARNING)
            source.enqueue(record)
            clock.return_value = 159.9
            self.assertIsNone(source.drop_warning())
            clock.return_value = 160
            self.assertEqual(source.drop_warning().getMessage(), 'log_queue_dropped=1 INFO=1 WARNING=0 ERROR+=0')
            self.assertIsNone(source.drop_warning())
        self.assertEqual(source.dropped_count, 5)
        self.assertEqual(source.queue.qsize(), 1)

    def test_full_queue_preserves_error_and_counts_evicted_levels(self):
        import queue
        source = telemetry.NonBlockingQueueHandler(queue.Queue(2), entry.MaskAddresses())
        self.addCleanup(source.close)
        def record(level, msg):
            return logging.LogRecord('test', level, __file__, 0, msg, (), None)
        source.enqueue(record(logging.INFO, 'oldest'))
        source.enqueue(record(logging.WARNING, 'warning'))
        source.enqueue(record(logging.ERROR, 'error'))
        self.assertEqual([r.msg for r in source.queue.queue], ['warning', 'error'])
        source.enqueue(record(logging.CRITICAL, 'critical'))
        source.enqueue(record(logging.WARNING, 'new warning'))
        source.enqueue(record(logging.INFO, 'discarded info'))
        self.assertEqual(source.dropped_by_level, {'INFO': 2, 'WARNING': 1, 'ERROR+': 1})
        self.assertEqual(source.dropped_count, 4)
        self.assertIn('INFO=2 WARNING=1 ERROR+=1', source.drop_warning().getMessage())

    def test_multithreaded_overflow_is_nonblocking_and_counted(self):
        import queue
        source = telemetry.NonBlockingQueueHandler(queue.Queue(4), entry.MaskAddresses())
        self.addCleanup(source.close)
        errors = []
        def burst(level):
            try:
                for _ in range(1000):
                    source.enqueue(logging.LogRecord('test', level, __file__, 0, 'burst', (), None))
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=burst, args=(level,), daemon=True)
                   for level in (logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL)]
        start = time.monotonic()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(errors, [])
        self.assertEqual(source.dropped_count, 3996)
        self.assertEqual(sum(source.dropped_by_level.values()), 3996)

    def test_shutdown_deadline_with_stuck_file_and_full_queue(self):
        self.check_shutdown_deadline(queue_size=1)

    def test_shutdown_deadline_also_bounds_join_with_space_for_sentinel(self):
        self.check_shutdown_deadline(queue_size=2)

    def check_shutdown_deadline(self, queue_size):
        entry.configure_logging(queue_size=queue_size)
        listener = telemetry._listener
        entered, release = threading.Event(), threading.Event()
        file_handler = listener.handlers[-1]
        original = file_handler.emit
        def blocked(record):
            entered.set()
            release.wait(3)
            original(record)
        file_handler.emit = blocked
        logging.getLogger('consoleagent').info('in flight')
        self.assertTrue(entered.wait(1))
        logging.getLogger('consoleagent').info('pending')
        try:
            start = time.monotonic()
            telemetry.shutdown_logging(timeout=.1)
            self.assertLess(time.monotonic() - start, .4)
            self.assertIn('log_shutdown_unpersisted=2', self.console.getvalue())
            self.assertIsNone(telemetry._listener)
        finally:
            release.set()
            listener._shutdown_done.wait(2)
        self.assertTrue(listener._shutdown_done.is_set())
        self.assertIn('pending', self.text('agent-tecnico.log'))

    def test_shutdown_never_waits_on_event_loop(self):
        import asyncio
        entry.configure_logging()
        original_stop = telemetry.DrainingQueueListener.stop
        def slow_stop(listener, **kwargs):
            time.sleep(.15)
            return original_stop(listener, **kwargs)
        async def run():
            with patch.object(telemetry.DrainingQueueListener, 'stop', slow_stop):
                start = time.monotonic()
                listener = telemetry._listener
                telemetry.shutdown_logging(timeout=.5)
                self.assertLess(time.monotonic() - start, .05)
                await asyncio.to_thread(listener._shutdown_done.wait, 2)
        asyncio.run(run())

    def test_addresses_are_masked_before_enqueue(self):
        import queue
        source = telemetry.NonBlockingQueueHandler(queue.Queue(1), entry.MaskAddresses())
        self.addCleanup(source.close)
        record = logging.makeLogRecord({'msg': 'host=%s', 'args': ('192.0.2.15',)})
        source.handle(record)
        queued = source.queue.get_nowait()
        self.assertEqual(queued.getMessage(), 'host=<ip>')
        self.assertIsNone(queued.args)

    def test_main_flushes_on_normal_return_and_exception(self):
        for fail in (False, True):
            def run():
                entry.configure_logging()
                logging.getLogger('consoleagent').info('last record')
                if fail:
                    raise RuntimeError('exit')
                return 2
            with patch.object(entry, '_main', run):
                if fail:
                    with self.assertRaisesRegex(RuntimeError, 'exit'):
                        entry.main()
                else:
                    self.assertEqual(entry.main(), 2)
            self.assertIsNone(telemetry._listener)
        self.assertEqual(self.text('agent-tecnico.log').count('last record'), 2)

    def test_timeout_does_not_hang_standard_logging_atexit(self):
        code = f"""
import io, logging, sys, threading
from unittest.mock import patch
sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
from consoleagent import __main__ as entry, telemetry
file_log = telemetry.configure_file_logging
tech_log = telemetry.configure_technical_file_logging
with patch.object(telemetry, 'configure_file_logging', lambda: file_log({self.folder.name!r})), \
     patch.object(telemetry, 'configure_technical_file_logging', lambda: tech_log({self.folder.name!r})):
    entry.configure_logging(queue_size=1)
entered = threading.Event()
def blocked(record):
    entered.set()
    threading.Event().wait()
telemetry._listener.handlers[-1].emit = blocked
logging.getLogger('consoleagent').info('stuck')
assert entered.wait(1)
logging.getLogger('consoleagent').info('pending')
telemetry.shutdown_logging(timeout=.05)
"""
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertEqual(result.stderr.count(b'log_shutdown_unpersisted=2'), 1)

    def test_atexit_drains_pending_records(self):
        code = f"""
import io, logging, sys
from unittest.mock import patch
sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
from consoleagent import __main__ as entry, telemetry
file_log = telemetry.configure_file_logging
tech_log = telemetry.configure_technical_file_logging
with patch.object(telemetry, 'configure_file_logging', lambda: file_log({self.folder.name!r})), \\
     patch.object(telemetry, 'configure_technical_file_logging', lambda: tech_log({self.folder.name!r})), \\
     patch('sys.stderr', io.StringIO()):
    entry.configure_logging()
    for i in range(100):
        telemetry.LOG.info('event=exit%s', i)
"""
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        lines = self.text('agent.log').splitlines()
        self.assertEqual(len(lines), 100)
        for i, line in enumerate(lines):
            self.assertTrue(line.endswith(f'event=exit{i}'))


if __name__ == '__main__':
    unittest.main()
