"""Opt-in session measurements. No payloads, addresses or external identifiers.

Process CPU is shared by all sessions, not attributed to a console. Agent network
counters sum observed Remote Play AV ingress/all stream egress and DTLS bytes;
host NIC counters are separate (API/auth traffic is not attributed to sessions).
Histograms use fixed upper bounds,
not a rolling reservoir. Thread CPU excludes native encoder worker threads;
those appear separately in the process thread table.
"""
from __future__ import annotations

import asyncio
from bisect import bisect_left
import csv
import json
import logging
import math
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import uuid
from collections import deque

from .media_telemetry import VideoDiagnostics

log = logging.getLogger(__name__)
BOUNDS_MS = (0.1, 0.5, 1, 2, 5, 10, 20, 50, 100, 250, 500, 1000)
STAGES = ('loop_lag', 'executor_wait', 'decrypt', 'fec', 'encode_wall',
          'encode_thread_cpu', 'control_internal', 'control_interval', 'control_callback')
BASE_FIELDS = ('schema_version', 'ts_monotonic_s', 'janela_s', 'sessao_opaca',
               'plataforma', 'commit', 'flags', 'cpu_proc_time_s',
               'cpu_proc_pct_de_1_nucleo_logico', 'cpu_proc_pct_da_maquina',
               'cpu_maquina_pct', 'nucleos_logicos_n', 'threads_n',
               'threads_cpu_s_json', 'executor_queue_n', 'executor_indisponivel_n',
               'receiver_queue_max_n', 'receiver_queue_p95_n',
               'receiver_oldest_max_ms', 'receiver_overflow_n',
               'encoder_threads_n', 'control_queue_max_n', 'control_buffered_max_bytes',
               'control_received_monotonic_s', 'control_sent_monotonic_s',
               'loop_stalls_gt50ms_n', 'rede_agente_rx_bytes_s', 'rede_agente_tx_bytes_s',
               'remoteplay_av_rx_bytes', 'remoteplay_tx_bytes',
               'rede_webrtc_rx_bytes_s', 'rede_webrtc_tx_bytes_s',
               'rede_host_rx_bytes_s', 'rede_host_tx_bytes_s', 'video_bitrate_bps',
               'audio_bitrate_bps', 'fec_attempts_n', 'fec_recovered_n', 'fec_failed_n',
               'fec_insufficient_parity_n', 'video_diagnostics_json',
               'congestion_sent_n', 'congestion_received_sum', 'congestion_lost_sum',
               'descartados_n', 'erros_coletor_n', 'erros_escritor_n')
FIELDS = BASE_FIELDS + tuple(f'{stage}_{suffix}' for stage in STAGES
                            for suffix in ('n', 'p50_ms', 'p95_ms', 'p99_ms', 'max_ms', 'hist_ms_json'))


class Histogram:
    def __init__(self):
        self.bins = [0] * (len(BOUNDS_MS) + 1)
        self.count = 0
        self.maximum = 0.0

    def add(self, seconds):
        ms = max(0.0, seconds * 1000)
        if not math.isfinite(ms):
            return
        index = bisect_left(BOUNDS_MS, ms)
        self.bins[index] += 1
        self.count += 1
        self.maximum = max(self.maximum, ms)

    def export(self, name):
        row = {name + '_n': self.count, name + '_max_ms': self.maximum if self.count else None,
               name + '_hist_ms_json': json.dumps(dict(zip(
                   [str(v) for v in BOUNDS_MS] + ['inf'], self.bins)), separators=(',', ':'))}
        for p in (50, 95, 99):
            total, value = 0, None
            for i, count in enumerate(self.bins):
                total += count
                if self.count and total >= math.ceil(self.count * p / 100):
                    value = BOUNDS_MS[i] if i < len(BOUNDS_MS) else self.maximum
                    break
            row[f'{name}_p{p}_ms'] = value
        return row


class TimedQueue:
    """Instance-local transparent deque adapter; timestamps never touch packets."""
    def __init__(self, original, diagnostics):
        self.original, self.diagnostics = original, diagnostics
        self.stamps = deque([None] * len(original), maxlen=original.maxlen)
        self.lock = threading.Lock()
        self.full_clears = 0

    def __getattr__(self, name):
        return getattr(self.original, name)

    def __len__(self):
        return len(self.original)

    def append(self, item):
        with self.lock:
            self.original.append(item)
            now = time.monotonic()
            self.stamps.append(now)
            age = now - self.stamps[0] if self.stamps[0] is not None else None
            self.diagnostics.safe('receiver_queue', len(self.original), age)

    def popleft(self):
        with self.lock:
            item = self.original.popleft()
            stamp = self.stamps.popleft() if self.stamps else None
            if stamp is not None:
                self.diagnostics.safe('receiver_queue', len(self.original) + 1, time.monotonic() - stamp)
            return item

    def clear(self):
        with self.lock:
            if len(self.original) >= self.original.maxlen:
                self.full_clears += 1
                age = time.monotonic() - self.stamps[0] if self.stamps and self.stamps[0] else None
                self.diagnostics.safe('receiver_queue', len(self.original), age)
            self.original.clear()
            self.stamps.clear()

    def age(self):
        with self.lock:
            return time.monotonic() - self.stamps[0] if self.stamps and self.stamps[0] else None


def _thread_name(name):
    # Thread names can contain user/console identifiers. Only fixed known names
    # and numeric standard-library names cross the privacy boundary.
    if name in ('MainThread', 'remoteplay-loop', 'perf-writer'):
        return name
    if re.fullmatch(r'asyncio_\d+|Thread-\d+( \((__worker|_worker|run|run_forever)\))?|ThreadPoolExecutor-\d+_\d+', name):
        return name
    return 'desconhecido'


class PerformanceDiagnostics(VideoDiagnostics):
    _retention_lock = threading.Lock()
    _active_paths = set()

    def __init__(self, directory, plataforma, *, flags=None, queue_size=8,
                 max_files=12, max_bytes=8 * 1024 * 1024,
                 summary_enabled=False, summary_interval_s=10.0):
        if plataforma not in ('ps4', 'ps5'):
            raise ValueError('plataforma deve ser ps4 ou ps5')
        if type(summary_enabled) is not bool or type(summary_interval_s) not in (int, float) or not math.isfinite(summary_interval_s) or not 1 <= summary_interval_s <= 3600:
            raise ValueError('Configuração de perf_summary inválida.')
        super().__init__(udp_host=(flags or {}).get('video_diagnostics') is True)
        self.summary_enabled, self.summary_interval_s = summary_enabled, summary_interval_s
        self._previous_collection = None
        self.directory = Path(directory)
        self.plataforma = plataforma
        self.session = uuid.uuid4().hex
        self.flags = {key: value for key, value in (flags or {}).items()
                      if key in ('native_ctr', 'fec', 'passthrough', 'frame_driven', 'video_diagnostics',
                                 'prefer_h264', 'limit_bitrate', 'audio', 'hardware_nvenc', 'hardware_qsv',
                                 'ps5_congestion_feedback')
                      and type(value) is bool}
        self.pending = queue.Queue(maxsize=max(1, queue_size))
        self.max_files, self.max_bytes = max(1, max_files), max(4096, max_bytes)
        self._perf_lock = threading.Lock()
        self._hist = {stage: Histogram() for stage in STAGES}
        self._window = {}
        self._depths = [0] * 5001
        self._totals = dict(descartados_n=0, erros_coletor_n=0, erros_escritor_n=0)
        self._closed = threading.Event()
        self._restores = []
        self._handle = None
        self._probe = None
        self._last_control = None
        self._last_fec = {}
        self._previous_summary_serialization_ms = None
        self._last_congestion = {}
        self._transport_last = {}
        self._receiver = self._sender = None
        self._encoder_threads = None
        self._thread = None
        self._control_context = threading.local()
        self._state_history = deque(maxlen=128)
        self._sent_origins = deque(maxlen=256)
        self._feedback_origins = {}
        self.commit = 'desconhecido'

    def safe(self, method, *args):
        try:
            return getattr(self, method)(*args)
        except Exception:
            try:
                self.count('erros_coletor_n')
            except Exception:
                pass
        return None

    def count(self, name, amount=1):
        with self._perf_lock:
            target = self._totals if name in self._totals else self._window
            target[name] = target.get(name, 0) + amount

    def measure(self, stage, seconds):
        try:
            with self._perf_lock:
                self._hist[stage].add(seconds)
                if stage == 'loop_lag' and seconds > .050:
                    self._window['loop_stalls_gt50ms_n'] = self._window.get('loop_stalls_gt50ms_n', 0) + 1
        except Exception:
            self.count('erros_coletor_n')

    def maximum(self, key, value):
        if isinstance(value, (int, float)) and math.isfinite(value):
            with self._perf_lock:
                self._window[key] = max(value, self._window.get(key, 0))

    def receiver_queue(self, depth, age):
        with self._perf_lock:
            self._depths[min(5000, max(0, depth))] += 1
            self._window['receiver_queue_max_n'] = max(depth, self._window.get('receiver_queue_max_n', 0))
            if age is not None:
                self._window['receiver_oldest_max_ms'] = max(age * 1000, self._window.get('receiver_oldest_max_ms', 0))

    def encoded(self, wall, cpu, threads):
        self.measure('encode_wall', wall)
        self.measure('encode_thread_cpu', cpu)
        self._encoder_threads = threads if type(threads) is int and threads > 0 else None

    def control_received(self, at, depth, buffered):
        if self._last_control is not None:
            self.measure('control_interval', at - self._last_control)
        self._last_control = at
        self.maximum('control_queue_max_n', depth)
        self.maximum('control_buffered_max_bytes', buffered)
        with self._perf_lock:
            self._window['control_received_monotonic_s'] = at

    def control_sent(self, received_at):
        now = time.monotonic()
        self.measure('control_internal', now - received_at)
        with self._perf_lock:
            self._window['control_sent_monotonic_s'] = now

    def control_dispatch(self, received_at):
        self._control_context.received_at = received_at

    def control_dispatched(self, received_at):
        self._control_context.received_at = None
        if received_at is not None:
            self.measure('control_callback', time.monotonic() - received_at)

    @staticmethod
    def _state_key(state):
        return (state.left.x, state.left.y, state.right.x, state.right.y)

    def _remember_state(self, controller):
        origin = getattr(self._control_context, 'received_at', None)
        if origin is not None:
            with self._perf_lock:
                self._state_history.append((self._state_key(controller._stick_state), origin))

    def _capture_feedback(self, feedback_type, sequence, state):
        origin = getattr(self._control_context, 'received_at', None)
        with self._perf_lock:
            if state is not None:
                key = self._state_key(state)
                origin = next((at for value, at in reversed(self._state_history) if value == key), None)
            if origin is not None:
                if len(self._feedback_origins) >= 256:
                    self._feedback_origins.pop(next(iter(self._feedback_origins)))
                    self._totals['descartados_n'] += 1
                self._feedback_origins[(feedback_type, sequence)] = origin

    def _pop_feedback_origin(self, feedback_type, sequence):
        with self._perf_lock:
            return self._feedback_origins.pop((feedback_type, sequence), None)

    def _finish_feedback(self, origin):
        if origin is not None:
            with self._perf_lock:
                fresh = origin not in self._sent_origins
                if fresh:
                    self._sent_origins.append(origin)
            if fresh:
                self.control_sent(origin)

    def attach_controller(self, controller):
        """Correlate local ingress with the actual serialized feedback write.

        Axis history is bounded and memory-only, matched against the controller's
        immutable snapshot. No axis/button values enter any exported row.
        Sequence keys survive RPStream.Protocol.on_loop scheduling.
        """
        try:
            stream = controller._session.stream
            original_set = controller._set_stick
            original_enqueue, original_send = stream.send_feedback, stream._send_feedback

            def set_stick(*args, **kwargs):
                result = original_set(*args, **kwargs)
                self.safe('_remember_state', controller)
                return result

            def enqueue(feedback_type, sequence, data=b'', state=None):
                self.safe('_capture_feedback', feedback_type, sequence, state)
                return original_enqueue(feedback_type, sequence, data=data, state=state)

            def send(feedback_type, sequence, data=b'', state=None):
                origin = self.safe('_pop_feedback_origin', feedback_type, sequence)
                result = original_send(feedback_type, sequence, data=data, state=state)
                self.safe('_finish_feedback', origin)
                return result

            self._replace(controller, '_set_stick', set_stick)
            self._replace(stream, 'send_feedback', enqueue)
            self._replace(stream, '_send_feedback', send)
        except Exception:
            self.count('erros_coletor_n')

    def start(self, loop, receiver=None, sender=None):
        self._receiver, self._sender = receiver, sender
        if self.summary_enabled:
            self._thread = threading.Thread(target=self._writer, name='perf-writer', daemon=True)
            self._thread.start()
        self._loop = loop
        self._window_at = loop.time()
        self._probe_at = 0
        from .media_telemetry import LoopLagProbe
        self._handle = LoopLagProbe(loop, self._tick).start()
        return self

    def _tick(self, expected):
        if self._closed.is_set():
            return
        try:
            now = self._loop.time()
            self.measure('loop_lag', now - expected)
            self.loop_delay(now, max(0, now - expected))
            self._attach_receiver()
            executor = getattr(self._loop, '_default_executor', None)
            work_queue = getattr(executor, '_work_queue', None)
            if work_queue is None or not callable(getattr(work_queue, 'qsize', None)):
                self.count('executor_indisponivel_n')
            else:
                try:
                    depth = work_queue.qsize()
                except Exception:
                    self.count('executor_indisponivel_n')
                else:
                    self.maximum('executor_queue_n', depth)
                    if now - self._probe_at >= 1 and (self._probe is None or self._probe.done()):
                        self._probe_at = now
                        self._probe = self._loop.run_in_executor(None, self._executor_probe, time.monotonic())
            handler = self._handler()
            q = getattr(handler, '_queue', None)
            if isinstance(q, TimedQueue):
                self.receiver_queue(len(q), q.age())
            if self.summary_enabled and now - self._window_at >= self.summary_interval_s:
                self.enqueue()
                self._window_at = now
        except Exception:
            self.count('erros_coletor_n')

    def _executor_probe(self, submitted):
        if not self._closed.is_set():
            self.measure('executor_wait', time.monotonic() - submitted)

    def _handler(self):
        session = getattr(self._receiver, '_session', None)
        return getattr(getattr(session, 'stream', None), '_av_handler', None)

    def _replace(self, obj, name, value):
        old = getattr(obj, name)
        setattr(obj, name, value)
        self._restores.append((obj, name, old, value))

    def _timed(self, stage, original):
        def call(*args, **kwargs):
            started = time.monotonic()
            try:
                return original(*args, **kwargs)
            finally:
                self.safe('measure', stage, time.monotonic() - started)
        return call

    def _timed_video_decode(self, original):
        def call(*args, **kwargs):
            started = time.monotonic()
            try:
                return original(*args, **kwargs)
            finally:
                self.safe('timing', 'decode', time.monotonic() - started)
        return call

    def _attach_receiver(self):
        # Instance hooks only: the library, other sessions and cipher selection
        # remain untouched. Streams/cipher may be created after attachment.
        handler = self._handler()
        if handler is None:
            return
        if not isinstance(handler._queue, TimedQueue):
            self._replace(handler, '_queue', TimedQueue(handler._queue, self))
        if callable(getattr(handler, 'add_packet', None)) and not any(
                obj is handler and name == 'add_packet' for obj, name, _, _ in self._restores):
            original_add = handler.add_packet
            def add_packet(msg):
                self.safe('count', 'remoteplay_av_rx_bytes', len(msg))
                observed_queue = handler._queue
                cleared = observed_queue.full_clears if isinstance(observed_queue, TimedQueue) else 0
                result = original_add(msg)
                if (isinstance(observed_queue, TimedQueue) and observed_queue.full_clears > cleared
                        and getattr(handler, '_waiting', False)):
                    self.safe('count', 'receiver_overflow_n', observed_queue.full_clears - cleared)
                return result
            self._replace(handler, 'add_packet', add_packet)
        rp_stream = getattr(getattr(self._receiver, '_session', None), 'stream', None)
        if callable(getattr(rp_stream, 'send', None)) and not any(
                obj is rp_stream and name == 'send' for obj, name, _, _ in self._restores):
            original_send = rp_stream.send
            def send(msg):
                result = original_send(msg)
                self.safe('count', 'remoteplay_tx_bytes', len(msg))
                return result
            self._replace(rp_stream, 'send', send)
        cipher = getattr(handler, '_cipher', None)
        if cipher is not None and not any(obj is cipher for obj, _, _, _ in self._restores):
            self._replace(cipher, 'decrypt', self._timed('decrypt', cipher.decrypt))
        stream = getattr(handler, '_v_stream', None)
        if stream is not None and not any(obj is stream for obj, _, _, _ in self._restores):
            self._last_fec = getattr(stream, 'fec_counters', {})
            self._replace(stream, '_diagnostics', self)
            if hasattr(stream, '_callback_done'):
                self._replace(stream, '_callback_done', self._receiver.handle_video_data)
            if getattr(stream, '_fec_decode', None) is not None:
                self._replace(stream, '_fec_decode', self._timed('fec', stream._fec_decode))

    def enqueue(self):
        if not self.summary_enabled:
            return
        try:
            self.pending.put_nowait(time.monotonic())
        except queue.Full:
            self.count('descartados_n')

    def close(self):
        if self._closed.is_set():
            return
        if self._handle is not None:
            self._handle.cancel()
        self.enqueue()
        self._closed.set()
        for obj, name, old, installed in reversed(self._restores):
            try:
                if getattr(obj, name) is installed:
                    setattr(obj, name, old)
            except Exception:
                self.count('erros_coletor_n')
        self._restores.clear()

    def _window_snapshot(self):
        with self._perf_lock:
            row = dict.fromkeys(FIELDS)
            row.update(dict.fromkeys(('executor_indisponivel_n', 'receiver_overflow_n',
                                     'loop_stalls_gt50ms_n'), 0))
            row.update(self._window)
            row.update(self._totals)
            self._window.clear()
            for stage, hist in self._hist.items():
                row.update(hist.export(stage))
            self._hist = {stage: Histogram() for stage in STAGES}
            target, count = math.ceil(sum(self._depths) * .95), 0
            row['receiver_queue_p95_n'] = None
            if target:
                for depth, n in enumerate(self._depths):
                    count += n
                    if count >= target:
                        row['receiver_queue_p95_n'] = depth
                        break
            self._depths = [0] * 5001
        return row

    def _sample(self, process, psutil, previous, now):
        measure_collection = self.flags.get('video_diagnostics') is True
        snapshot_started = time.perf_counter() if measure_collection else None
        at, cpu, threads, net = previous
        elapsed = max(.000001, now - at)
        row = self._window_snapshot()
        for direction, native in (('rx', 'remoteplay_av_rx_bytes'), ('tx', 'remoteplay_tx_bytes')):
            web = row.get(f'rede_webrtc_{direction}_bytes_s')
            remote = row.get(native)
            row[f'rede_agente_{direction}_bytes_s'] = (
                (remote or 0) / elapsed + (web or 0) if remote is not None or web is not None else None)
        current = process.cpu_times()
        current_cpu = current.user + current.system
        current_threads = {t.id: t.user_time + t.system_time for t in process.threads()}
        names = {t.native_id: _thread_name(t.name) for t in threading.enumerate()}
        logical = psutil.cpu_count() or 1
        host_net = psutil.net_io_counters()
        if measure_collection:
            self.peer_queue_snapshot = getattr(self._receiver, 'peer_queue_snapshot', None)
        diagnostics_started = time.monotonic() if measure_collection else None
        diagnostics_row = super().snapshot()
        from .media_telemetry import summarize_video_diagnostics, serialize_video_diagnostics
        if snapshot_started is not None:
            diagnostics_row['collector_snapshot_ms'] = round((time.perf_counter() - snapshot_started) * 1000, 3)
            diagnostics_row['collector_previous_summary_serialization_ms'] = self._previous_summary_serialization_ms
        diagnostics_json = serialize_video_diagnostics(diagnostics_row, measure=measure_collection)
        log.info('video_diagnostics %s', json.dumps(summarize_video_diagnostics(diagnostics_row), separators=(',', ':')))
        if diagnostics_started is not None:
            self.periodic_block('video_diagnostics', diagnostics_started, time.monotonic())
        row.update(schema_version=1, ts_monotonic_s=now, janela_s=elapsed,
                   sessao_opaca=self.session, plataforma=self.plataforma, commit=self.commit,
                   flags=json.dumps(self.flags, sort_keys=True),
                   cpu_proc_time_s=max(0, current_cpu - cpu),
                   cpu_proc_pct_de_1_nucleo_logico=max(0, current_cpu - cpu) / elapsed * 100,
                   cpu_proc_pct_da_maquina=max(0, current_cpu - cpu) / elapsed * 100 / logical,
                   cpu_maquina_pct=psutil.cpu_percent(), nucleos_logicos_n=logical,
                   threads_n=process.num_threads(), encoder_threads_n=self._encoder_threads,
                   threads_cpu_s_json=json.dumps([
                       dict(native_id=tid, nome=names.get(tid, 'desconhecido'),
                            cpu_time_s=max(0, value - threads[tid]))
                       for tid, value in current_threads.items() if tid in threads]),
                   rede_host_rx_bytes_s=max(0, host_net.bytes_recv - net.bytes_recv) / elapsed,
                   rede_host_tx_bytes_s=max(0, host_net.bytes_sent - net.bytes_sent) / elapsed,
                   video_diagnostics_json=diagnostics_json)
        handler = self._handler()
        stream = getattr(handler, '_v_stream', None)
        congestion = getattr(handler, 'congestion_counters', {})
        for key in ('congestion_sent_n', 'congestion_received_sum', 'congestion_lost_sum'):
            value = congestion.get(key, 0)
            row[key] = max(0, value - self._last_congestion.get(key, 0))
        self._last_congestion = congestion
        counters = getattr(stream, 'fec_counters', {})
        for key in ('attempts', 'recovered', 'failed', 'insufficient_parity'):
            value = counters.get(key)
            row[f'fec_{key}_n'] = max(0, value - self._last_fec.get(key, value)) if value is not None else None
        self._last_fec = counters
        return row, (now, current_cpu, current_threads, host_net)

    async def network_sample(self):
        """Only numeric transport counters; never candidate/IP or RTP payload."""
        sender = self._sender
        if sender is None:
            return
        try:
            stats = await sender.transport.getStats()
            now = time.monotonic()
            for stat in stats.values():
                if stat.type == 'transport':
                    old = self._transport_last.get('transport')
                    self._transport_last['transport'] = (now, stat.bytesReceived, stat.bytesSent)
                    if old and now > old[0]:
                        with self._perf_lock:
                            self._window['rede_webrtc_rx_bytes_s'] = max(0, stat.bytesReceived - old[1]) / (now - old[0])
                            self._window['rede_webrtc_tx_bytes_s'] = max(0, stat.bytesSent - old[2]) / (now - old[0])
            audio = getattr(self, 'audio_sender', None)
            if audio is not None:
                for stat in (await audio.getStats()).values():
                    if stat.type == 'outbound-rtp' and stat.kind == 'audio':
                        old = self._transport_last.get('audio')
                        self._transport_last['audio'] = (now, stat.bytesSent)
                        if old and now > old[0]:
                            with self._perf_lock:
                                self._window['audio_bitrate_bps'] = max(0, stat.bytesSent - old[1]) * 8 / (now - old[0])
        except Exception:
            self.count('erros_coletor_n')

    def video_report(self, row):
        value = row.get('bitrate_efetivo_bps')
        if isinstance(value, (int, float)) and math.isfinite(value):
            with self._perf_lock:
                self._window['video_bitrate_bps'] = value

    def _write_row(self, row):
        # Serialized across session writers so retention cannot race rotation.
        with self._retention_lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            encoded = {k: row.get(k) for k in FIELDS}
            import io
            buffer = io.StringIO(newline='')
            csv.writer(buffer).writerow([encoded[k] for k in FIELDS])
            data = buffer.getvalue()
            if len(data.encode('utf-8')) + len(','.join(FIELDS)) + 2 > self.max_bytes:
                self.count('descartados_n')
                return
            if self._file is None or self._file.tell() + len(data.encode('utf-8')) > self.max_bytes:
                self._close_file()
                files = sorted(self.directory.glob('perf-*.csv'), key=lambda p: p.stat().st_mtime_ns)
                while len(files) >= self.max_files:
                    candidate = next((p for p in files if p not in self._active_paths), None)
                    if candidate is None:
                        self.count('descartados_n')
                        return
                    candidate.unlink()
                    files.remove(candidate)
                self._part += 1
                self._path = self.directory / f'perf-{self.session}-{self._part:04d}.csv'
                self._file = self._path.open('x', encoding='utf-8', newline='')
                self._active_paths.add(self._path)
                csv.writer(self._file).writerow(FIELDS)
            self._file.write(data)
            self._file.flush()

    def _close_file(self):
        if self._file is not None:
            try:
                self._file.close()
            finally:
                self._active_paths.discard(self._path)
                self._file = None

    def _writer(self):
        self._file, self._part = None, 0
        try:
            import psutil
            process = psutil.Process()
            cpu = process.cpu_times()
            previous = (time.monotonic(), cpu.user + cpu.system,
                        {t.id: t.user_time + t.system_time for t in process.threads()}, psutil.net_io_counters())
            psutil.cpu_percent()
            try:
                result = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'],
                    cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True,
                    timeout=2, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                value = result.stdout.strip()
                if result.returncode == 0 and re.fullmatch(r'[0-9a-f]{7,40}', value):
                    self.commit = value
            except Exception:
                self.count('erros_coletor_n')
            while not self._closed.is_set() or not self.pending.empty():
                try:
                    self.pending.get(timeout=.1)
                except queue.Empty:
                    continue
                block_started = time.monotonic()
                self.begin_perf_collection()
                try:
                    row, previous = self._sample(process, psutil, previous, time.monotonic())
                except Exception:
                    self.finish_perf_collection()
                    self.count('erros_coletor_n')
                    continue
                try:
                    row['perf_summary_coleta_anterior'] = self._previous_collection
                    started = time.perf_counter() if self.flags.get('video_diagnostics') is True else None
                    summary = json.dumps(row, separators=(',', ':'))
                    if started is not None:
                        self._previous_summary_serialization_ms = round((time.perf_counter() - started) * 1000, 3)
                    log.info('perf_summary %s', summary)
                    self._write_row(row)
                    ended = time.monotonic()
                    gap = self.finish_perf_collection()
                    self._previous_collection = dict(inicio_s=block_started, fim_s=ended,
                        duracao_ms=round((ended - block_started) * 1000, 3), rtp_gap_durante=gap)
                    self.periodic_block('perf_summary', block_started, ended)
                except Exception:
                    self.finish_perf_collection()
                    self.count('erros_escritor_n')
                    try:
                        self._close_file()
                    except Exception:
                        pass
        except Exception:
            self.count('erros_coletor_n')
        finally:
            try:
                self._close_file()
            except Exception:
                self.count('erros_escritor_n')


def start_performance(enabled, directory, plataforma, loop, receiver=None, sender=None, **kwargs):
    """Disabled path performs no clock/psutil/git/IO/thread calls."""
    if not enabled:
        return None
    diagnostics = None
    try:
        diagnostics = PerformanceDiagnostics(directory, plataforma, **kwargs)
        diagnostics.start(loop, receiver, sender)
        return diagnostics
    except Exception:
        if diagnostics is not None:
            diagnostics.count('erros_coletor_n')
            diagnostics.close()
        return None
