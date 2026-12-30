# SPDX-License-Identifier: AGPL-3.0-only
"""Fila isolada de comandos recebidos por DataChannel WebRTC.

O DataChannel herda o controle de acesso da oferta WebRTC (session_id, input token
validado no backend). Nenhum botão de outro console é acessado.
"""
from __future__ import annotations

import asyncio
import json
import math
import logging
import time
from functools import partial
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from consoleagent.input_timing import InputTiming
from consoleagent.gamepad import GamepadUnavailable

BUTTONS = frozenset(('cross', 'circle', 'square', 'triangle', 'l1', 'r1', 'l2', 'r2',
                     'l3', 'r3', 'options', 'share', 'dpad_up', 'dpad_down',
                     'dpad_left', 'dpad_right'))
AXES = frozenset(('left_x', 'left_y', 'right_x', 'right_y'))


class ControlProtocolError(ValueError):
    pass


def parse_command(data: str | bytes) -> dict:
    if not isinstance(data, (str, bytes)) or len(data) > 512:
        raise ControlProtocolError('Comando WebRTC inválido ou excessivamente grande.')
    try:
        obj = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise ControlProtocolError('Comando WebRTC não é JSON válido.') from exc
    return validate_command(obj)


def validate_command(obj: dict) -> dict:
    if isinstance(obj, dict) and obj.get('type') == 'state':
        seq, axes, buttons = obj.get('seq'), obj.get('axes'), obj.get('buttons')
        if (set(obj) != {'type', 'seq', 'axes', 'buttons'}
                or type(seq) is not int or not 0 < seq <= 2**53
                or not isinstance(axes, dict) or set(axes) != AXES
                or any(type(v) not in (int, float) or not -1 <= v <= 1 or not math.isfinite(v) for v in axes.values())
                or not isinstance(buttons, list) or len(buttons) > len(BUTTONS)
                or any(not isinstance(b, str) or b not in BUTTONS or b == 'touchpad' for b in buttons)):
            raise ControlProtocolError('Estado de controle inválido.')
        return obj
    if not isinstance(obj, dict) or set(obj) - {'type', 'name', 'value', 'pressed', 'seq'}:
        raise ControlProtocolError('Comando WebRTC contém campos não permitidos.')
    kind, name = obj.get('type'), obj.get('name')
    seq = obj.get('seq')
    if seq is not None and (type(seq) is not int or not 0 < seq <= 2**53):
        raise ControlProtocolError('Sequência de controle inválida.')
    if kind == 'button' and isinstance(name, str) and name in BUTTONS and type(obj.get('pressed', True)) is bool and 'value' not in obj:
        return {'type': kind, 'name': name, 'pressed': obj.get('pressed', True), **({'seq': seq} if seq is not None else {})}
    if kind == 'axis' and isinstance(name, str) and name in AXES and type(obj.get('value')) in (int, float) and 'pressed' not in obj:
        value = obj['value']
        if -1 <= value <= 1 and math.isfinite(value):
            value = float(value)
            return {'type': kind, 'name': name, 'value': value, **({'seq': seq} if seq is not None else {})}
    raise ControlProtocolError('Botão ou eixo WebRTC inválido ou bloqueado.')


class ControlChannel:
    """Estado mais recente, memória limitada e um único escritor no pad.

    max_rate limita lotes aplicados/s, sem descartar o último valor. Estados
    completos renovam o lease de 350 ms e reparam perda/reordenação UDP.
    Clientes legados mantêm transições de botão na fila limitada.
    """
    def __init__(self, callback: Callable[[dict], object], *, max_rate=120, max_queue=64, control_trace=None, performance=None, robust_controls=False, allow_guest=False):
        self.robust_controls = robust_controls is True
        self.executor = None
        self.on_failure = None
        self.neutral_failed = False
        self.trace_finished = False
        self.performance = performance
        self.control_trace = control_trace
        self.trace_export_error = False
        if control_trace is not None:
            import os
            from pathlib import Path
            self.trace_directory = os.environ.get('CONTROL_TRACE_DIR') or str(
                Path(__file__).resolve().parents[3] / 'output' / 'control-traces')
        self.callback = callback
        self.allow_guest = allow_guest is True
        self.guest_channel = None
        self.queue = asyncio.Queue(maxsize=max(1, min(max_queue, 64)))
        self.max_rate = max(1, min(max_rate, 120))
        self.closed = False
        self.accepted = self.rejected = 0
        self.trace_reporter = None
        self.worker: asyncio.Task | None = None
        self.last_error = ''
        self.last_seq = {}
        self.pending = {}
        self.applied = {}
        self.control_received = {}
        self.dirty = set()
        self.last_received = time.monotonic()
        self.window = self.last_received
        self.ingress = 0
        self.receive_timing = InputTiming('receive_interval')

    def start(self):
        if not self.worker:
            if self.allow_guest:
                self.guest_channel = ControlChannel(lambda command: self.callback({**command, 'seat': 1}),
                    max_rate=self.max_rate, max_queue=self.queue.maxsize, robust_controls=True).start()
            if self.robust_controls:
                self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='console-input')
            self.worker = asyncio.create_task(self._consume())
            if self.robust_controls:
                self.worker.add_done_callback(self._consumer_done)
            if self.control_trace is not None:
                from consoleagent.media_telemetry import report_control
                self.trace_reporter = asyncio.create_task(report_control(self.control_trace))
        return self

    def _consumer_done(self, task):
        self.closed = True
        error = None if task.cancelled() else task.exception()
        if error is not None or task.cancelled():
            self.last_error = type(error).__name__ if error else 'CancelledError'
            logging.getLogger(__name__).error('control_consumer_stopped error=%s', self.last_error)
            if self.on_failure is not None:
                self.on_failure()

    async def _run(self, function, *args):
        if not self.robust_controls:
            return await asyncio.to_thread(function, *args)
        future = asyncio.get_running_loop().run_in_executor(self.executor, partial(function, *args))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # A running driver write cannot be cancelled. Fence it before neutral.
            await asyncio.shield(future)
            raise

    def submit(self, raw: str | bytes) -> bool:
        if self.closed:
            return False
        if self.allow_guest and isinstance(raw, (str, bytes)) and len(raw) <= 512:
            try:
                selected = json.loads(raw)
            except (ValueError, UnicodeError):
                selected = None
            if isinstance(selected, dict) and 'seat' in selected:
                selected = dict(selected)
                seat = selected.pop('seat')
                if type(seat) is not int or seat not in (0, 1):
                    self.rejected += 1
                    return False
                raw = json.dumps(selected, separators=(',', ':'))
                if seat == 1:
                    if self.guest_channel is None:
                        return False
                    return self.guest_channel.submit(raw)
        now = time.monotonic()
        if self.performance is not None:
            self.performance.safe('control_received', now, self.queue.qsize(), None)
        if now - self.window >= 1:
            self.window, self.ingress = now, 0
        self.ingress += 1
        # Limite de CPU independente do limite de escrita. Abuso encerra o
        # controle e neutraliza em vez de descartar uma soltura silenciosamente.
        if self.ingress > 2000:
            self.closed = True
            self.rejected += 1
            return False
        try:
            command = parse_command(raw)
        except ControlProtocolError:
            self.rejected += 1
            return False
        seq = command.pop('seq', None)
        key = (command['type'], command.get('name', ''))
        if seq is not None:
            if seq <= self.last_seq.get(key, 0):
                return False
            self.last_seq[key] = seq
        if self.control_trace is not None:
            self.control_trace.receive(command, seq)
            command['_trace_seq'] = seq
        self.last_received = now
        command['_received_at'] = now
        if command['type'] == 'state' and self.robust_controls:
            command['_state_seq'] = seq
            previous = self.pending.get(key)
            if previous is not None and set(previous['buttons']) != set(command['buttons']):
                self.pending.pop(key)
        if command['type'] == 'state':
            self.receive_timing.interval(now)
        # Um marcador por eixo/estado: atualizações substituem o conteúdo que
        # ainda não foi consumido. Botões legados preservam as bordas até 64.
        if key in self.pending:
            self.pending[key].clear()
            self.pending[key].update(command)
        else:
            try:
                self.queue.put_nowait(command)
                if command['type'] in ('axis', 'state'):
                    self.pending[key] = command
            except asyncio.QueueFull:
                if self.robust_controls:
                    self.closed = True
                    self.rejected += 1
                    return False
                # Overflow tem no máximo um último valor por controle válido.
                self.pending[key] = command
        self.accepted += 1
        if self.performance is not None:
            self.performance.safe('maximum', 'control_queue_max_n', self.queue.qsize())
        return True

    def _write(self, command):
        key = (command['type'], command['name'])
        value = command.get('value', command.get('pressed'))
        if self.applied.get(key) == value and key not in self.dirty:
            return
        # Guardar também a tentativa: um driver pode falhar após escrever.
        self.applied[key] = value
        try:
            if self.control_trace is not None:
                self.control_trace.context.origin = getattr(self, '_trace_origin', None)
            try:
                if self.performance is not None:
                    received = self.control_received.get(key)
                    self.performance.safe('control_dispatch', received)
                self.callback(command)
            finally:
                if self.performance is not None:
                    self.performance.safe('control_dispatched', received)
                if self.control_trace is not None:
                    self.control_trace.context.origin = None
            self.dirty.discard(key)
        except Exception as exc:
            self.dirty.add(key)
            self.last_error = exc.__class__.__name__

    def _apply_batch(self, commands):
        for command in commands:
            command = dict(command)
            if self.control_trace is not None:
                sequence = command.pop('_trace_seq', None)
                self._trace_origin = sequence
                self.control_trace.applied(command, sequence)
            received_at = command.pop('_received_at', time.monotonic())
            if command['type'] == 'state':
                if self.robust_controls:
                    self._write_state(command, received_at)
                    continue
                buttons = set(command['buttons'])
                known = buttons | {name for kind, name in self.applied if kind == 'button'}
                for name in sorted(known):
                    self.control_received[('button', name)] = received_at
                    self._write({'type': 'button', 'name': name, 'pressed': name in buttons})
                for name, value in command['axes'].items():
                    self.control_received[('axis', name)] = received_at
                    self._write({'type': 'axis', 'name': name, 'value': value})
            else:
                self.control_received[(command['type'], command['name'])] = received_at
                self._write(command)
        if self.control_trace is not None:
            self._trace_origin = None
        self._expire()

    def _write_state(self, command, received_at=None):
        command = {'type': 'state', 'seq': command.get('_state_seq', command.get('seq', 1)),
                   'axes': dict(command['axes']), 'buttons': list(command['buttons'])}
        values = {('axis', name): value for name, value in command['axes'].items()}
        values.update({('button', name): name in command['buttons'] for name in BUTTONS})
        self.applied.update(values)  # failed writes may already have reached the driver
        if received_at is not None:
            self.control_received.update({key: received_at for key in values})
        try:
            if self.control_trace is not None:
                self.control_trace.context.origin = getattr(self, '_trace_origin', None)
            if self.performance is not None:
                self.performance.safe('control_dispatch', received_at)
            self.callback(command)
            self.dirty.difference_update(values)
        except Exception as exc:
            self.last_error = type(exc).__name__
            if isinstance(exc, (PermissionError, GamepadUnavailable)) and not any(values.values()):
                # Revoked session/removed pad already fences input. No peer may
                # be retained forever trying to neutralize a controller it no longer owns.
                self.dirty.difference_update(values)
            else:
                self.dirty.update(values)
        finally:
            if self.control_trace is not None:
                self.control_trace.context.origin = None
            if self.performance is not None:
                self.performance.safe('control_dispatched', received_at)

    def _expire(self):
        now = time.monotonic()
        if self.robust_controls and self.applied:
            expired = {key for key, at in self.control_received.items() if now - at >= .35}
            if expired or self.dirty:
                values = {key: (0 if key[0] == 'axis' else False) if key in expired else value
                          for key, value in self.applied.items()}
                self._write_state({'axes': {name: values.get(('axis', name), 0) for name in AXES},
                                   'buttons': [name for name in BUTTONS if values.get(('button', name))]})
                if not self.dirty:
                    for key in expired:
                        self.control_received.pop(key, None)
            return
        for (kind, name), received_at in list(self.control_received.items()):
            if now - received_at >= .35:
                self._write({'type': kind, 'name': name, **({'value': 0} if kind == 'axis' else {'pressed': False})})

    def _neutral(self):
        if self.robust_controls:
            for _ in range(2):
                self._write_state({'axes': dict.fromkeys(AXES, 0), 'buttons': []})
                if not self.dirty:
                    break
            if self.dirty:
                logging.getLogger(__name__).error('control_neutral_failed error=%s', self.last_error)
            self.neutral_failed = bool(self.dirty)
            return
        for kind, name in list(self.applied):
            self._write({'type': kind, 'name': name, **({'value': 0} if kind == 'axis' else {'pressed': False})})

    async def _consume(self):
        min_gap = 1 / self.max_rate
        last_start = 0.0
        try:
            while not self.closed:
                try:
                    first = await asyncio.wait_for(self.queue.get(), .05)
                except asyncio.TimeoutError:
                    await self._run(self._expire)
                    continue
                # MEL-0132: limite de lotes por prazo monotônico. Dormir um intervalo fixo
                # após cada lote custava ~15,6 ms no Windows (resolução do relógio do
                # asyncio) e limitava o real a ~64 lotes/s. Só espera o que falta e
                # nunca dorme por menos de 2 ms, onde o ganho seria menor que a granularidade.
                wait = min_gap - (time.monotonic() - last_start)
                if wait > .002:
                    # time.sleep numa thread tem resolução ~1 ms no Windows (Python >= 3.11);
                    # asyncio.sleep arredonda para ~15,6 ms.
                    await self._run(time.sleep, wait)
                last_start = time.monotonic()
                commands = [first]
                count = 1
                while not self.queue.empty():
                    commands.append(self.queue.get_nowait())
                    count += 1
                seen = {id(c) for c in commands}
                commands.extend(c for c in self.pending.values() if id(c) not in seen)
                self.pending.clear()
                try:
                    # Um salto para thread por lote, nunca um por eixo.
                    await self._run(self._apply_batch, commands)
                finally:
                    for _ in range(count):
                        self.queue.task_done()
        finally:
            # Não cancelar to_thread: a escrita anterior deve terminar ANTES
            # da neutralização e da instalação da próxima conexão.
            if self.robust_controls:
                self.closed = True
            await self._run(self._neutral)
            while not self.queue.empty():
                self.queue.get_nowait()
                self.queue.task_done()
            self.pending.clear()
            try:
                await self._finish_trace()
            finally:
                if self.executor is not None:
                    self.executor.shutdown(wait=False)
                    self.executor = None

    async def stop(self):
        self.closed = True
        guest_error = None
        if self.guest_channel is not None:
            try:
                await self.guest_channel.stop()
            except Exception as error:
                guest_error = error
        if self.control_trace is not None:
            self.control_trace.close()
        if self.worker:
            if self.robust_controls:
                await asyncio.shield(asyncio.gather(self.worker, return_exceptions=True))
            else:
                await asyncio.shield(self.worker)
            self.worker = None

        await self._finish_trace()
        if self.robust_controls and self.neutral_failed:
            raise RuntimeError('Neutralização do controle não confirmada; conexão preservada.')
        if guest_error is not None:
            raise RuntimeError('Neutralização do segundo controle não confirmada; conexão preservada.') from guest_error

    async def _finish_trace(self):
        if self.robust_controls and self.trace_finished:
            return
        if self.trace_reporter is not None:
            self.trace_reporter.cancel()
            await asyncio.gather(self.trace_reporter, return_exceptions=True)
            self.trace_reporter = None
        if self.control_trace is not None:
            try:
                await self._run(self.control_trace.export, self.trace_directory)
            except OSError:
                self.trace_export_error = True
        self.trace_finished = True
