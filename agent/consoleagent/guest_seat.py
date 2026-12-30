"""Ciclo privado do assento adicional PS5; desativado sem autorização local."""
import asyncio
import threading
import time

from .links import GuestInputUncertain, GuestPad


class GuestSeatError(RuntimeError):
    pass


class GuestSeat:
    def __init__(self, control, stream, controller, on_loss, *, enabled=False):
        if enabled is not True or getattr(control, 'platform', None) != 'PS5':
            raise GuestSeatError('Segundo assento desabilitado.')
        self.control, self.stream, self.controller = control, stream, controller
        self.on_loss = on_loss
        self.state = 'idle'
        self.pad = None
        self._monitor = None
        self._lock = asyncio.Lock()
        self._reported = False
        self._loop = None
        self.neutral_sent = False
        self.loss_reason = None

    def _notify_input_failure(self):
        if self._loop is not None:
            self._loop.call_soon_threadsafe(lambda: asyncio.create_task(self._lost('input_failure')))

    async def _lost(self, reason):
        async with self._lock:
            if self.state not in ('active', 'opening'):
                return
            self.state = 'lost'
            self.loss_reason = reason
            when = time.monotonic()
        neutral = False
        if self.pad is not None:
            try:
                await asyncio.to_thread(self.pad.neutralize)
                neutral = True
            except GuestInputUncertain:
                pass
        self.neutral_sent = neutral
        if not self._reported:
            self._reported = True
            await asyncio.to_thread(self.on_loss, reason, when, neutral)

    async def _watch(self):
        reason = await self.control.wait_guest_loss()
        await self._lost(reason if reason in ('seat_dropped', 'reader_lost') else 'seat_lost')

    async def open(self, primary_id, guest_id, timeout):
        if (not isinstance(primary_id, bytes) or not isinstance(guest_id, bytes)
                or len(primary_id) != 8 or len(guest_id) != 8 or primary_id == guest_id):
            raise GuestSeatError('Contas do titular e do convidado inválidas ou iguais.')
        async with self._lock:
            if self.state != 'idle':
                raise GuestSeatError('Assento já utilizado nesta conexão.')
            self.state = 'opening'
            self._loop = asyncio.get_running_loop()
        try:
            await self.control.request_guest(guest_id, timeout)
            # Decisão do coordenador: B primeiro e, em seguida, A.
            self.stream.send_controller_connection(1, True)
            self.stream.send_controller_connection(0, True)
            self.pad = GuestPad(self.controller, on_uncertain=self._notify_input_failure,
                                require_full_neutral=True, accepted=lambda: self.control.seat_accepted)
            await asyncio.to_thread(self.pad.neutralize)
            self.pad.activate()
            async with self._lock:
                if not self.control.seat_accepted:
                    raise GuestSeatError('Assento caiu durante o preparo.')
                self.state = 'active'
                self._monitor = asyncio.create_task(self._watch())
            return self.pad
        except BaseException:
            await self._lost('prepare_failure')
            raise

    async def close(self, timeout, neutralize_primary):
        async with self._lock:
            if self.state != 'active':
                raise GuestSeatError('Assento indisponível para saída normal.')
            self.state = 'closing'
            monitor = self._monitor
            if monitor is not None:
                monitor.cancel()
        if monitor is not None:
            await asyncio.gather(monitor, return_exceptions=True)
        failures = []
        for neutralize in (self.pad.neutralize, neutralize_primary):
            try:
                await asyncio.to_thread(neutralize)
            except Exception as error:
                failures.append(error)
        try:
            await self.control.leave_guest(timeout)
            self.stream.send_controller_connection(1, False)
        except Exception as error:
            failures.append(error)
        if failures:
            async with self._lock:
                self.state = 'lost'
            if not self._reported:
                self._reported = True
                # O chamador do stop pode deter o lock do runtime; nunca aguardar
                # um callback que precise desse mesmo lock no loop do transporte.
                threading.Thread(target=self.on_loss,
                                 args=('cleanup_failure', time.monotonic(), False), daemon=True).start()
            raise GuestSeatError('Saída ou neutralização não confirmada.') from None
        async with self._lock:
            self.state = 'closed'

    async def clear_for_recovery(self, timeout):
        """Só repete após limpeza local e saída confirmada do pedido anterior."""
        async with self._lock:
            normal = (self.loss_reason == 'input_failure' and self.neutral_sent
                      and self.control.seat_accepted is True)
            dropped = self.loss_reason == 'seat_dropped'
            if self.state != 'lost' or not (normal or dropped):
                raise GuestSeatError('Assento anterior não pode ser limpo com segurança.')
            self.state = 'closing'
            monitor = self._monitor
            if monitor is not None:
                monitor.cancel()
        if monitor is not None:
            await asyncio.gather(monitor, return_exceptions=True)
        try:
            if dropped:
                await self.control.leave_guest(timeout, allow_lost=True)
            else:
                await self.control.leave_guest(timeout)
            self.stream.send_controller_connection(1, False)
        except BaseException:
            async with self._lock:
                self.state = 'lost'
            raise
        async with self._lock:
            self.state = 'closed'
