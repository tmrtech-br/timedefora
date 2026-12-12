"""BUG-0078: ledger PostgreSQL descartável → HTTP → agente sem hardware."""
import time
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import diagnostic_worker as worker
from app.core import endpoint_http
from app.core import timeutil
from app.core.db import insert, tx
from app.core.errors import conflict
from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.services import operational_leases as leases
from app.services.consoles import console_ref
from test_ps5_selection import selected_world


@pytest.fixture
def diagnostic_transport(selected_world, monkeypatch, tmp_path):
    from consoleagent import server, operational_lease as local
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import Deps

    monkeypatch.setattr(local, 'time', SimpleNamespace(time=lambda: timeutil.now().timestamp(), monotonic=time.monotonic))
    guard = local.LeaseGuard(tmp_path)
    monkeypatch.setattr(server, 'LeaseGuard', lambda: guard)

    class Link:
        kind = 'direct'
        running = False

        def stop(self):
            self.running = False

    app = server.create_app(AgentConfig('unused', 'synthetic', 'synthetic'), deps=Deps(link=Link()))
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='lan' where console_id=%s",
                     (selected_world['console']['id'],))
        conn.execute("update console_agents set endpoint_url='https://agent.invalid',outbound_token_enc=%s where id=%s",
                     (leases.security.encrypt('synthetic'), selected_world['agent']['id']))
    with TestClient(app) as client:
        monkeypatch.setattr(endpoint_http, 'get', lambda url, **kw: client.get('/', headers=kw['headers']))

        def post(url, **kw):
            return client.post(url.removeprefix('https://agent.invalid'), json=kw['json'], headers=kw['headers'])

        monkeypatch.setattr(endpoint_http, 'post', post)
        yield selected_world, NativePsnOrLanRemotePlayAdapter(), post
        for slot in list(guard.slots.values()):
            guard.finish(slot['grant'], confirmed=True)


def running(w):
    with tx() as conn:
        return insert(conn, 'console_diagnostic_runs', dict(console_id=w['console']['id'],
                      requested_by=w['owner']['id'], status='running', started_at=timeutil.now()))


def open_lease(w, adapter):
    with tx() as conn:
        ref = console_ref(conn, w['console']['id'])
    # Establish ownership explicitly; status is now a read-only operation.
    leases.for_dispatch(ref, 'console/prepare')
    adapter.get_stream_status(ref, '')


@pytest.mark.parametrize('outcome', ['completed', 'failed', 'cancelled'])
def test_worker_releases_with_receipt_and_next_diagnostic_works(diagnostic_transport, monkeypatch, outcome):
    w, adapter, post = diagnostic_transport
    monkeypatch.setattr(worker, '_principal', lambda *args: object())

    def batch(*args, **kwargs):
        open_lease(w, adapter)
        if outcome == 'cancelled':
            with tx() as conn:
                conn.execute("update console_diagnostic_runs set status='cancelling' where id=%s", (kwargs['run_id'],))
            raise conflict('diagnostic_cancelled', 'cancelado')
        if outcome == 'failed':
            raise RuntimeError('falha de diagnóstico simulada')

    monkeypatch.setattr(worker, 'run_diagnostic_batch', batch)
    generations = []
    for attempt in range(2):
        job = running(w)
        monkeypatch.setattr(worker, '_claim', lambda: job)
        assert worker.process_one()
        with tx() as conn:
            assert conn.execute('select status from console_diagnostic_runs where id=%s', (job['id'],)).fetchone()['status'] == outcome
            row = conn.execute('select generation,released_at from operational_leases where diagnostic_run_id=%s', (job['id'],)).fetchone()
            assert row['released_at'] is not None
            assert not conn.execute('select 1 from operational_lease_resources').fetchone()
            generations.append(row['generation'])
    assert generations[1] > generations[0]


@pytest.mark.parametrize('failure', ['offline', 'lost_receipt'])
def test_preexisting_expired_lease_requires_receipt_then_recovers(diagnostic_transport, monkeypatch, failure):
    w, adapter, post = diagnostic_transport
    job = running(w)
    open_lease(w, adapter)
    with tx() as conn:
        conn.execute("update console_diagnostic_runs set status='failed',finished_at=clock_timestamp() where id=%s", (job['id'],))
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '10 minutes'")

    def failed_post(url, **kw):
        if failure == 'offline':
            raise httpx.ConnectError('agente offline')
        response = post(url, **kw)
        body = response.json()
        body['data'].pop('operational_cleanup', None)
        return SimpleNamespace(status_code=response.status_code, json=lambda: body)

    monkeypatch.setattr(endpoint_http, 'post', failed_post)
    assert not leases.recover_diagnostics(w['console']['id'])
    with tx() as conn:
        assert conn.execute('select released_at from operational_leases').fetchone()['released_at'] is None
        assert conn.execute('select 1 from operational_lease_resources').fetchone()
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert leases.recover_diagnostics(w['console']['id'])
    with tx() as conn:
        assert conn.execute('select released_at from operational_leases').fetchone()['released_at'] is not None
    successor = running(w)
    open_lease(w, adapter)
    with tx() as conn:
        assert conn.execute('select 1 from operational_leases where diagnostic_run_id=%s and released_at is null', (successor['id'],)).fetchone()


def test_restarted_worker_finishes_abandoned_run_and_recovers_lease(diagnostic_transport, monkeypatch):
    w, adapter, post = diagnostic_transport
    job = running(w)
    open_lease(w, adapter)
    with tx() as conn:
        conn.execute('update console_diagnostic_runs set started_at=%s where id=%s',
                     (timeutil.now()-timedelta(minutes=21), job['id']))
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 minute'")
    monkeypatch.setattr(leases, '_next_diagnostic_recovery', 0)
    assert worker._claim() is None
    with tx() as conn:
        assert conn.execute('select status from console_diagnostic_runs where id=%s', (job['id'],)).fetchone()['status'] == 'failed'
        assert conn.execute('select released_at from operational_leases').fetchone()['released_at'] is not None
