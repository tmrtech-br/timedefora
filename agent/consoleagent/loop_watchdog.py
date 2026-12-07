"""Watchdog diagnóstico do event loop (desligado por padrão).

Só observa: não reinicia, não encerra, não altera GC, controles, vídeo nem logging.
O loop atualiza um heartbeat monotônico (uma atribuição, sem I/O, sem lock, sem log).
Uma thread vigia, fora do loop, mede a idade do heartbeat e, quando passa de ``threshold``,
registra o início do incidente e as pilhas de todas as threads (``sys._current_frames``),
em 3 marcos (threshold, 0,5 s, 1 s), e o fim com duração e pausas de GC no período.

Por que não ``faulthandler.dump_traceback_later``: ele lê as pilhas das outras threads
sem segurar o GIL; em teste isolado derrubou o processo (``access violation``). Num
agente com sessões pagas isso é inaceitável. Limitação assumida: se outra thread segurar
o GIL por tempo longo, a própria vigia fica parada; o sintoma é ``vigia_atrasada_ms``
alto no início do incidente (e o ``loop_lag`` do perf_diagnostics confirma a parada).
"""
from __future__ import annotations

import gc
import json
import logging
import os
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

LOG = logging.getLogger('consoleagent.loop_watchdog')
FILE_NAME = 'loop-watchdog.log'


class LoopWatchdog:
    def __init__(self, directory, *, threshold=0.2, heartbeat=0.05, poll=0.05, extra_dump_at=(0.5, 1.0),
                 max_incidents=20, cooldown=30.0, max_bytes=5 * 1024 * 1024, context_fn=None):
        if directory is None:
            raise ValueError('LoopWatchdog exige um diretorio.')
        self.path = Path(directory) / FILE_NAME
        self.threshold, self.heartbeat, self.poll = float(threshold), float(heartbeat), float(poll)
        self.extra_dump_at = tuple(extra_dump_at)
        self.max_incidents, self.cooldown, self.max_bytes = int(max_incidents), float(cooldown), int(max_bytes)
        self.context_fn = context_fn
        self.incidents = 0             # incidentes com captura detalhada (limitados por max_incidents/cooldown)
        self.total = 0                 # TODOS os incidentes detectados, inclusive os sem captura
        self.suppressed = 0
        self.max_duration_ms = 0
        self.total_duration_ms = 0
        self.active = False
        self.capped = False
        self._beat_at = 0.0
        self._loop = None
        self._handle = None
        self._file = None
        self._thread = None
        self._psutil = None
        self._stop = threading.Event()
        self._gc = deque(maxlen=64)
        self._gc_start = 0.0
        self._last_end = -1e9

    # ---- ciclo de vida -------------------------------------------------------------
    def start(self, loop):
        if self._thread is not None:
            return self
        self._stop.clear()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                os.replace(self.path, self.path.with_name(FILE_NAME + '.1'))
            try:
                import psutil          # importado fora do incidente; opcional
                self._psutil = psutil
            except Exception:
                self._psutil = None
            self._file = open(self.path, 'ab', buffering=0)
            self._loop = loop
            self._beat_at = time.monotonic()
            gc.callbacks.append(self._on_gc)
            self._write({'ev': 'start', 'threshold_ms': int(self.threshold * 1000)})
            self._thread = threading.Thread(target=self._watch, name='loop-watchdog', daemon=True)
            self._thread.start()
            self._beat()
        except Exception:
            self._rollback()
            raise
        return self

    def _rollback(self):
        self._stop.set()
        try:
            gc.callbacks.remove(self._on_gc)
        except ValueError:
            pass
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(2)
        f, self._file = self._file, None
        if f is not None:
            f.close()

    def stop(self):
        self._stop.set()
        handle, self._handle = self._handle, None
        if handle is not None:
            handle.cancel()
        try:
            gc.callbacks.remove(self._on_gc)
        except ValueError:
            pass
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(2)
            if thread.is_alive():          # vigia presa: nao escrever/fechar concorrendo com ela
                return
        f, self._file = self._file, None
        if f is not None:
            try:
                if not self.capped:
                    f.write((json.dumps({'ev': 'stop', 'incidents': self.incidents, 'total': self.total,
                                         'suppressed': self.suppressed, 'max_duration_ms': self.max_duration_ms,
                                         'total_duration_ms': self.total_duration_ms}) + '\n').encode())
            except Exception:
                pass
            finally:
                f.close()

    # ---- no event loop (barato: sem I/O, sem lock, sem log) ----------------------------
    def _beat(self):
        if self._stop.is_set():
            return
        self._beat_at = time.monotonic()
        try:
            self._handle = self._loop.call_later(self.heartbeat, self._beat)
        except RuntimeError:               # loop ja fechado antes do stop()
            self._handle = None

    def _on_gc(self, phase, info):
        # Sem log e sem alocação relevante: uma tupla num buffer circular.
        if phase == 'start':
            self._gc_start = time.monotonic()
        elif phase == 'stop':
            self._gc.append((self._gc_start, info.get('generation'), time.monotonic() - self._gc_start,
                             info.get('collected')))

    # ---- thread vigia ----------------------------------------------------------------
    def _write(self, record, *, raw=None):
        f = self._file
        if f is None:
            return
        try:
            if f.tell() >= self.max_bytes:
                if not self.capped:
                    self.capped = True
                    f.write(b'{"ev":"arquivo_cheio"}\n')
                return
            if raw is None:
                raw = json.dumps({'t': round(time.monotonic(), 3), **record}, separators=(',', ':')) + '\n'
            f.write(raw.encode('utf-8', 'replace'))
        except Exception:
            pass

    def _threads_cpu(self):
        if self._psutil is None:
            return None
        try:
            names = {t.native_id: t.name for t in threading.enumerate()}
            return {names.get(t.id, str(t.id)): round(t.user_time + t.system_time, 2)
                    for t in self._psutil.Process().threads()}
        except Exception:
            return None

    def _dump(self, n, mark_ms, age):
        names = {t.ident: t.name for t in threading.enumerate()}
        me = threading.get_ident()
        parts = [json.dumps({'ev': 'dump', 'n': n, 'alvo_ms': mark_ms, 'idade_heartbeat_ms': int(age * 1000),
                             'ao_vivo': True}, separators=(',', ':')) + '\n']
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            parts.append('Thread %s (%s):\n%s' % (ident, names.get(ident, '?'), ''.join(traceback.format_stack(frame))))
        self._write(None, raw=''.join(parts))

    def _watch(self):
        start = None
        done = set()
        peak = 0.0
        last_poll = time.monotonic()
        quiet = None                   # motivo da supressao do incidente em curso (sem captura detalhada)
        quiet_dumped = False
        while not self._stop.wait(self.poll):
            now = time.monotonic()
            gap, last_poll = now - last_poll, now
            age = now - self._beat_at
            if start is None:
                if age < self.threshold:
                    continue
                # A contagem NUNCA e suprimida; so a captura detalhada obedece a limite e cooldown.
                self.total += 1
                if self.incidents >= self.max_incidents or now - self._last_end < self.cooldown:
                    quiet = 'limite' if self.incidents >= self.max_incidents else 'cooldown'
                    quiet_dumped = False
                    self.suppressed += 1
                    start, peak, done = now - age, age, set()
                    self.active = True
                    continue
                quiet = None
                self.incidents += 1
                start, peak, done = now - age, age, {0.0}
                self.active = True
                rec = {'ev': 'incidente_inicio', 'n': self.incidents, 'idade_heartbeat_ms': int(age * 1000),
                       'vigia_atrasada_ms': max(0, int((gap - self.poll) * 1000)), 'cpu_threads_s': self._threads_cpu()}
                if self.context_fn is not None:
                    try:
                        rec['contexto'] = self.context_fn()
                    except Exception:
                        rec['contexto'] = 'erro'
                self._write(rec)
                self._dump(self.incidents, int(self.threshold * 1000), age)
                continue
            peak = max(peak, age)
            if age < self.threshold:
                end = time.monotonic()
                duration_ms = int((end - start) * 1000)
                self.max_duration_ms = max(self.max_duration_ms, duration_ms)
                self.total_duration_ms += duration_ms
                if quiet is not None:
                    self._write({'ev': 'incidente_suprimido', 'motivo': quiet, 'total': self.total,
                                 'duracao_ms': duration_ms, 'pico_idade_ms': int(peak * 1000)})
                else:
                    overlap = [(round(s - start, 3), g, round(d * 1000, 1), c) for s, g, d, c in list(self._gc)
                               if s + d >= start and s <= end]
                    self._write({'ev': 'incidente_fim', 'n': self.incidents, 'duracao_ms': duration_ms,
                                 'pico_idade_ms': int(peak * 1000), 'gc_no_periodo': overlap})
                if quiet is None:
                    self._last_end = end        # so incidentes capturados reiniciam o cooldown
                self.active, start, quiet = False, None, None
                continue
            if quiet is not None:
                # Incidente grave durante o cooldown: uma unica captura (a 1 s) para nao perder a pilha.
                if quiet == 'cooldown' and not quiet_dumped and age >= 1.0:
                    quiet_dumped = True
                    self._dump(self.incidents, 1000, age)
                continue
            for mark in self.extra_dump_at:
                if age >= mark and mark not in done:
                    done.add(mark)
                    self._dump(self.incidents, int(mark * 1000), age)
