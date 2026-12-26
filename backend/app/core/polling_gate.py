"""Card 539: as telas que perguntam de tempos em tempos (fila e sala de espera) nunca ocupam o pool inteiro.

O excedente espera AQUI, no loop de eventos: sem segurar conexão nem thread. Assim a renovação da autorização das
sessões ativas (a cada 10 s, vale 60 s) e as demais rotas não entram numa fila atrás de centenas de telas.
"""
import asyncio
import os
import re
import weakref

from ..config import settings

_PATHS = re.compile(r'^/(me/queues|reservations/[^/]+/waiting-room)$')
_gates: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[int, asyncio.Semaphore]]' = \
    weakref.WeakKeyDictionary()


def limit() -> int:
    """Metade do pool (mínimo 1). POLLING_MAX_CONCURRENCY ajusta; 0 desliga sem reverter código."""
    try:
        value = int(os.getenv('POLLING_MAX_CONCURRENCY', ''))
    except ValueError:
        value = -1
    return value if value >= 0 else max(1, int(settings.db_pool_max_size) // 2)


def gate_for(method: str, path: str) -> asyncio.Semaphore | None:
    size = limit()
    if method != 'GET' or size <= 0 or not _PATHS.match(path):
        return None
    loop = asyncio.get_running_loop()
    current = _gates.get(loop)
    if current is None or current[0] != size:
        current = _gates[loop] = (size, asyncio.Semaphore(size))
    return current[1]
