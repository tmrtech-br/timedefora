"""Card 539, achados M1 e M2 da revisão do PR 795: a espera do limitador tem prazo e a sala de espera passa à frente.

Sem banco: chama o middleware direto, com um `call_next` de mentira.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app import main as main_module
from app.core import polling_gate

QUEUES = '/me/queues'
ROOM = '/reservations/abc/waiting-room'


def _request(path):
    return SimpleNamespace(method='GET', url=SimpleNamespace(path=path), headers={})


def _call(path, handler):
    async def call_next(_request):
        return await handler()

    return asyncio.ensure_future(main_module.polling_gate_middleware(_request(path), call_next))


async def _ticks():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def one_slot(monkeypatch):
    monkeypatch.setenv('POLLING_MAX_CONCURRENCY', '1')
    monkeypatch.setattr(main_module.settings, 'cors_origins', ['https://site.exemplo'])


def test_espera_pela_vez_tem_prazo_e_o_pedido_nao_roda_depois(monkeypatch):
    monkeypatch.setattr(polling_gate, 'WAIT_SECONDS', 0.05, raising=False)

    async def scenario():
        release, ran = asyncio.Event(), []

        async def holder():
            await release.wait()
            return 'ok'

        async def late():
            ran.append(1)
            return 'ok'

        first = _call(QUEUES, holder)
        await _ticks()
        request = _request(QUEUES)
        request.headers = {'origin': 'https://site.exemplo'}
        response = await asyncio.wait_for(main_module.polling_gate_middleware(request, lambda _r: late()), 2)
        release.set()
        assert await first == 'ok'
        # A vaga volta: o próximo pedido roda normalmente.
        assert await asyncio.wait_for(_call(QUEUES, late), 2) == 'ok'
        return response, ran

    response, ran = asyncio.run(scenario())
    assert response.status_code == 429
    assert response.headers['retry-after'] == '5'
    assert response.headers['access-control-allow-origin'] == 'https://site.exemplo'
    assert response.headers['x-request-id']
    assert json.loads(response.body)['code'] == 'busy'
    assert ran == [1]


def test_sala_de_espera_passa_a_frente_das_filas_paradas():
    async def scenario():
        release, order = asyncio.Event(), []

        def handler(name):
            async def run():
                order.append(name)
                if name == 'ocupa':
                    await release.wait()
                return name

            return run

        calls = [_call(QUEUES, handler('ocupa'))]
        await _ticks()
        for path, name in [(QUEUES, 'fila1'), (QUEUES, 'fila2'), (ROOM, 'sala')]:
            calls.append(_call(path, handler(name)))
            await _ticks()
        release.set()
        await asyncio.wait_for(asyncio.gather(*calls), 2)
        return order

    assert asyncio.run(scenario()) == ['ocupa', 'sala', 'fila1', 'fila2']


def test_pedido_cancelado_na_espera_nao_prende_a_vaga():
    async def scenario():
        release = asyncio.Event()

        async def holder():
            await release.wait()
            return 'ok'

        async def quick():
            return 'ok'

        first = _call(QUEUES, holder)
        await _ticks()
        waiting = _call(ROOM, quick)
        await _ticks()
        release.set()
        await first
        waiting.cancel()  # cancelado no mesmo instante em que ganhou a vaga, ou logo depois
        await asyncio.gather(waiting, return_exceptions=True)
        return await asyncio.wait_for(_call(QUEUES, quick), 2)

    assert asyncio.run(scenario()) == 'ok'
