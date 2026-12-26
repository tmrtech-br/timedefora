"""Card 539: as telas que perguntam de tempos em tempos (fila e sala de espera) nunca ocupam o pool inteiro.

O excedente espera AQUI, no loop de eventos: sem segurar conexão nem thread. Assim a renovação da autorização das
sessões ativas (a cada 10 s, vale 60 s) e as demais rotas não entram numa fila atrás de centenas de telas.

A vez tem prazo: quem não a consegue a tempo é descartado sem executar, para o servidor não gastar vaga respondendo
a tela que já desistiu. A sala de espera (tela com prazo de preparo) passa à frente de "Minhas filas", mas não toma
tudo: havendo "Minhas filas" esperando, a sala segura no máximo todas as vagas menos uma.
"""
import asyncio
import os
import re
import weakref
from collections import deque

from ..config import settings

# Menor que o prazo da tela (15 s, POLL_TIMEOUT_MS).
WAIT_SECONDS = 10.0
_PATHS = re.compile(r'^/(?:me/queues|reservations/[^/]+/(waiting-room))$')


class Gate:
    """Semáforo com duas filas de espera. A prioritária passa à frente, e a normal tem uma vaga garantida enquanto
    houver quem espere nela (com uma vaga só, as duas se revezam). Usado só no loop de eventos."""

    def __init__(self, size: int):
        self._size = self._free = size
        self._urgent_running = 0
        self._urgent: deque[asyncio.Future] = deque()
        self._normal: deque[asyncio.Future] = deque()

    async def acquire(self, urgent: bool, timeout: float) -> bool:
        """True quando ganhou uma vaga (devolver com release); False se o prazo venceu."""
        if self._free > 0:  # só sobra vaga quando ninguém está esperando
            self._free -= 1
            self._urgent_running += urgent
            return True
        queue = self._urgent if urgent else self._normal
        turn = asyncio.get_running_loop().create_future()
        queue.append(turn)
        try:
            await asyncio.wait((turn,), timeout=timeout)
        except asyncio.CancelledError:
            if turn.done():  # ganhou a vaga e foi cancelado em seguida: passa adiante
                self.release(urgent)
            else:
                queue.remove(turn)
            raise
        if turn.done():
            return True
        queue.remove(turn)
        return False

    def release(self, urgent: bool) -> None:
        """Devolve a vaga de um pedido do tipo `urgent`, entregando-a a quem espera."""
        self._urgent_running -= urgent
        if self._urgent and self._normal:
            next_urgent = not urgent if self._size == 1 else self._urgent_running < self._size - 1
        elif self._urgent or self._normal:
            next_urgent = bool(self._urgent)
        else:
            self._free += 1
            return
        self._urgent_running += next_urgent
        (self._urgent if next_urgent else self._normal).popleft().set_result(None)


_gates: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[int, Gate]]' = weakref.WeakKeyDictionary()


def limit() -> int:
    """Metade do pool (mínimo 1). POLLING_MAX_CONCURRENCY ajusta; 0 desliga sem reverter código."""
    try:
        value = int(os.getenv('POLLING_MAX_CONCURRENCY', ''))
    except ValueError:
        value = -1
    return value if value >= 0 else max(1, int(settings.db_pool_max_size) // 2)


def gate_for(method: str, path: str) -> tuple[Gate, bool] | None:
    """(limitador, prioritário) para as rotas limitadas; None para as demais."""
    size = limit()
    match = _PATHS.match(path)
    if method != 'GET' or size <= 0 or not match:
        return None
    loop = asyncio.get_running_loop()
    current = _gates.get(loop)
    if current is None or current[0] != size:
        current = _gates[loop] = (size, Gate(size))
    return current[1], bool(match.group(1))
