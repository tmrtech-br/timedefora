"""Card 418: um pico de CPU de 250 ms não pode derrubar o espectador; sobrecarga contínua pode."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from consoleagent.config import AgentConfig
from consoleagent.server import create_app


async def run_monitor(readings, seconds):
    """Roda só o monitor de CPU do espectador com leituras roteirizadas."""
    app = create_app(AgentConfig('unused', 'synthetic', 'synthetic'))
    handler = {f.__name__: f for f in app.router.on_startup + app.router.on_shutdown}
    hub = app.state.spectators
    hub.stop = AsyncMock()
    feed = iter(readings)
    last = [readings[-1]]

    def cpu_percent(interval=None):
        last[0] = next(feed, last[0])
        return last[0]

    healthy = []
    with patch('psutil.cpu_percent', cpu_percent):
        await handler['start_spectator_monitor']()
        try:
            loop = asyncio.get_running_loop()
            end = loop.time() + seconds
            await asyncio.sleep(.35)
            while loop.time() < end:
                healthy.append(hub.healthy())
                await asyncio.sleep(.05)
            kills = hub.stop.await_count
        finally:
            await handler['stop_spectators']()
    return healthy, kills


@pytest.mark.asyncio
async def test_single_cpu_spike_keeps_spectator():
    # A primeira leitura só arma o psutil; depois, um único pico acima de 70%.
    healthy, kills = await run_monitor([0, 30, 30, 30, 30, 95, 30], 2.4)
    assert healthy and all(healthy)
    assert kills == 0


@pytest.mark.asyncio
async def test_sustained_overload_still_cuts_spectator():
    healthy, kills = await run_monitor([0, 30, 30, 30, 95], 4.5)
    assert healthy[-1] is False
    assert kills > 0
