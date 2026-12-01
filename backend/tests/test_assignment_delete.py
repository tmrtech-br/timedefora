"""Regressões com PostgreSQL real para exclusão de vínculos pelo editor."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import threading

import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from conftest import admin_api, at, login, make_user, reserve


def remove(api, world):
    return api.delete(f"/admin/assignments/{world['assignment']['id']}",
                      json={'reason': 'Remover vínculo no editor'})


def reservation(world, **extra):
    user = make_user()
    with tx() as conn:
        return insert(conn, 'reservations', {
            'code': 'VINCULO-TEST', 'user_id': user['id'], 'game_id': world['game']['id'],
            'console_id': world['console']['id'], 'assignment_id': world['assignment']['id'],
            'mode': 'scheduled', 'minutes': 30, 'starts_at': at(2, 8), 'ends_at': at(2, 8, 30),
            'blocked_until': at(2, 8, 30), 'status': 'confirmed', 'price_cents': 3000,
            'total_cents': 3000, **extra})


def session(conn, r, **extra):
    return insert(conn, 'game_sessions', {
        'reservation_id': r['id'], 'user_id': r['user_id'], 'console_id': r['console_id'],
        'adapter_method': 'simulated', 'contract_starts_at': r['starts_at'],
        'contract_ends_at': r['ends_at'], 'status': 'active', **extra})


def test_delete_without_usage_preserves_entities_and_audits(world):
    api, _ = admin_api()
    assert remove(api, world).status_code == 200
    with tx() as conn:
        assert one(conn, 'select status from console_game_assignments where id=%s', (world['assignment']['id'],))['status'] == 'cancelled'
        assert one(conn, 'select id from games where id=%s', (world['game']['id'],))
        assert one(conn, 'select id from consoles where id=%s', (world['console']['id'],))
        assert one(conn, "select id from audit_logs where action='assignment.cancelled' and record_id=%s",
                   (str(world['assignment']['id']),))
    assert api.get(f"/admin/assignments?console_id={world['console']['id']}").json() == []
    assert remove(api, world).status_code == 404


@pytest.mark.parametrize('status', ['confirmed', 'active', 'pending_payment'])
def test_delete_refuses_future_reservation_including_valid_hold(world, status):
    api, _ = admin_api()
    r = reservation(world, status=status, hold_expires_at=timeutil.now() + timedelta(minutes=10))
    response = remove(api, world)
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'assignment_has_reservations'
    with tx() as conn:
        assert one(conn, 'select * from reservations where id=%s', (r['id'],)) == r


@pytest.mark.parametrize(('status', 'cleanup'), [('ready', False), ('active', False), ('ended', True)])
def test_delete_refuses_session_even_after_reservation_end(world, freeze, status, cleanup):
    api, _ = admin_api()
    r = reservation(world, status='completed')
    with tx() as conn:
        session(conn, r, status=status, agent_cleanup_pending=cleanup)
    freeze(at(2, 9))
    response = remove(api, world)
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'assignment_has_session'


@pytest.mark.parametrize(('status', 'in_flight'), [('pending', False), ('ready', False), ('failed', True)])
def test_delete_refuses_preparation_even_after_original_reservation_end(world, freeze, status, in_flight):
    api, _ = admin_api()
    r = reservation(world, status='cancelled' if in_flight else 'confirmed')
    freeze(at(2, 9))
    with tx() as conn:
        insert(conn, 'console_preparations', {
            'reservation_id': r['id'], 'console_id': r['console_id'], 'status': status,
            'attempt_until': timeutil.now() + timedelta(minutes=2) if in_flight else None})
    response = remove(api, world)
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'assignment_has_preparation'


@pytest.mark.parametrize('role', ['client', 'operator'])
def test_delete_without_permission(world, role):
    api = login(make_user(roles=(role,))) if role == 'client' else admin_api(role=role)[0]
    assert remove(api, world).status_code == 403


def test_delete_preserves_reservation_and_session_history(world, freeze):
    api, _ = admin_api()
    r = reservation(world, status='completed')
    with tx() as conn:
        s = session(conn, r, status='ended', ended_at=at(2, 8, 30), end_reason='time_up')
        p = insert(conn, 'console_preparations', {
            'reservation_id': r['id'], 'console_id': r['console_id'], 'status': 'ready'})
    freeze(at(2, 9))
    assert remove(api, world).status_code == 200
    with tx() as conn:
        assert one(conn, 'select * from reservations where id=%s', (r['id'],)) == r
        assert one(conn, 'select * from game_sessions where id=%s', (s['id'],)) == s
        assert one(conn, 'select * from console_preparations where id=%s', (p['id'],)) == p


@pytest.mark.parametrize('hold', ['expired', 'boundary'])
def test_expired_hold_does_not_prevent_delete(world, hold):
    api, _ = admin_api()
    reservation(world, status='pending_payment', hold_expires_at=timeutil.now() - timedelta(seconds=1 if hold == 'expired' else 0))
    assert remove(api, world).status_code == 200


def test_usage_of_same_game_on_console_blocks_even_with_another_assignment(world):
    api, _ = admin_api()
    with tx() as conn:
        other = insert(conn, 'console_game_assignments', {
            'console_id': world['console']['id'], 'game_id': world['game']['id'],
            'starts_at': at(2, 10), 'ends_at': at(2, 12)})
    reservation(world, assignment_id=other['id'], starts_at=at(2, 10), ends_at=at(2, 10, 30), blocked_until=at(2, 10, 30))
    assert remove(api, world).status_code == 409


def test_other_game_on_console_does_not_block_delete(world):
    api, _ = admin_api()
    with tx() as conn:
        game = insert(conn, 'games', {'slug': 'outro-jogo', 'title': 'Outro jogo'})
        other = insert(conn, 'console_game_assignments', {
            'console_id': world['console']['id'], 'game_id': game['id'],
            'starts_at': at(2, 10), 'ends_at': at(2, 12)})
    r = reservation(world, assignment_id=other['id'], game_id=game['id'],
                    starts_at=at(2, 10), ends_at=at(2, 10, 30), blocked_until=at(2, 10, 30))
    assert remove(api, world).status_code == 200
    with tx() as conn:
        assert one(conn, 'select * from reservations where id=%s', (r['id'],)) == r
        assert one(conn, 'select status from console_game_assignments where id=%s', (other['id'],))['status'] == 'active'


def test_existing_cancel_keeps_explicit_resolution_flow(world):
    api, _ = admin_api()
    r = reservation(world)
    path = f"/admin/assignments/{world['assignment']['id']}/cancel"
    assert api.post(path, json={'reason': 'Cancelamento na agenda'}).status_code == 409
    # A exclusão estrita nunca aceita cancelar reservas como resolução implícita.
    response = api.delete(f"/admin/assignments/{world['assignment']['id']}", json={
        'reason': 'Exclusão no console', 'resolution': 'cancel_and_refund'})
    assert response.status_code == 409
    assert api.post(path, json={'reason': 'Cancelamento na agenda', 'resolution': 'cancel_and_refund'}).status_code == 200
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (r['id'],))['status'] == 'cancelled'


def test_reservation_committed_while_delete_waits_is_seen(world):
    api, _ = admin_api()
    r = reservation(world, status='cancelled')
    started = threading.Event()

    def delete():
        started.set()
        return remove(api, world)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with tx() as conn:
            conn.execute('select id from consoles where id=%s for update', (r['console_id'],))
            future = executor.submit(delete)
            assert started.wait(5)
            conn.execute("update reservations set status='confirmed' where id=%s", (r['id'],))
        response = future.result(timeout=10)
    assert response.status_code == 409, response.text


def test_new_booking_waiting_on_delete_cannot_use_assignment(world, monkeypatch):
    from app.routers import admin
    from app.services import scheduling

    api, _ = admin_api()
    client = login(make_user())
    deleting, booking, release = threading.Event(), threading.Event(), threading.Event()
    original_cancel = admin._cancel_assignment_row
    original_lock = scheduling.lock_consoles_for_capacity

    def pause_delete(*args):
        deleting.set()
        assert release.wait(10)
        return original_cancel(*args)

    def lock_booking(*args):
        booking.set()
        return original_lock(*args)

    monkeypatch.setattr(admin, '_cancel_assignment_row', pause_delete)
    monkeypatch.setattr(scheduling, 'lock_consoles_for_capacity', lock_booking)
    with ThreadPoolExecutor(max_workers=2) as executor:
        deletion = executor.submit(remove, api, world)
        try:
            assert deleting.wait(10)
            reservation = executor.submit(reserve, client, world, 30)
            assert booking.wait(10)
        finally:
            release.set()
        assert deletion.result(timeout=10).status_code == 200
        assert reservation.result(timeout=10).status_code == 409
