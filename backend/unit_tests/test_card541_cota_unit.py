"""Card 541: a prioridade da sala de espera não pode deixar "Minhas filas" sem vaga.

Sem banco: chama o middleware direto, com um `call_next` de mentira. Três vagas, como no pool de 6.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app import main as main_module
from app.core import polling_gate

QUEUES = '/me/queues'
ROOM = '/reservations/abc/waiting-room'


async def _get(path, handler):
    async def call_next(_request):
        await handler()
        return SimpleNamespace(status_code=200)

    request = SimpleNamespace(method='GET', url=SimpleNamespace(path=path), headers={})
    return (await main_module.polling_gate_middleware(request, call_next)).status_code


async def _ticks():
    for _ in range(10):
        await asyncio.sleep(0)


class Board:
    """Pedidos que só terminam quando o teste manda, para ver quem ocupa as vagas."""

    def __init__(self):
        self.running, self.tasks = {}, []

    async def send(self, path, name):
        async def handler():
            done = self.running[name] = asyncio.Event()
            await done.wait()
            del self.running[name]

        self.tasks.append(asyncio.ensure_future(_get(path, handler)))
        await _ticks()

    async def finish(self, name):
        self.running[name].set()
        await _ticks()

    async def drain(self):
        while self.running:
            await self.finish(next(iter(self.running)))
        return await asyncio.wait_for(asyncio.gather(*self.tasks), 2)


@pytest.fixture(autouse=True)
def slots(monkeypatch):
    monkeypatch.setenv('POLLING_MAX_CONCURRENCY', '3')


def test_onze_salas_sem_parar_nao_deixam_minhas_filas_so_com_429(monkeypatch):
    """A medição do card em escala de tempo 1/10: salas perguntando sem folga e a fila chegando no meio."""
    monkeypatch.setattr(polling_gate, 'WAIT_SECONDS', 3.0)

    async def scenario():
        stop = asyncio.Event()

        async def room():
            answers = []
            while not stop.is_set():
                answers.append(await _get(ROOM, lambda: asyncio.sleep(0.12)))
            return answers

        rooms = [asyncio.ensure_future(room()) for _ in range(11)]
        await asyncio.sleep(0.3)
        queues = await asyncio.wait_for(
            asyncio.gather(*[_get(QUEUES, lambda: asyncio.sleep(0.015)) for _ in range(10)]), 10)
        stop.set()
        return queues, [status for answers in await asyncio.gather(*rooms) for status in answers]

    queues, rooms = asyncio.run(scenario())
    assert queues == [200] * 10
    assert rooms and set(rooms) == {200}


def test_com_fila_esperando_a_sala_fica_com_duas_vagas_e_a_fila_com_uma():
    async def scenario():
        board = Board()
        for n in range(6):
            await board.send(ROOM, f'sala{n}')
        assert set(board.running) == {'sala0', 'sala1', 'sala2'}  # sem fila esperando, a sala usa as três
        await board.send(QUEUES, 'fila0')
        await board.send(QUEUES, 'fila1')

        await board.finish('sala0')
        assert set(board.running) == {'sala1', 'sala2', 'fila0'}
        await board.finish('sala1')  # a fila já tem a vaga dela: a próxima é da sala
        assert set(board.running) == {'sala2', 'fila0', 'sala3'}
        await board.finish('fila0')
        assert set(board.running) == {'sala2', 'sala3', 'fila1'}
        await board.finish('fila1')  # acabou a fila: a sala volta a usar as três
        assert set(board.running) == {'sala2', 'sala3', 'sala4'}
        return await board.drain()

    assert set(asyncio.run(scenario())) == {200}


def test_com_uma_vaga_so_sala_e_fila_se_revezam(monkeypatch):
    monkeypatch.setenv('POLLING_MAX_CONCURRENCY', '1')

    async def scenario():
        board, order = Board(), []
        await board.send(ROOM, 'sala0')
        for path, name in [(ROOM, 'sala1'), (ROOM, 'sala2'), (QUEUES, 'fila0'), (QUEUES, 'fila1')]:
            await board.send(path, name)
        while board.running:
            (name,) = board.running
            order.append(name)
            await board.finish(name)
        await board.drain()
        return order

    assert asyncio.run(scenario()) == ['sala0', 'fila0', 'sala1', 'fila1', 'sala2']
