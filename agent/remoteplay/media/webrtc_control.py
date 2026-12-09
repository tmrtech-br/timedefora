# SPDX-License-Identifier: AGPL-3.0-only
"""Fila isolada de comandos recebidos por DataChannel WebRTC.

O DataChannel herda o controle de acesso da oferta WebRTC (session_id, input token
validado no backend). Nenhum botão de outro console é acessado.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Callable
from consoleagent.input_timing import InputTiming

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
    def __init__(self, callback: Callable[[dict], object], *, max_rate=120, max_queue=64, control_trace=None, performance=None):
        self.performance = performance
        self.control_trace = control_trace
        self.trace_export_error = False
        if control_trace is not None:
            import os
            from pathlib import Path
            self.trace_directory = os.environ.get('CONTROL_TRACE_DIR') or str(
                Path(__file__).resolve().parents[3] / 'output' / 'control-traces')
        self.callback = callback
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
            self.worker = asyncio.create_task(self._consume())
            if self.control_trace is not None:
                from consoleagent.media_telemetry import report_control
                self.trace_reporter = asyncio.create_task(report_control(self.control_trace))
        return self

    def submit(self, raw: str | bytes) -> bool:
        if self.closed:
            return False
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

    def _expire(self):
        now = time.monotonic()
        for (kind, name), received_at in list(self.control_received.items()):
            if now - received_at >= .35:
                self._write({'type': kind, 'name': name, **({'value': 0} if kind == 'axis' else {'pressed': False})})

    def _neutral(self):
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
                    await asyncio.to_thread(self._expire)
                    continue
                # MEL-0132: limite de lotes por prazo monotônico. Dormir um intervalo fixo
                # após cada lote custava ~15,6 ms no Windows (resolução do relógio do
                # asyncio) e limitava o real a ~64 lotes/s. Só espera o que falta e
                # nunca dorme por menos de 2 ms, onde o ganho seria menor que a granularidade.
                wait = min_gap - (time.monotonic() - last_start)
                if wait > .002:
                    # time.sleep numa thread tem resolução ~1 ms no Windows (Python >= 3.11);
                    # asyncio.sleep arredonda para ~15,6 ms.
                    await asyncio.to_thread(time.sleep, wait)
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
                    await asyncio.to_thread(self._apply_batch, commands)
                finally:
                    for _ in range(count):
                        self.queue.task_done()
        finally:
            # Não cancelar to_thread: a escrita anterior deve terminar ANTES
            # da neutralização e da instalação da próxima conexão.
            await asyncio.to_thread(self._neutral)
            while not self.queue.empty():
                self.queue.get_nowait()
                self.queue.task_done()
            self.pending.clear()
            await self._finish_trace()

    async def stop(self):
        self.closed = True
        if self.control_trace is not None:
            self.control_trace.close()
        if self.worker:
            await asyncio.shield(self.worker)
            self.worker = None

        await self._finish_trace()

    async def _finish_trace(self):
        if self.trace_reporter is not None:
            self.trace_reporter.cancel()
            await asyncio.gather(self.trace_reporter, return_exceptions=True)
            self.trace_reporter = None
        if self.control_trace is not None:
            try:
                await asyncio.to_thread(self.control_trace.export, self.trace_directory)
            except OSError:
                self.trace_export_error = True
