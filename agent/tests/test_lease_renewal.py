"""Renovação periódica com relógio simulado; sem console, PSN ou credenciais."""
import time
from types import SimpleNamespace

import httpx
import pytest

from consoleagent import operational_lease as local
from consoleagent import lease_renewal


@pytest.mark.asyncio
async def test_one_hour_session_short_outage_then_backend_stopped(monkeypatch, tmp_path):
    clock = [time.time()]
    monkeypatch.setattr(local, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    guard = local.LeaseGuard(tmp_path)
    grant = dict(generation=1, console_id='console', agent_id='agent', binding='b'*64,
                 resources=['physical:00000000-0000-0000-0000-000000000001'], expires_at=clock[0]+60)
    guard.accept(grant)
    attempts = []
    class Backend:
        async def post(self, url, **kwargs):
            attempts.append(kwargs['json'])
            if len(attempts) in (3, 4):
                raise httpx.ConnectError('queda curta simulada')
            return SimpleNamespace(status_code=200, json=lambda: {
                'operational_lease': {**grant, 'expires_at': clock[0]+60}})
    cfg = SimpleNamespace(api_url='https://backend.invalid', agent_token='synthetic')
    for _ in range(360):
        clock[0] += 10
        await lease_renewal.refresh_once(cfg, guard, 'console', {'session_id': 'session'}, client=Backend())
        assert guard.live('console')
    assert len(attempts) == 360  # WebRTC não precisa fazer chamadas ao backend.
    clock[0] += 61  # backend parado: nenhuma nova concessão
    assert not guard.live('console')
    guard.finish(grant, confirmed=True)


@pytest.mark.asyncio
async def test_denial_never_extends_deadline(monkeypatch, tmp_path):
    clock = [time.time()]
    monkeypatch.setattr(local, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    guard = local.LeaseGuard(tmp_path)
    grant = dict(generation=1, console_id='console', agent_id='agent', binding='b'*64,
                 resources=['physical:00000000-0000-0000-0000-000000000001'], expires_at=clock[0]+60)
    guard.accept(grant)
    class Denied:
        async def post(self, *a, **kw):
            return SimpleNamespace(status_code=409)
    assert not await lease_renewal.refresh_once(SimpleNamespace(api_url='unused', agent_token='synthetic'),
                                              guard, 'console', {}, client=Denied())
    clock[0] += 61
    assert not guard.live('console')
    guard.finish(grant, confirmed=True)
