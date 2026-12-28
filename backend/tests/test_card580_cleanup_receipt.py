"""Concorrência e evidência com PostgreSQL descartável e agente simulado."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace

import httpx
import pytest

from app.core import endpoint_http
from app.core.db import insert, tx
from app.core.errors import AppError
from app.gamebridge.contract import AdapterError
from app.services import operational_leases as leases, preparation, recovery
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


def test_rescheduled_reservation_never_reuses_old_attempt_scope(selected_world):
    from app.core import timeutil
    r = reservation(selected_world)
    with tx() as conn:
        old = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'], attempts=1))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id,unleased_confirmed_at)
            values (%s,%s,%s,1,%s,clock_timestamp())''',
            (old['id'], r['id'], r['console_id'], selected_world['agent']['id']))
        conn.execute('delete from console_preparations where id=%s', (old['id'],))
        new = preparation._row(conn, r, timeutil.now())
        assert new['id'] != old['id']
        assert new['attempts'] == 1
        assert not recovery.preparation_cleanup_pending(conn, r)


def test_admin_reschedule_rejects_pending_cleanup_and_keeps_receipt(diagnostic_transport):
    from conftest import admin_api, at
    world, adapter, _ = diagnostic_transport
    r, prep, lease = pending(world, adapter)
    with tx() as conn:
        conn.execute('update console_preparations set attempt_until=null where id=%s', (prep['id'],))
    admin, _ = admin_api()
    response = admin.post(f"/admin/reservations/{r['id']}/reschedule", json={
        'start_at': at(2, 10).isoformat(), 'reason': 'Remarcação administrativa de teste'})
    assert response.status_code == 409
    assert response.json()['code'] == 'preparation_cleanup_pending'
    assert receipt(prep)['generation'] == lease['generation']


def test_legacy_resolution_requires_audit_and_keeps_new_attempts_blocked(selected_world):
    from conftest import make_user
    r = reservation(selected_world)
    actor = make_user('legacy_auditor')
    with tx() as conn:
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
                      status='failed', attempts=1))
        conn.execute('insert into preparation_cleanup_cutovers values (%s,2)', (prep['id'],))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        current = conn.execute('select * from reservations where id=%s', (r['id'],)).fetchone()
        assert recovery.preparation_cleanup_pending(conn, current)
        recovery.resolve_legacy_preparation(conn, current, 'Verificação operacional registrada', str(actor['id']))
        assert not recovery.preparation_cleanup_pending(conn, current)
        assert conn.execute("select 1 from audit_logs where action='admin.preparation_legacy_cleanup_resolved' and record_id=%s",
                            (str(prep['id']),)).fetchone()
        conn.execute('update console_preparations set attempts=2 where id=%s', (prep['id'],))
        assert recovery.preparation_cleanup_pending(conn, current)


def test_unleased_support_resolution_is_audited_without_forging_receipt(selected_world):
    from conftest import make_user
    r = reservation(selected_world)
    actor = make_user('unleased_auditor')
    with tx() as conn:
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
                      status='failed', attempts=1))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,1,%s)''',
            (prep['id'], r['id'], r['console_id'], selected_world['agent']['id']))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        current = conn.execute('select * from reservations where id=%s', (r['id'],)).fetchone()
        assert recovery.preparation_cleanup_pending(conn, current)
        recovery.resolve_unleased_preparation(conn, current, 'Operação verificada pelo suporte', str(actor['id']))
        assert not recovery.preparation_cleanup_pending(conn, current)
        evidence = conn.execute('select confirmed_at,unleased_confirmed_at from preparation_cleanup_receipts '
                                'where preparation_id=%s', (prep['id'],)).fetchone()
        assert evidence['confirmed_at'] is None and evidence['unleased_confirmed_at'] is None
        assert conn.execute("select 1 from audit_logs where action='admin.preparation_unleased_cleanup_resolved' and record_id=%s",
                            (str(prep['id']),)).fetchone()


def test_unleased_support_refuses_active_session(selected_world):
    r = reservation(selected_world)
    with tx() as conn:
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
                      status='failed', attempts=1))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,1,%s)''',
            (prep['id'], r['id'], r['console_id'], selected_world['agent']['id']))
        insert(conn, 'game_sessions', dict(reservation_id=r['id'], user_id=r['user_id'],
            console_id=r['console_id'], status='active', adapter_method='remote_play_native',
            contract_starts_at=r['starts_at'], contract_ends_at=r['ends_at']))
        with pytest.raises(AppError) as error:
            recovery.resolve_unleased_preparation(conn, r, 'Operação verificada pelo suporte', str(r['user_id']))
        assert error.value.code == 'preparation_cleanup_pending'
        assert not conn.execute('select 1 from preparation_unleased_resolutions where preparation_id=%s',
                                (prep['id'],)).fetchone()


def test_legacy_and_unleased_resolutions_can_be_recorded_together(selected_world):
    r = reservation(selected_world)
    with tx() as conn:
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
                      status='failed', attempts=2))
        conn.execute('insert into preparation_cleanup_cutovers values (%s,2)', (prep['id'],))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,2,%s)''',
            (prep['id'], r['id'], r['console_id'], selected_world['agent']['id']))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        current = conn.execute('select * from reservations where id=%s', (r['id'],)).fetchone()
        recovery.resolve_unleased_preparation(conn, current, 'Verificação operacional concluída', str(r['user_id']))
        recovery.resolve_legacy_preparation(conn, current, 'Verificação operacional concluída', str(r['user_id']))
        assert not recovery.preparation_cleanup_pending(conn, current)


def test_legacy_resolution_never_releases_open_lease(diagnostic_transport):
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    prep, _, lease = open_preparation(world, r, adapter, legacy=True)
    with tx() as conn:
        conn.execute('insert into preparation_cleanup_cutovers values (%s,2)', (prep['id'],))
        with pytest.raises(AppError) as error:
            recovery.resolve_legacy_preparation(conn, r, 'Verificação operacional registrada', str(r['user_id']))
        assert error.value.code == 'preparation_cleanup_pending'
        assert conn.execute('select released_at from operational_leases where generation=%s',
                            (lease['generation'],)).fetchone()['released_at'] is None


def test_support_can_resolve_refunded_legacy_without_rescheduling(selected_world):
    from conftest import admin_api, login, make_user
    r = reservation(selected_world)
    with tx() as conn:
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
                      status='failed', attempts=1))
        conn.execute('insert into preparation_cleanup_cutovers values (%s,2)', (prep['id'],))
        conn.execute("update reservations set status='refunded' where id=%s", (r['id'],))
    url = f"/admin/reservations/{r['id']}/preparation-cleanup-resolution"
    body = {'reason': 'Verificação operacional concluída', 'resolve_legacy_cleanup': True}
    assert login(make_user('suporte_sem_acesso')).post(url, json=body).status_code == 403
    admin, _ = admin_api()
    response = admin.post(url, json=body)
    assert response.status_code == 200, response.text
    with tx() as conn:
        assert conn.execute('select 1 from preparation_legacy_resolutions where preparation_id=%s', (prep['id'],)).fetchone()
        assert conn.execute("select 1 from audit_logs where action='admin.preparation_legacy_cleanup_resolved' and record_id=%s",
                            (str(prep['id']),)).fetchone()
        assert conn.execute('select status from reservations where id=%s', (r['id'],)).fetchone()['status'] == 'refunded'


def test_support_resolution_audit_has_administrative_retention(selected_world):
    with tx() as conn:
        for action in ('admin.preparation_legacy_cleanup_resolved', 'admin.preparation_unleased_cleanup_resolved'):
            row = conn.execute('select public.audit_retention_days(%s,%s,%s) as days',
                               ('console_preparations', action, [])).fetchone()
            assert row['days'] == 7


def test_legacy_owner_binding_requires_agent_receipt(diagnostic_transport, monkeypatch):
    from psycopg.types.json import Jsonb
    world, adapter, post = diagnostic_transport
    r = reservation(world)
    prep, _, lease = open_preparation(world, r, adapter, legacy=True)
    with tx() as conn:
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
        conn.execute('insert into preparation_cleanup_cutovers values (%s,2)', (prep['id'],))
        conn.execute('insert into global_settings(key,value) values (%s,%s)',
                     (leases.PREPARATION_KEY + str(lease['generation']),
                      Jsonb({'reservation_id': str(r['id']), 'attempts': 1})))
    def offline(*args, **kwargs):
        raise httpx.ConnectError('offline')
    monkeypatch.setattr(endpoint_http, 'post', offline)
    assert not leases.cleanup_preparation(lease['generation'], r['id'])
    assert receipt(prep)['confirmed_at'] is None
    with tx() as conn:
        assert conn.execute('select released_at from operational_leases where generation=%s',
                            (lease['generation'],)).fetchone()['released_at'] is None
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert leases.cleanup_preparation(lease['generation'], r['id'])
    assert receipt(prep)['confirmed_at'] is not None


def test_migration_cutoff_is_persistent_and_idempotent(selected_world):
    import psycopg
    from conftest import TEST_DB
    r = reservation(selected_world)
    sql = (Path(__file__).resolve().parents[1] / 'migrations/133_preparation_cleanup_receipts.sql').read_text(encoding='utf-8')
    with psycopg.connect(TEST_DB) as conn:
        conn.execute("delete from global_settings where key='_preparation_cleanup_cutover'")
        conn.execute('delete from preparation_cleanup_cutovers')
        row = conn.execute('''insert into console_preparations(reservation_id,console_id,attempts)
            values (%s,%s,3) returning id,updated_at''', (r['id'], r['console_id'])).fetchone()
        conn.execute(sql)
        assert conn.execute('select required_from from preparation_cleanup_cutovers where preparation_id=%s', (row[0],)).fetchone()[0] == 4
        assert conn.execute('select updated_at from console_preparations where id=%s', (row[0],)).fetchone()[0] == row[1]
        conn.execute('update console_preparations set attempts=4 where id=%s', (row[0],))
        conn.execute(sql)
        assert conn.execute('select required_from from preparation_cleanup_cutovers where preparation_id=%s', (row[0],)).fetchone()[0] == 4
        conn.rollback()


def test_cancel_in_flight_sends_scoped_standby(diagnostic_transport, monkeypatch):
    from app.services import console_power
    from consoleagent.runtime import ConsoleRuntime
    world, adapter, post = diagnostic_transport
    r = reservation(world)
    prep, _, lease = open_preparation(world, r, adapter)
    with tx() as conn:
        conn.execute("update reservations set status='cancelled' where id=%s", (r['id'],))
    sent = []
    def capture(url, **kwargs):
        if url.endswith('/stream/stop'):
            sent.append(kwargs['json'])
        return post(url, **kwargs)
    monkeypatch.setattr(endpoint_http, 'post', capture)
    standby_calls = []
    original_standby = ConsoleRuntime.standby
    def standby(runtime, *args, **kwargs):
        runtime.link.running = True
        runtime.link.standby = lambda: standby_calls.append(True) or True
        return original_standby(runtime, *args, **kwargs)
    monkeypatch.setattr(ConsoleRuntime, 'standby', standby)
    assert console_power.standby_if_idle(r['console_id'], r['id'])
    assert standby_calls == [True]
    assert len(sent) == 1
    assert sent[0]['standby'] is True
    assert sent[0]['reservation_id'] == str(r['id']) and sent[0]['preparation_attempt'] == 1
    assert receipt(prep)['confirmed_at'] is not None
    with tx() as conn:
        assert conn.execute('select released_at from operational_leases where generation=%s',
                            (lease['generation'],)).fetchone()['released_at'] is not None


def test_unleased_cleanup_retry_requires_exact_agent_receipt(diagnostic_transport, monkeypatch):
    from app.services.settings_store import invalidate_settings_snapshots
    world, adapter, post = diagnostic_transport
    r = reservation(world)
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'], attempts=1))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,1,%s)''',
            (prep['id'], r['id'], r['console_id'], world['agent']['id']))
    invalidate_settings_snapshots()
    with tx() as conn:
        ref = console_ref(conn, r['console_id'])
    adapter.prepare_console(ref, {'reservation_id': str(r['id']), '_preparation_attempt': 1, 'slug': 'example'})
    with tx() as conn:
        conn.execute("update reservations set status='cancelled' where id=%s", (r['id'],))
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
    def lost(url, **kwargs):
        response = post(url, **kwargs)
        if url.endswith('/stream/stop'):
            raise httpx.ReadTimeout('resposta perdida')
        return response
    monkeypatch.setattr(endpoint_http, 'post', lost)
    assert not leases.cleanup_unleased_preparation(prep['id'], 1)
    assert receipt(prep)['unleased_confirmed_at'] is None
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert leases.cleanup_unleased_preparation(prep['id'], 1)
    assert receipt(prep)['unleased_confirmed_at'] is not None


def test_same_reservation_rescheduled_can_start_new_unleased_attempt(diagnostic_transport):
    from app.core import timeutil
    from app.services.settings_store import invalidate_settings_snapshots
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
        old = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'], attempts=1))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,1,%s)''',
            (old['id'], r['id'], r['console_id'], world['agent']['id']))
    invalidate_settings_snapshots()
    with tx() as conn:
        ref = console_ref(conn, r['console_id'])
    adapter.prepare_console(ref, {'reservation_id': str(r['id']), '_preparation_attempt': 1, 'slug': 'example'})
    with tx() as conn:
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        conn.execute("update console_preparations set status='failed' where id=%s", (old['id'],))
    assert leases.cleanup_unleased_preparation(old['id'], 1)
    with tx() as conn:
        conn.execute('delete from console_preparations where id=%s', (old['id'],))
        conn.execute("update reservations set status='confirmed' where id=%s", (r['id'],))
        new = preparation._row(conn, r, timeutil.now())
        attempt = conn.execute('update console_preparations set attempts=attempts+1 where id=%s returning attempts',
                               (new['id'],)).fetchone()['attempts']
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,%s,%s)''',
            (new['id'], r['id'], r['console_id'], attempt, world['agent']['id']))
        ref = console_ref(conn, r['console_id'])
    assert attempt == 2
    adapter.prepare_console(ref, {'reservation_id': str(r['id']), '_preparation_attempt': attempt, 'slug': 'example'})


def test_unleased_newer_attempt_is_cleaned_before_older_receipt(diagnostic_transport):
    from app.services.settings_store import invalidate_settings_snapshots
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'], attempts=2))
        for attempt in (1, 2):
            conn.execute('''insert into preparation_cleanup_receipts
                (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,%s,%s)''',
                (prep['id'], r['id'], r['console_id'], attempt, world['agent']['id']))
    invalidate_settings_snapshots()
    with tx() as conn:
        ref = console_ref(conn, r['console_id'])
    for attempt in (1, 2):
        adapter.prepare_console(ref, {'reservation_id': str(r['id']), '_preparation_attempt': attempt, 'slug': 'example'})
    with tx() as conn:
        conn.execute("update reservations set status='cancelled' where id=%s", (r['id'],))
        conn.execute("update console_preparations set status='failed' where id=%s", (prep['id'],))
    assert not leases.cleanup_unleased_preparation(prep['id'], 1)
    assert leases.cleanup_unleased_preparation(prep['id'], 2)
    assert leases.cleanup_unleased_preparation(prep['id'], 1)
    with tx() as conn:
        assert conn.execute('''select count(*) n from preparation_cleanup_receipts
            where preparation_id=%s and unleased_confirmed_at is not null''', (prep['id'],)).fetchone()['n'] == 2


def test_manual_unleased_resolution_fences_late_command_without_forging_proof(diagnostic_transport):
    from app.services.settings_store import invalidate_settings_snapshots
    world, adapter, _ = diagnostic_transport
    r = reservation(world)
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
        prep = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
                      status='failed', attempts=1))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,1,%s)''',
            (prep['id'], r['id'], r['console_id'], world['agent']['id']))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        current = conn.execute('select * from reservations where id=%s', (r['id'],)).fetchone()
        recovery.resolve_unleased_preparation(conn, current, 'Verificação operacional concluída', str(r['user_id']))
    invalidate_settings_snapshots()
    assert leases.cleanup_unleased_preparation(prep['id'], 1)
    with tx() as conn:
        evidence = conn.execute('select * from preparation_cleanup_receipts where preparation_id=%s', (prep['id'],)).fetchone()
        resolution = conn.execute('select * from preparation_unleased_resolutions where preparation_id=%s', (prep['id'],)).fetchone()
        ref = console_ref(conn, r['console_id'])
    assert evidence['unleased_confirmed_at'] is None and resolution['fence_resolved_at'] is not None
    with pytest.raises(AdapterError):
        adapter.prepare_console(ref, {'reservation_id': str(r['id']), '_preparation_attempt': 1, 'slug': 'example'})


def test_agent_block_alert_targets_prior_ready_reservation_with_ended_session(selected_world, monkeypatch):
    from types import SimpleNamespace
    old = reservation(selected_world)
    with tx() as conn:
        old_prep = insert(conn, 'console_preparations', dict(reservation_id=old['id'], console_id=old['console_id'],
                          status='ready', attempts=1))
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,1,%s)''',
            (old_prep['id'], old['id'], old['console_id'], selected_world['agent']['id']))
        insert(conn, 'game_sessions', dict(reservation_id=old['id'], user_id=old['user_id'],
            console_id=old['console_id'], status='ended', adapter_method='remote_play_native',
            contract_starts_at=old['starts_at'], contract_ends_at=old['ends_at']))
        conn.execute("update reservations set status='completed' where id=%s", (old['id'],))
    successor = reservation(selected_world, old['ends_at'])
    notices = []
    monkeypatch.setattr(preparation, 'notify_staff', lambda *a, **kw: notices.append((a, kw)))
    error = AdapterError('preparation_cleanup_pending', 'Limpeza anterior pendente; procure o suporte.')
    error.blocking_reservation_id = str(old['id'])
    with tx() as conn:
        new_prep = insert(conn, 'console_preparations', dict(reservation_id=successor['id'],
                          console_id=successor['console_id'], status='pending', attempts=1))
        assert preparation._finish(conn, successor, new_prep, SimpleNamespace(simulated=False),
                                   None, error, successor['starts_at']) == 'pending'
    assert len(notices) == 1
    assert old['code'] in notices[0][0][2]['detalhe']
    assert successor['code'] in notices[0][0][2]['detalhe']
    assert notices[0][1]['dedupe'] == f"cleanup_blocked:preparation:{old_prep['id']}"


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
