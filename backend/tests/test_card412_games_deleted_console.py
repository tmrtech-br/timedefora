"""Card 412: jogo cujo console foi excluído sai da tela de Jogos, sem apagar dado.
Card 413: a lista de consoles informa o proprietário."""
from app.core.db import all_, insert, one, tx
from tests.conftest import admin_api, at, make_user


def _game(conn, slug, title):
    return insert(conn, 'games', {'slug': slug, 'title': title, 'status': 'published', 'min_minutes': 10, 'max_minutes': 60})


def _assign(conn, console_id, game_id, status='active'):
    insert(conn, 'console_game_assignments', {'console_id': console_id, 'game_id': game_id,
                                             'starts_at': at(2, 10), 'ends_at': at(2, 12), 'status': status})


def _removed(api) -> dict:
    resp = api.get('/admin/games')
    assert resp.status_code == 200, resp.text
    return {item['title']: item['console_removed'] for item in resp.json()}


def test_deleting_console_hides_only_games_without_another_active_console(world):
    api, _ = admin_api()
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")
        extra = insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'PS5 extra', 'platform_id': plat['id'],
                                          'status': 'online', 'agent_id': world['agent']['id']})
        only_extra = _game(conn, 'so-no-extra', 'Só no extra')
        shared = _game(conn, 'nos-dois', 'Nos dois')
        _game(conn, 'nunca-vinculado', 'Nunca vinculado')
        _assign(conn, extra['id'], only_extra['id'])
        _assign(conn, extra['id'], shared['id'])
        _assign(conn, world['console']['id'], shared['id'], 'pending_review')

    assert _removed(api) == {world['game']['title']: False, 'Só no extra': False, 'Nos dois': False, 'Nunca vinculado': False}

    deleted = api.delete(f"/admin/consoles/{extra['id']}", json={'reason': 'teste card 412'})
    assert deleted.status_code == 200, deleted.text

    assert _removed(api) == {world['game']['title']: False, 'Só no extra': True, 'Nos dois': False, 'Nunca vinculado': False}
    # Nada é apagado: o jogo e o histórico do vínculo continuam gravados.
    with tx() as conn:
        assert one(conn, 'select deleted_at from games where id=%s', (only_extra['id'],))['deleted_at'] is None
        assert len(all_(conn, 'select id from console_game_assignments where console_id=%s', (extra['id'],))) == 2


def test_console_list_informs_owner_name(world):
    api, _ = admin_api()
    owner = make_user(username='dono_beta', roles=('client', 'owner'))
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")
        insert(conn, 'consoles', {'code': 'PS5-03', 'name': 'PS5 do Beta', 'platform_id': plat['id'], 'status': 'online',
                                  'agent_id': world['agent']['id'], 'owner_user_id': owner['id']})

    resp = api.get('/admin/consoles')
    assert resp.status_code == 200, resp.text
    owners = {c['code']: c.get('owner_name') for c in resp.json()}
    assert owners['PS5-03'] == 'dono_beta'
    assert owners[world['console']['code']] is None


def _extra_console(conn, world):
    plat = one(conn, "select id from platforms where code='PS5'")
    return insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'PS5 extra', 'platform_id': plat['id'],
                                     'status': 'online', 'agent_id': world['agent']['id']})


def test_game_unlinked_before_console_deletion_stays_listed(world):
    api, _ = admin_api()
    with tx() as conn:
        extra = _extra_console(conn, world)
        unlinked = _game(conn, 'desvinculado', 'Desvinculado antes')
        _assign(conn, extra['id'], unlinked['id'], 'cancelled')

    deleted = api.delete(f"/admin/consoles/{extra['id']}", json={'reason': 'teste card 412'})
    assert deleted.status_code == 200, deleted.text

    assert _removed(api)['Desvinculado antes'] is False


def test_coming_soon_game_stays_listed_after_console_deletion(world):
    api, _ = admin_api()
    with tx() as conn:
        extra = _extra_console(conn, world)
        soon = _game(conn, 'em-breve', 'Jogo em breve')
        conn.execute('update games set is_coming_soon=true where id=%s', (soon['id'],))
        _assign(conn, extra['id'], soon['id'])

    deleted = api.delete(f"/admin/consoles/{extra['id']}", json={'reason': 'teste card 412'})
    assert deleted.status_code == 200, deleted.text

    assert _removed(api)['Jogo em breve'] is False
