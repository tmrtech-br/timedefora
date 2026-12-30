"""Identidade física: cadastros distintos, banco real e comandos de energia."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import timedelta
from unittest.mock import Mock
from pathlib import Path

import psycopg
import pytest

from app.core.db import insert, one, tx
from app.services import scheduling, console_power, preparation
from app.services.consoles import console_ref
from conftest import TEST_DB, at, login, make_user, reserve, pay
from test_agent_capacity import _console


def sibling(world, same=True):
    with tx() as conn:
        c = _console(conn, world, 'SEGUNDO', starts=at(2, 8), ends=at(2, 10))
        if same:
            conn.execute('update consoles set physical_device_id=%s where id=%s',
                         (world['console']['physical_device_id'], c['id']))
        conn.execute('update console_agents set max_simultaneous_consoles=4')
    return {**world, 'console': c}


def book(api, w, start=at(2, 8), minutes=30):
    return reserve(api, w, minutes, 'scheduled', start, console_id=str(w['console']['id']))


@pytest.mark.parametrize('same', [True, False])
def test_schedule_physical_identity(world, same):
    other = sibling(world, same)
    a, b = login(make_user('first')), login(make_user('second'))
    assert book(a, world).status_code == 201
    assert book(b, other).status_code == (409 if same else 201)


@pytest.mark.parametrize('isolation', [psycopg.IsolationLevel.READ_COMMITTED, psycopg.IsolationLevel.REPEATABLE_READ])
def test_database_serializes_two_connections(world, isolation):
    other = sibling(world)
    users = {world['console']['id']: make_user('racer_a'), other['console']['id']: make_user('racer_b')}
    barrier = Barrier(2)
    def attempt(w):
        user = users[w['console']['id']]
        try:
            with psycopg.connect(TEST_DB) as conn:
                conn.isolation_level = isolation
                barrier.wait(timeout=5)
                conn.execute('set local statement_timeout=5000')
                conn.execute('''insert into reservations(code,user_id,game_id,console_id,assignment_id,
                    mode,minutes,starts_at,ends_at,blocked_until,hold_expires_at,price_cents,total_cents)
                    select %s,%s,game_id,%s,id,'scheduled',30,%s,%s,%s,%s,3000,3000
                    from console_game_assignments where console_id=%s''',
                    (w['console']['code'], user['id'], w['console']['id'], at(2, 8), at(2, 8, 30),
                     at(2, 8, 30), at(2, 7, 10), w['console']['id']))
            return 'ok'
        except (psycopg.errors.ExclusionViolation, psycopg.errors.SerializationFailure):
            return 'conflict'
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, [world, other])) == ['conflict', 'ok']


def test_expired_hold_releases_sibling(world, freeze):
    other = sibling(world)
    a, b = login(make_user('first')), login(make_user('second'))
    r = book(a, world).json()
    with tx() as conn:
        expiry = one(conn, 'select hold_expires_at from reservations where id=%s', (r['id'],))['hold_expires_at']
    freeze(expiry + timedelta(seconds=1))
    assert book(b, other).status_code == 201


@pytest.mark.parametrize('state', ['preparation', 'ready', 'session'])
def test_expiration_does_not_stop_sibling(world, freeze, monkeypatch, state):
    other = sibling(world)
    api = login(make_user())
    r = book(api, other).json()
    assert pay(api, r['id']).status_code == 200
    freeze(at(2, 8))
    if state == 'session':
        assert api.post(f"/reservations/{r['id']}/join", json={'input_device': 'gamepad'}).status_code == 200
    else:
        with tx() as conn:
            conn.execute("delete from console_preparations where reservation_id=%s", (r['id'],))
            insert(conn, 'console_preparations', {'console_id': other['console']['id'], 'reservation_id': r['id'],
                                                 'status': 'ready' if state == 'ready' else 'pending'})
    adapter = Mock()
    monkeypatch.setattr(console_power, 'get_adapter', lambda _: adapter)
    with tx() as conn:
        conn.execute("""insert into global_settings(key,value) values ('keep_awake_for_next_enabled','false')
                        on conflict(key) do update set value=excluded.value""")
        ref = console_ref(conn, world['console']['id'])
        assert not console_power.should_standby(conn, ref, world['console']['id'])
        assert preparation._console_busy(conn, {'console_id': world['console']['id'], 'id': '00000000-0000-0000-0000-000000000001'}) == (state == 'session')
        conn.execute("update console_connection_configs set method='remote_play_native' where console_id=%s", (world['console']['id'],))
    assert not console_power.standby_if_idle(world['console']['id'], '00000000-0000-0000-0000-000000000001')
    adapter.stop_preparation.assert_not_called()


def test_extension_cannot_cross_sibling(world, freeze):
    from test_console_reconnect import active, confirm_video, observe, row
    other = sibling(world)
    api, rid, sid = active(world, freeze)
    next_api = login(make_user('nextplayer'))
    next_booking = book(next_api, other, at(2, 8, 31), 10)
    assert next_booking.status_code == 201
    assert pay(next_api, next_booking.json()['id']).status_code == 200
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    observe(sid, freeze(n + timedelta(seconds=80)), streaming=True)
    confirm_video(api, sid)
    assert row(sid)['contract_ends_at'] == at(2, 8, 31)
    with tx() as conn:
        with pytest.raises(psycopg.errors.ExclusionViolation), conn.transaction():
            conn.execute("update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s",
                         (at(2, 8, 15), at(2, 8, 45), at(2, 8, 45), rid))


def test_legacy_overlap_preserved_and_preparation_does_not_interrupt(world, freeze):
    other = sibling(world, False)
    a, b = login(make_user('first')), login(make_user('second'))
    first, second = book(a, world).json(), book(b, other).json()
    with tx() as conn:
        conn.execute("update reservations set created_at=created_at-interval '1 second' where id=%s", (first['id'],))
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (world['console']['physical_device_id'], other['console']['id']))
    rejected = b.post(f"/reservations/{second['id']}/checkout", json={'method': 'pix'})
    assert rejected.status_code == 409 and rejected.json()['code'] == 'slot_taken'
    assert pay(a, first['id']).status_code == 200
    # Reconstitui também o legado já confirmado em cadastros antes independentes,
    # para manter a regressão de preparo sem permitir pagamento do hold perdedor.
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (second['id'],))['status'] == 'pending_payment'
        assert one(conn, 'select count(*) n from payments where reservation_id=%s', (second['id'],))['n'] == 0
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (other['console']['physical_device_id'], other['console']['id']))
        assert scheduling.confirm_reservation(conn, second['id'], 'legacy_fixture') == 'confirmed'
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (world['console']['physical_device_id'], other['console']['id']))
    freeze(at(2, 8))
    joined = a.post(f"/reservations/{first['id']}/join", json={'input_device': 'gamepad'})
    assert joined.status_code == 200
    assert preparation.ensure_now(second['id']) == 'pending'
    with tx() as conn:
        assert one(conn, 'select status from game_sessions where id=%s',
                   (joined.json()['session_id'],))['status'] == 'active'


def test_migration_preserves_existing_overlaps(world):
    other = sibling(world, False)
    a, b = login(make_user('first')), login(make_user('second'))
    first, second = book(a, world).json(), book(b, other).json()
    with tx() as conn, conn.transaction(force_rollback=True):
        # Reconstitui 061 apenas nesta transação do banco de teste.
        # A trava 150 e seu gatilho são posteriores ao snapshot e referenciam
        # a identidade física; a transação restaura ambos ao terminar.
        conn.execute('drop function public.multiplayer_gate_guard_device_change() cascade')
        conn.execute('drop table public.multiplayer_session_gates')
        # Spectator additions from 100/102 cannot exist in that historical snapshot:
        # the console trigger and grants FK reference the post-061 physical identity.
        # Remove only this additive module inside the rollback-only fixture, never
        # weaken production constraints or rewrite applied migration checksums.
        for function in ['spectator_guard_disabled()', 'spectator_authority_changed()', 'spectator_revoked()']:
            conn.execute('drop function public.' + function + ' cascade')
        # A 107 referencia grants da 100; remova a dependência no snapshot histórico.
        conn.execute('drop table public.turn_spectator_usage')
        conn.execute('drop table public.spectator_grants, public.spectator_attempts, public.spectator_revocations')
        # A 084 referencia a seleção da 075; remova a dependência antes dela.
        conn.execute('drop table public.psapp_inventory_snapshots')
        # Dependências aditivas da 105 também não existiam no snapshot 061.
        for function in ['ps5_cloud_guard_binding()', 'ps5_cloud_clear_references()',
                         'ps5_cloud_validate_reference()', 'ps5_cloud_invalidate_context()']:
            conn.execute('drop function public.' + function + ' cascade')
        conn.execute('alter table consoles drop column owner_ps5_cloud_binding_id')
        conn.execute('alter table console_connection_configs drop column ps5_cloud_binding_id')
        conn.execute('drop table public.ps5_cloud_bindings')
        # Dependências aditivas da 075 também não existiam no snapshot 061.
        for function in ['ps5_guard_selection()', 'ps5_clear_selection_references()',
                         'ps5_validate_selection_reference()', 'ps5_invalidate_context()']:
            conn.execute('drop function public.' + function + ' cascade')
        conn.execute('alter table consoles drop column owner_ps5_selection_id')
        conn.execute('alter table console_connection_configs drop column ps5_selection_id')
        conn.execute('drop table public.ps5_console_selections')
        conn.execute('drop table public.console_profiles')  # dependência aditiva da 070
        conn.execute('drop function public.guard_profile_reassociation() cascade')
        # As guardas aditivas da 092 tamb?m n?o pertencem ao snapshot 061.
        for function in ['guard_recognition_maintenance()', 'guard_recognition_profile()',
                         'set_console_physical_device()', 'guard_physical_reservation()',
                         'guard_physical_runtime()', 'physical_console_ids(uuid)', 'console_serial_key(uuid,text)']:
            conn.execute('drop function public.' + function + ' cascade')
        conn.execute('alter table consoles drop column physical_device_id')
        conn.execute('drop table physical_console_devices')
        conn.execute("update consoles set serial_number=case when id=%s then 'AbC-123' else 'abc 123' end",
                     (world['console']['id'],))
        conn.execute((Path(__file__).parents[1] / 'migrations/062_physical_console.sql').read_text(encoding='utf-8'))
        assert one(conn, 'select count(distinct physical_device_id) n from consoles')['n'] == 1
        rows = conn.execute('select id,status,starts_at from reservations order by id').fetchall()
        assert {str(r['id']) for r in rows} == {first['id'], second['id']}
        assert all(r['status'] == 'pending_payment' and r['starts_at'] == at(2, 8) for r in rows)
    # All modern objects must be restored when the historical transaction rolls back.
    with tx() as conn:
        assert one(conn, "select to_regclass('public.multiplayer_session_gates') name")['name'] == 'multiplayer_session_gates'
        assert one(conn, """select count(*) n from pg_trigger where tgname='multiplayer_gate_guard_device_change'
                            and tgrelid='public.consoles'::regclass""")['n'] == 1
        assert one(conn, "select to_regclass('public.spectator_grants') name")['name'] == 'spectator_grants'
        assert one(conn, "select to_regclass('public.turn_spectator_usage') name")['name'] == 'turn_spectator_usage'
        assert one(conn, """select count(*) n from pg_trigger where tgname='spectator_console_changed'
                            and tgrelid='public.consoles'::regclass""")['n'] == 1


def test_reschedule_avoids_sibling_booking(world, freeze):
    from datetime import datetime
    from test_recuperacao import _falhou_durante_sessao
    other = sibling(world)
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    next_api = login(make_user('nextplayer'))
    booked = book(next_api, other, at(2, 8, 40))
    assert booked.status_code == 201
    assert pay(next_api, booked.json()['id']).status_code == 200
    response = api.post(f'/reservations/{rid}/reschedule', json={})
    assert response.status_code == 200, response.text
    assert datetime.fromisoformat(response.json()['starts_at']) >= at(2, 9, 10)


@pytest.mark.parametrize('state', ['preparation', 'session'])
def test_ended_session_cleanup_never_sends_stream_stop_to_sibling(world, freeze, monkeypatch, state):
    from test_console_reconnect import active, row
    from app.services import sessions
    other = sibling(world)
    api, rid, sid = active(world, freeze)
    next_api = login(make_user('nextplayer'))
    r = book(next_api, other, at(2, 8, 32), 10).json()
    assert pay(next_api, r['id']).status_code == 200
    freeze(at(2, 8, 5))
    with tx() as conn:
        sessions.end_session(conn, one(conn, 'select * from game_sessions where id=%s', (sid,)), 'admin')
        insert(conn, 'console_preparations', {'console_id': other['console']['id'],
                                             'reservation_id': r['id'], 'status': 'ready'})
        if state == 'session':
            sessions.prepare_session(conn, one(conn, 'select * from reservations where id=%s', (r['id'],)))
    adapter = Mock()
    monkeypatch.setattr(sessions, 'get_adapter', lambda _: adapter)
    sessions._cleanup_agent(sid)
    adapter.stop_stream.assert_not_called()
    assert not row(sid)['agent_cleanup_pending']
