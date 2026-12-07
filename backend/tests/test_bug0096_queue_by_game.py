"""Fila da página do jogo filtrada por jogo, mantendo playing_now do console (BUG-0096)."""
from app.core.db import insert, tx
from app.services import scheduling
from conftest import Api, at, login, make_user, pay, reserve


def _add_game_on_console(world, slug: str, title: str) -> dict:
    with tx() as conn:
        g = insert(conn, 'games', {
            'slug': slug,
            'title': title,
            'status': 'published',
            'is_demo': True,
            'min_minutes': 10,
            'max_minutes': 120,
        })
        insert(conn, 'game_platforms', {'game_id': g['id'], 'platform_id': world['platform']['id']})
        insert(conn, 'console_game_assignments', {
            'console_id': world['console']['id'],
            'game_id': g['id'],
            'starts_at': at(2, 8),
            'ends_at': at(2, 10),
        })
    return g


def _reserve_queue_and_pay(api: Api, game_id, minutes: int = 10) -> str:
    r = api.post('/reservations', json={
        'game_id': str(game_id),
        'minutes': minutes,
        'mode': 'queue',
        'accept_policy': True,
    })
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    p = pay(api, rid)
    assert p.status_code == 200, p.text
    return rid


def test_empty_queue_returns_empty_list_and_zero_size(world):
    api = Api()
    detail = api.get('/catalog/games/gta-vi')
    assert detail.status_code == 200, detail.text
    c = detail.json()['availability']['consoles'][0]
    assert c['queue'] == []
    assert c['queue_size'] == 0
    assert c['playing_now'] is None


def test_single_game_console_queue_unchanged(world):
    user = make_user('jogador_unico')
    api = login(user)
    _reserve_queue_and_pay(api, world['game']['id'])

    detail = api.get('/catalog/games/gta-vi')
    assert detail.status_code == 200, detail.text
    c = detail.json()['availability']['consoles'][0]
    assert c['queue_size'] == 1
    assert len(c['queue']) == 1
    assert c['queue'][0]['username'] == 'jogador_unico'
    assert c['queue'][0]['is_me'] is True
    assert c['queue'][0]['position'] == 1


def test_two_games_same_console_filter_queue_and_is_me_independently(world):
    game_b = _add_game_on_console(world, 'elden-ring', 'Elden Ring')
    user_a = make_user('jogador_a')
    user_b = make_user('jogador_b')
    api_a = login(user_a)
    api_b = login(user_b)

    _reserve_queue_and_pay(api_a, world['game']['id'])
    _reserve_queue_and_pay(api_b, game_b['id'])

    with tx() as conn:
        sum_a = scheduling.availability_summary(conn, world['game'], viewer_id=user_a['id'])
        sum_b_as_a = scheduling.availability_summary(conn, game_b, viewer_id=user_a['id'])

    ca = sum_a['consoles'][0]
    assert ca['queue_size'] == 1
    assert [x['username'] for x in ca['queue']] == ['jogador_a']
    assert ca['queue'][0]['is_me'] is True

    cb_as_a = sum_b_as_a['consoles'][0]
    assert cb_as_a['queue_size'] == 1
    assert [x['username'] for x in cb_as_a['queue']] == ['jogador_b']
    assert cb_as_a['queue'][0]['is_me'] is False

    # Também via API HTTP: usuário A abrindo B não aparece como is_me em B, e B vê a si mesmo em B.
    resp_b_as_a = api_a.get('/catalog/games/elden-ring')
    assert resp_b_as_a.status_code == 200, resp_b_as_a.text
    api_cb_as_a = resp_b_as_a.json()['availability']['consoles'][0]
    assert api_cb_as_a['queue_size'] == 1
    assert [x['username'] for x in api_cb_as_a['queue']] == ['jogador_b']
    assert all(x['is_me'] is False for x in api_cb_as_a['queue'])

    resp_b_as_b = api_b.get('/catalog/games/elden-ring')
    assert resp_b_as_b.status_code == 200, resp_b_as_b.text
    api_cb_as_b = resp_b_as_b.json()['availability']['consoles'][0]
    assert api_cb_as_b['queue_size'] == 1
    assert api_cb_as_b['queue'][0]['username'] == 'jogador_b'
    assert api_cb_as_b['queue'][0]['is_me'] is True


def test_playing_now_from_other_game_still_shown_on_console(world, freeze):
    game_b = _add_game_on_console(world, 'elden-ring', 'Elden Ring')
    user_a = make_user('jogador_ativo')
    user_b = make_user('jogador_fila_b')
    api_a = login(user_a)
    api_b = login(user_b)

    freeze(at(2, 8))
    r_a = reserve(api_a, world, 30)
    assert r_a.status_code == 201, r_a.text
    rid_a = r_a.json()['id']
    assert pay(api_a, rid_a).status_code == 200
    _reserve_queue_and_pay(api_b, game_b['id'])

    joined = api_a.post(f'/reservations/{rid_a}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text

    freeze(at(2, 8, 10))
    resp_b = api_b.get('/catalog/games/elden-ring')
    assert resp_b.status_code == 200, resp_b.text
    cb = resp_b.json()['availability']['consoles'][0]
    assert cb['playing_now'] == 'jogador_ativo'
    assert cb['queue_size'] == 1
    assert [x['username'] for x in cb['queue']] == ['jogador_fila_b']
    assert cb['queue'][0]['is_me'] is True
