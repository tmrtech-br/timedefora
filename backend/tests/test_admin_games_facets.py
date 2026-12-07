from app.core.db import insert, one, tx
from app.routers.admin import _game_view
from tests.conftest import admin_api, at, make_user


def test_list_games_includes_facets_and_game_view_excludes_them(world):
    api, _ = admin_api()
    owner = make_user(username='dono_alfa', roles=('client', 'owner'))
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")
        ag = world['agent']
        owned_console = insert(
            conn,
            'consoles',
            {
                'code': 'PS5-02',
                'name': 'PS5 do Alfa',
                'platform_id': plat['id'],
                'status': 'online',
                'agent_id': ag['id'],
                'owner_user_id': owner['id'],
            },
        )
        insert(
            conn,
            'console_game_assignments',
            {
                'console_id': owned_console['id'],
                'game_id': world['game']['id'],
                'starts_at': at(2, 10),
                'ends_at': at(2, 12),
                'status': 'pending_review',
            },
        )
        unassigned = insert(
            conn,
            'games',
            {'slug': 'jogo-sem-console', 'title': 'Jogo Sem Console', 'status': 'draft', 'min_minutes': 10, 'max_minutes': 60},
        )
        raw_game = one(conn, 'select * from games where id=%s', (world['game']['id'],))
        view = _game_view(conn, raw_game)
        assert 'console_names' not in view
        assert 'owner_names' not in view

    resp = api.get('/admin/games')
    assert resp.status_code == 200, resp.text
    items = {item['id']: item for item in resp.json()}

    gta = items[str(world['game']['id'])]
    assert gta['console_names'] == ['PS5 do Alfa', 'PS5 nº 01']
    assert gta['owner_names'] == ['dono_alfa', 'Time de Fora']

    draft = items[str(unassigned['id'])]
    assert draft['console_names'] == []
    assert draft['owner_names'] == []

    detail = api.get(f"/admin/games/{world['game']['id']}")
    assert detail.status_code == 200, detail.text
    assert 'console_names' not in detail.json()
    assert 'owner_names' not in detail.json()
