"""BUG-0071: leitura por jogo, ocupação e posição globais por console."""
import pytest
from app.core.db import insert, one, tx
from app.services import scheduling
from conftest import at, login, make_user, pay, reserve
from test_recuperacao import _falhou_durante_sessao
from test_recovery_queues import add_queue


def second_game(world):
    with tx() as conn:
        game = insert(conn, 'games', {'slug': 'segundo', 'title': 'Segundo', 'status': 'published', 'is_demo': True})
        assignment = insert(conn, 'console_game_assignments', {'console_id': world['console']['id'],
            'game_id': game['id'], 'starts_at': at(2, 8), 'ends_at': at(2, 10)})
    return {**world, 'game': game, 'assignment': assignment}


@pytest.mark.parametrize('same_user', [True, False])
def test_waiting_room_only_own_game_preserves_console_position_and_delay(world, freeze, same_user):
    other = second_game(world)
    api = login(make_user('primeiro'))
    second_api = api if same_user else login(make_user('segundo'))
    first = reserve(api, other, 30)
    assert first.status_code == 201, first.text
    first_id = first.json()['id']
    assert pay(api, first_id).status_code == 200
    second = reserve(second_api, world, 30)
    assert second.status_code == 201, second.text
    second_id = second.json()['id']
    assert pay(second_api, second_id).status_code == 200
    room = second_api.get(f'/reservations/{second_id}/waiting-room')
    assert room.status_code == 200, room.text
    body = room.json()
    assert len(body['public_queue']) == 1
    entry = body['public_queue'][0]
    assert entry['is_me'] and entry['position'] == body['queue']['position'] == 2
    assert entry['status'] == 'waiting'
    assert entry['estimated_start_at'] == body['starts_at']
    assert body['starts_at'] == first.json()['ends_at']
    first_room = api.get(f'/reservations/{first_id}/waiting-room').json()
    assert len(first_room['public_queue']) == 1
    with tx() as conn:
        scheduling.recompute_queue(conn, world['console']['id'])
        assert one(conn, 'select status from queue_entries where reservation_id=%s', (first_id,))['status'] == 'next'
        slots = scheduling.find_slots(conn, world['game']['id'], 30, 'scheduled', start_at=at(2, 8))
        assert slots == []  # A reserva de outro jogo ainda ocupa o console.


def test_recovery_rejects_other_game_without_writes(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    game, _ = add_queue(world, 'Outro disponivel', at(2, 8, 31))
    with tx() as conn:
        before = one(conn, 'select count(*) n from reservations')['n']
        original = one(conn, 'select * from reservations where id=%s', (rid,))
    response = api.post(f'/reservations/{rid}/reschedule', json={'game_id': str(game['id'])})
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'recovery_game_mismatch'
    with tx() as conn:
        assert one(conn, 'select count(*) n from reservations')['n'] == before
        assert one(conn, 'select * from reservations where id=%s', (rid,)) == original


def test_no_own_game_slot_only_refund_even_with_other_game_available(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    add_queue(world, 'Outro disponivel', at(2, 8, 31))
    with tx() as conn:
        conn.execute("update console_game_assignments set status='archived' where game_id=%s", (world['game']['id'],))
    response = api.get(f'/reservations/{rid}/recovery')
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['suggestions'] == body['other_games'] == []
    assert body['same_game'] is None and body['refund_cents'] == 5000
    assert api.post(f'/reservations/{rid}/reschedule', json={}).status_code == 409
    assert api.post(f'/reservations/{rid}/platform-refund').json()['amount_cents'] == 5000
