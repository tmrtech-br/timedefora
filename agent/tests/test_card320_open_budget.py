"""Orçamento externo exercitado junto da mídia real, sem PSN ou hardware."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import pytest
import pytest_asyncio

from consoleagent import links
from remoteplay.psn import accounts, connection, media
from pyremoteplay.receiver import AVReceiver
from test_bug0068_psn_transport import negotiated, PeerQueue, PEER
from test_psn_revisao import psn_target


@pytest_asyncio.fixture
async def accelerated(monkeypatch):
    # Avança apenas o relógio do loop: timeouts e entregas conservam todos os
    # segundos simulados, sem transformar a margem de 1 s em milissegundos reais.
    loop = asyncio.get_running_loop()
    now = [loop.time()]
    monkeypatch.setattr(loop, 'time', lambda: now[0])
    async def tick():
        while True:
            await asyncio.sleep(0)
            now[0] += .01
    ticker = asyncio.create_task(tick())
    try:
        yield
    finally:
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)


@pytest.fixture
def offline(monkeypatch):
    @asynccontextmanager
    async def client(**kwargs):
        yield NS()
    monkeypatch.setattr('httpx.AsyncClient', client)
    async def token(*args):
        return 'offline'
    monkeypatch.setattr(accounts, 'shared_store', lambda path: NS(access_token=token))
    monkeypatch.setattr('pyremoteplay.controller.Controller',
                        lambda session: NS(start=lambda: None, stop=lambda: None))


@pytest.mark.asyncio
@pytest.mark.parametrize('stages,video', [(0, 25), (50, 28), (55, 29)])
async def test_slow_stages_leave_full_video_window(monkeypatch, negotiated, accelerated, offline, stages, video):
    class Receiver(AVReceiver):
        latest_video = None

    udp = PeerQueue()
    @asynccontextmanager
    async def opened(client, token, receiver, progress, **kwargs):
        await asyncio.sleep(stages)
        async def deliver():
            await asyncio.sleep(video)
            udp.queue.put_nowait((b'frame', PEER))
        delivery = asyncio.create_task(deliver())
        try:
            async with media.open_ps4_media(udp, dict(addr=PEER[0], port=PEER[1]), {}, {},
                                            None, b'id', receiver, progress=progress) as session:
                yield session
        finally:
            delivery.cancel()
            await asyncio.gather(delivery, return_exceptions=True)

    monkeypatch.setattr(connection, 'open_ps4_connection', opened)
    link = links.PsnLink()
    link.receiver = Receiver()
    try:
        await link._connect_remote(psn_target())
        assert link.receiver.latest_video == b'frame'
        assert not link._connection.done()
    finally:
        await link._stop_remote()


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['cancel', 'disconnect'])
async def test_open_wait_remains_cancellable(monkeypatch, offline, action):
    entered, exited = asyncio.Event(), asyncio.Event()
    @asynccontextmanager
    async def opened(*args, **kwargs):
        try:
            entered.set()
            await asyncio.Future()
            yield
        finally:
            exited.set()
    monkeypatch.setattr(connection, 'open_ps4_connection', opened)
    link = links.PsnLink()
    task = asyncio.create_task(link._open_owned(psn_target()))
    await entered.wait()
    if action == 'cancel':
        task.cancel()
    else:
        await link._stop_remote()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert exited.is_set() and link._connection is None
    with connection.reserve_ps4_account(psn_target().psn_account_id):
        pass


def test_attempt_budget_uses_remaining_job_time(monkeypatch):
    now = [1000.]
    monkeypatch.setattr(links.time, 'monotonic', lambda: now[0])
    link = links.PsnLink()
    link.set_connect_deadline(1255.)
    assert link._open_timeout('PS4') == 90
    now[0] += 90 + 8 + 15
    assert link._open_timeout('PS4') == 90
    now[0] += 90 + 8 + 30
    assert link._open_timeout('PS4') == 6
    now[0] = 1247.
    with pytest.raises(links.LinkError) as error:
        link._open_timeout('PS4')
    assert error.value.retryable is False
    assert link._open_timeout('PS5') == 70


def test_runtime_shares_255_seconds_and_does_not_sleep_past_budget(monkeypatch):
    from consoleagent.runtime import ConsoleRuntime, Deps, Job, Fail
    from test_psn_revisao import FlakyPsnLink, cfg

    now = [1000.]
    monkeypatch.setattr(links.time, 'monotonic', lambda: now[0])
    budgets, gaps = [], []
    class Slow(FlakyPsnLink):
        set_connect_deadline = links.PsnLink.set_connect_deadline
        _open_timeout = links.PsnLink._open_timeout
        def start(self, target, sleep=None):
            self.starts += 1
            budget = self._open_timeout('PS4')
            budgets.append(budget)
            now[0] += budget + 8  # negociação e encerramento no pior caso
            raise links.LinkError('Sem vídeo')

    def sleep(seconds):
        gaps.append(seconds)
        now[0] += seconds

    link = Slow(10)
    rt = ConsoleRuntime(cfg(psn_connect_attempts=5), Deps(link=link, sleep=sleep))
    with pytest.raises(Fail, match='Prazo total'):
        rt._bringup(psn_target(), Job('connect', None))
    assert budgets == [90, 90, 6]
    assert gaps == [15, 30]
    assert now[0] == 1255
