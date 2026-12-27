"""Concorrência e evidência com PostgreSQL descartável e agente simulado."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace

import httpx
import pytest

from app.core import endpoint_http
from app.core.db import insert, tx
from app.core.errors import AppError
from app.gamebridge.contract import AdapterError
from app.services import operational_leases as leases, recovery
from app.services.consoles import console_ref
from test_preparation_lease_cleanup import diagnostic_transport, open_preparation, reservation
from test_ps5_selection import selected_world


def pending(world, adapter):
    r = reservation(world)
    prep, ref, lease = open_preparation(world, r, adapter)
    with tx() as conn:
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
    return r, prep, lease


def receipt(prep):
    with tx() as conn:
        return conn.execute('select * from preparation_cleanup_receipts where preparation_id=%s',
                            (prep['id'],)).fetchone()


def test_two_simultaneous_cleanups_are_idempotent(diagnostic_transport, monkeypatch):
    world, adapter, post = diagnostic_transport
    r, prep, lease = pending(world, adapter)
    barrier = Barrier(2)

    def concurrent_post(url, **kwargs):
        barrier.wait(timeout=10)
        return post(url, **kwargs)

    monkeypatch.setattr(endpoint_http, 'post', concurrent_post)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: leases.cleanup_preparation(lease['generation'], r['id']), range(2)))
    assert results == [True, True]
    assert receipt(prep)['confirmed_at'] is not None
    assert leases.cleanup_preparation(lease['generation'], r['id'])
    assert not leases.cleanup_preparation(lease['generation'], '00000000-0000-0000-0000-000000000001')


def test_legacy_without_binding_remains_pending(diagnostic_transport):
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    prep, _, lease = open_preparation(world, r, adapter, legacy=True)
    with tx() as conn:
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        with pytest.raises(AppError) as error:
            recovery.reschedule(conn, None, r)
        assert error.value.code == 'preparation_cleanup_pending'
    assert not leases.cleanup_preparation(lease['generation'], r['id'])


def test_unscoped_cleanup_cannot_consume_preparation_receipt(diagnostic_transport):
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    prep, ref, lease = open_preparation(world, r, adapter)
    with tx() as conn:
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
    with pytest.raises(AdapterError) as error:
        adapter.stop_preparation(ref, str(r['id']), standby=False)
    assert error.value.code == 'operation_cleanup_pending'
    with tx() as conn:
        row = conn.execute('select released_at from operational_leases where generation=%s',
                           (lease['generation'],)).fetchone()
        assert row['released_at'] is None
    assert receipt(prep)['confirmed_at'] is None
    assert leases.cleanup_preparation(lease['generation'], r['id'])
    assert receipt(prep)['confirmed_at'] is not None


def test_unscoped_stop_started_before_binding_cannot_consume_new_preparation(diagnostic_transport, monkeypatch):
    world, adapter, post = diagnostic_transport
    r = reservation(world)
    with tx() as conn:
        ref = console_ref(conn, r['console_id'])
    original = leases.for_dispatch(ref, 'console/prepare')
    sent, resume = Event(), Event()

    def delayed(url, **kwargs):
        if url.endswith('/stream/stop'):
            sent.set()
            assert resume.wait(timeout=30)
        return post(url, **kwargs)

    monkeypatch.setattr(endpoint_http, 'post', delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stopping = pool.submit(adapter.stop_preparation, ref, str(r['id']), standby=False)
        try:
            assert sent.wait(timeout=30)
            with pytest.raises(AppError) as error:
                open_preparation(world, r, adapter)
            assert error.value.code == 'operation_cleanup_pending'
        finally:
            resume.set()
        assert stopping.result(timeout=30).ok
    with tx() as conn:
        prep = conn.execute('select * from console_preparations where reservation_id=%s', (r['id'],)).fetchone()
        successor = console_ref(conn, r['console_id'])
    successor.settings['_preparation_reservation_id'] = str(r['id'])
    successor.settings['_preparation_attempt'] = 1
    bound = leases.for_dispatch(successor, 'console/prepare')
    assert bound['generation'] > original['generation']
    adapter.get_stream_status(successor, '')
    with tx() as conn:
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
    assert leases.cleanup_preparation(bound['generation'], r['id'])
    assert receipt(prep)['confirmed_at'] is not None


def test_unscoped_cleanup_timeout_keeps_marker_until_confirmed_retry(diagnostic_transport, monkeypatch):
    world, adapter, post = diagnostic_transport
    r = reservation(world)
    with tx() as conn:
        ref = console_ref(conn, r['console_id'])
    grant = leases.for_dispatch(ref, 'console/prepare')

    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout('simulated')

    monkeypatch.setattr(endpoint_http, 'post', timeout)
    with pytest.raises(AdapterError):
        adapter.stop_preparation(ref, str(r['id']), standby=False)
    key = leases.CLEANUP_INFLIGHT_KEY + str(grant['generation'])
    with tx() as conn:
        assert conn.execute('select 1 from global_settings where key=%s', (key,)).fetchone()
        assert conn.execute('select released_at from operational_leases where generation=%s',
                            (grant['generation'],)).fetchone()['released_at'] is None
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert adapter.stop_preparation(ref, str(r['id']), standby=False).ok
    with tx() as conn:
        assert not conn.execute('select 1 from global_settings where key=%s', (key,)).fetchone()
        assert conn.execute('select released_at from operational_leases where generation=%s',
                            (grant['generation'],)).fetchone()['released_at'] is not None


def test_session_cleanup_is_not_blocked_by_completed_preparation(diagnostic_transport):
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    prep, ref, lease = open_preparation(world, r, adapter)
    with tx() as conn:
        conn.execute("update console_preparations set status='ready',attempt_until=null where id=%s", (prep['id'],))
        insert(conn, 'game_sessions', dict(reservation_id=r['id'], user_id=r['user_id'],
            console_id=r['console_id'], status='active', adapter_method='remote_play_native',
            contract_starts_at=r['starts_at'], contract_ends_at=r['ends_at']))
        leases._require_scoped_preparation_cleanup(conn, lease, ref)


def test_cleanup_latest_attempt_fences_earlier_attempts_in_same_generation(diagnostic_transport):
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    prep, ref, lease = open_preparation(world, r, adapter)
    with tx() as conn:
        conn.execute('update console_preparations set attempts=2 where id=%s', (prep['id'],))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt) values (%s,%s,%s,2)''',
            (prep['id'], r['id'], r['console_id']))
    ref.settings['_preparation_attempt'] = 2
    assert leases.for_dispatch(ref, 'console/prepare')['generation'] == lease['generation']
    with tx() as conn:
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
    assert leases.cleanup_preparation(lease['generation'], r['id'])
    with tx() as conn:
        rows = conn.execute('''select attempt,generation,confirmed_at from preparation_cleanup_receipts
            where preparation_id=%s order by attempt''', (prep['id'],)).fetchall()
    assert [row['attempt'] for row in rows] == [1, 2]
    assert all(row['generation'] == lease['generation'] and row['confirmed_at'] for row in rows)


def test_reschedule_is_blocked_while_cleanup_http_is_in_flight(diagnostic_transport, monkeypatch):
    world, adapter, post = diagnostic_transport
    r, prep, lease = pending(world, adapter)
    sent, resume = Event(), Event()

    def delayed(url, **kwargs):
        sent.set()
        assert resume.wait(timeout=30)
        return post(url, **kwargs)

    monkeypatch.setattr(endpoint_http, 'post', delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(leases.cleanup_preparation, lease['generation'], r['id'])
        try:
            assert sent.wait(timeout=30)
            with tx() as conn:
                with pytest.raises(AppError) as error:
                    recovery.reschedule(conn, None, r)
                assert error.value.code == 'preparation_cleanup_pending'
            assert receipt(prep)['confirmed_at'] is None
        finally:
            resume.set()
        assert future.result(timeout=30)
    assert receipt(prep)['confirmed_at'] is not None


@pytest.mark.parametrize('failure', ['timeout', 'missing', 'wrong_attempt'])
def test_missing_wrong_or_lost_receipt_blocks_until_retry(diagnostic_transport, monkeypatch, failure):
    world, adapter, post = diagnostic_transport
    r, prep, lease = pending(world, adapter)

    def broken(url, **kw):
        if failure == 'timeout':
            raise httpx.ReadTimeout('simulated')
        response = post(url, **kw)
        body = response.json()
        if failure == 'missing':
            body['data'].pop('operational_cleanup', None)
        else:
            body['data']['operational_cleanup']['preparation']['attempt'] += 1
        return SimpleNamespace(status_code=response.status_code, json=lambda: body)

    monkeypatch.setattr(endpoint_http, 'post', broken)
    assert not leases.cleanup_preparation(lease['generation'], r['id'])
    assert receipt(prep)['confirmed_at'] is None
    with tx() as conn:
        with pytest.raises(AppError) as error:
            recovery.reschedule(conn, None, r)
        assert error.value.code == 'preparation_cleanup_pending'
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert leases.cleanup_preparation(lease['generation'], r['id'])
    assert receipt(prep)['confirmed_at'] is not None
