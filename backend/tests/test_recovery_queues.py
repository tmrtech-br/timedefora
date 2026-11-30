"""Sugestões confirmáveis de todas as filas, com custo por console e exclusividade do direito."""
from app.core.db import insert, one, tx
from conftest import at
from test_recuperacao import _falhou_durante_sessao


def add_queue(world, title, start):
    with tx() as conn:
        game = insert(conn, 'games', {'slug': title.lower().replace(' ', '-'), 'title': title, 'status': 'published', 'is_demo': True})
        console = insert(conn, 'consoles', {'code': 'Q-' + str(game['id'])[:8].upper(), 'name': title, 'platform_id': world['platform']['id'],
                                          'status': 'online'})
        insert(conn, 'console_connection_configs', {'console_id': console['id'], 'method': 'simulated', 'validated_at': at(2, 7),
            'video_validated_at': at(2, 7), 'audio_validated_at': at(2, 7), 'control_validated_at': at(2, 7), 'heartbeat_validated_at': at(2, 7)})
        conn.execute('update consoles set is_published=true where id=%s', (console['id'],))
        insert(conn, 'console_game_assignments', {'console_id': console['id'], 'game_id': game['id'],
                                                'starts_at': start, 'ends_at': at(2, 10)})
    return game, console


def test_same_game_and_others_together_ordered_by_time_before_limit(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    for i in range(13):
        add_queue(world, f'A{i:02}', at(2, 9))
    earliest, console = add_queue(world, 'Z primeiro', at(2, 8, 31))
    before = None
    with tx() as conn:
        before = one(conn, "select count(*) n from audit_logs where source='app'")['n']
    response = api.get(f'/reservations/{rid}/recovery')
    assert response.status_code == 200, response.text
    opts = response.json()
    assert opts['same_game'] and opts['other_games']
    assert len(opts['suggestions']) == 12
    assert opts['other_games'][0]['game_id'] == str(earliest['id'])
    assert opts['other_games'][0]['console_id'] == str(console['id'])
    assert [o['starts_at'] for o in opts['other_games']] == sorted(o['starts_at'] for o in opts['other_games'])
    with tx() as conn:
        assert one(conn, "select count(*) n from audit_logs where source='app'")['n'] == before


def test_chosen_console_and_start_are_preserved_or_conflict(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    chosen = api.get(f'/reservations/{rid}/recovery').json()['same_game']
    # A fila ainda terá vaga, porém mais tarde: o jogador precisa confirmar uma nova sugestão.
    with tx() as conn:
        insert(conn, 'blackout_windows', {'console_id': chosen['console_id'], 'starts_at': at(2, 8, 30),
                                        'ends_at': at(2, 9), 'reason': 'Vaga tomada em teste'})
    response = api.post(f'/reservations/{rid}/reschedule', json={'game_id': chosen['game_id'],
        'console_id': chosen['console_id'], 'expected_starts_at': chosen['starts_at']})
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'recovery_slot_changed'
    updated = api.get(f'/reservations/{rid}/recovery').json()['same_game']
    response = api.post(f'/reservations/{rid}/reschedule', json={'game_id': updated['game_id'],
        'console_id': updated['console_id'], 'expected_starts_at': updated['starts_at']})
    assert response.status_code == 200, response.text
    with tx() as conn:
        new = one(conn, 'select * from reservations where id=%s', (response.json()['reservation_id'],))
    assert str(new['console_id']) == chosen['console_id']
    assert new['starts_at'].isoformat() == updated['starts_at']
    assert api.post(f'/reservations/{rid}/platform-refund').status_code == 409


def test_no_slots_still_offers_proportional_refund(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    with tx() as conn:
        conn.execute("update console_game_assignments set status='archived'")
    response = api.get(f'/reservations/{rid}/recovery')
    assert response.status_code == 200, response.text
    assert response.json()['suggestions'] == []
    assert response.json()['refund_cents'] == 5000
    assert api.post(f'/reservations/{rid}/platform-refund').json()['amount_cents'] == 5000


def test_agent_without_capacity_not_suggested(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    # Ocupa toda a janela com outro console do mesmo agente (capacidade = 1).
    other_game, other_console = add_queue(world, 'Capacidade ocupada', at(2, 8))
    with tx() as conn:
        conn.execute('update console_connection_configs set agent_id=%s where console_id=%s',
                     (world['agent']['id'], other_console['id']))
        original = one(conn, 'select * from reservations where id=%s', (rid,))
        assignment = one(conn, 'select id from console_game_assignments where console_id=%s', (other_console['id'],))
        insert(conn, 'reservations', {'code': 'OCUPADA', 'user_id': original['user_id'], 'game_id': other_game['id'],
            'console_id': other_console['id'], 'assignment_id': assignment['id'], 'mode': 'queue', 'minutes': 90, 'setup_minutes': 0,
            'starts_at': at(2, 8, 30), 'ends_at': at(2, 10), 'blocked_until': at(2, 10),
            'status': 'confirmed', 'price_cents': 0, 'total_cents': 0})
        conn.execute('update console_agents set max_simultaneous_consoles=1 where id=%s', (world['agent']['id'],))
    response = api.get(f'/reservations/{rid}/recovery')
    assert response.status_code == 200, response.text
    assert all(o['console_id'] != str(world['console']['id']) for o in response.json()['suggestions'])
    assert response.json()['refund_cents'] == 5000


def test_removed_game_requires_new_suggestions_for_explicit_choice(world, freeze):
    api, rid, _ = _falhou_durante_sessao(world, freeze)
    chosen = api.get(f'/reservations/{rid}/recovery').json()['same_game']
    with tx() as conn:
        conn.execute("update games set status='draft' where id=%s", (chosen['game_id'],))
    response = api.post(f'/reservations/{rid}/reschedule', json={'game_id': chosen['game_id'],
        'console_id': chosen['console_id'], 'expected_starts_at': chosen['starts_at']})
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'recovery_slot_changed'
