"""Renovação periódica com relógio simulado; sem console, PSN ou credenciais."""
import asyncio
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from consoleagent import operational_lease as local
from consoleagent import lease_renewal


@pytest.mark.asyncio
@pytest.mark.parametrize('transient_failure', [False, True])
async def test_owned_client_construction_keeps_loop_responsive(monkeypatch, tmp_path, transient_failure):
    guard = local.LeaseGuard(tmp_path)
    grant = dict(generation=1, console_id='console', agent_id='agent', binding='b'*64,
                 resources=['physical:00000000-0000-0000-0000-000000000001'], expires_at=time.time()+30)
    guard.accept(grant)
    started, heartbeat = threading.Event(), threading.Event()
    responsive, closed, requests = [], [], []
    loop_thread = threading.get_ident()

    class SlowClient:
        def __init__(self, **kwargs):
            # Keep HTTPX's TLS verification and environment/proxy defaults intact.
            assert kwargs == {'timeout': 3}
            started.set()
            responsive.append(heartbeat.wait(1))
            assert threading.get_ident() != loop_thread

        async def __aenter__(self):
            assert threading.get_ident() == loop_thread
            return self

        async def __aexit__(self, *args):
            closed.append(True)

        async def post(self, url, **kwargs):
            requests.append((url, kwargs))
            if transient_failure:
                raise httpx.ConnectError('temporary outage')
            return SimpleNamespace(status_code=200, json=lambda: {
                'operational_lease': {**grant, 'expires_at': grant['expires_at']+30}})

    async def tick():
        while not started.is_set():
            await asyncio.sleep(0)
        heartbeat.set()

    monkeypatch.setattr(lease_renewal.httpx, 'AsyncClient', SlowClient)
    cfg = SimpleNamespace(api_url='https://backend.invalid/', agent_token='synthetic')
    ticker = asyncio.create_task(tick())
    try:
        result = await lease_renewal.refresh_once(cfg, guard, 'console', {'session_id': 'session'})
        assert result is (not transient_failure)
        assert responsive == [True]
        assert closed == [True]
        assert requests == [(cfg.api_url + 'agents/operational-leases/renew', {
            'headers': {'Authorization': 'Bearer synthetic'},
            'json': {**{k: grant[k] for k in ('generation', 'console_id', 'binding')},
                     'operation': {'session_id': 'session'}},
        })]
        assert guard.live('console')
        if transient_failure:
            assert guard.snapshot('console')['expires_at'] == grant['expires_at']
    finally:
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)
        guard.finish(grant, confirmed=True)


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
