"""BUG-316: remoção lógica não deixa ofertas públicas nem apaga histórico."""
from datetime import timedelta

import pytest

from app.core.db import insert, one, tx
from app.core import timeutil
from conftest import Api, admin_api, login, make_user, reserve


def public_ids(api):
    response = api.get('/catalog/games?q=GTA')
    assert response.status_code == 200, response.text
    return [g['id'] for g in response.json()]


@pytest.mark.parametrize('removal', ['console', 'assignment', 'legacy'])
def test_last_offer_disappears_everywhere_without_deleting_game(world, removal):
    api, _ = admin_api()
    gid, cid, aid = (str(world[k]['id']) for k in ('game', 'console', 'assignment'))
    assert public_ids(api) == [gid]
    assert api.get('/catalog/games/gta-vi').status_code == 200  # aquece caches
    if removal == 'console':
        response = api.delete(f'/admin/consoles/{cid}')
        assert response.status_code == 200, response.text
    elif removal == 'assignment':
        response = api.delete(f'/admin/assignments/{aid}')
        assert response.status_code == 200, response.text
    else:
        with tx() as conn:
            conn.execute('update consoles set deleted_at=%s where id=%s', (timeutil.now(), cid))
    assert public_ids(api) == []
    home = api.get('/catalog/home').json()
    assert home['featured'] is None and home['featured_games'] == []
    assert all(not cards for cards in home['sections'].values())
    assert api.get('/catalog/games/gta-vi').status_code == 404
    quote = api.get('/catalog/games/gta-vi/quote?minutes=30')
    assert quote.status_code == 404
    player = login(make_user('cliente316'))
    assert reserve(player, world, 30).status_code == 409
    with tx() as conn:
        assert one(conn, 'select * from games where id=%s', (gid,))['deleted_at'] is None
        assert one(conn, 'select id from console_game_assignments where id=%s', (aid,))


@pytest.mark.parametrize('status', ['offline', 'maintenance'])
def test_temporary_unavailability_keeps_offer(world, status):
    with tx() as conn:
        conn.execute('update consoles set status=%s where id=%s', (status, world['console']['id']))
    assert public_ids(Api()) == [str(world['game']['id'])]


@pytest.mark.parametrize('ownership', ['platform', 'same', 'different'])
def test_shared_offer_cache_removes_only_deleted_console_and_relink_is_unique(world, ownership):
    api, _ = admin_api()
    owner = make_user('dono_cache316', roles=('owner',)) if ownership != 'platform' else None
    second_owner = make_user('outro_cache316', roles=('owner',)) if ownership == 'different' else owner
    with tx() as conn:
        c = insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'Outro PS5',
                   'platform_id': world['platform']['id'], 'status': 'online',
                   'agent_id': world['agent']['id'], 'owner_user_id': second_owner['id'] if second_owner else None})
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'simulated',
               'validated_at': timeutil.now(), 'agent_id': world['agent']['id'],
               'video_validated_at': timeutil.now(), 'audio_validated_at': timeutil.now(),
               'control_validated_at': timeutil.now(), 'heartbeat_validated_at': timeutil.now()})
        conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
        a = insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': world['game']['id'],
                   'starts_at': world['assignment']['starts_at'], 'ends_at': world['assignment']['ends_at']})
        if owner:
            conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
            for cid in (world['console']['id'], c['id']):
                insert(conn, 'owner_console_rates', {'console_id': cid, 'min_minutes': 10, 'max_minutes': 120,
                       'rate_unit': 'minute', 'rate_cents': 100})
    before = api.get('/catalog/games/gta-vi').json()['availability']['consoles']
    assert len(before) == 2
    response = api.delete(f"/admin/assignments/{a['id']}")
    assert response.status_code == 200, response.text
    after = api.get('/catalog/games/gta-vi').json()['availability']['consoles']
    assert len(after) == 1
    assert public_ids(api) == [str(world['game']['id'])]
    if ownership == 'different':
        assert api.get('/catalog/games?owner=outro_cache316').json() == []
        assert len(api.get('/catalog/games?owner=dono_cache316').json()) == 1
    with tx() as conn:
        insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': world['game']['id'],
               'starts_at': a['starts_at'], 'ends_at': a['ends_at']})
    assert len(api.get('/catalog/games/gta-vi').json()['availability']['consoles']) == 2
    assert public_ids(api) == [str(world['game']['id'])]


def test_fifty_consoles_leave_exactly_thirty_offers_after_twenty_deletions(world):
    api, _ = admin_api()
    ids = [world['console']['id']]
    n = timeutil.now()
    with tx() as conn:
        for i in range(2, 51):
            c = insert(conn, 'consoles', {'code': f'PS5-{i:02}', 'name': f'PS5 {i}',
                       'platform_id': world['platform']['id'], 'status': 'online', 'agent_id': world['agent']['id']})
            insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'simulated',
                   'agent_id': world['agent']['id'], 'validated_at': n, 'video_validated_at': n,
                   'audio_validated_at': n, 'control_validated_at': n, 'heartbeat_validated_at': n})
            conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
            insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': world['game']['id'],
                   'starts_at': world['assignment']['starts_at'], 'ends_at': world['assignment']['ends_at']})
            ids.append(c['id'])
    assert len(api.get('/catalog/games/gta-vi').json()['availability']['consoles']) == 50
    for cid in ids[:20]:
        response = api.delete(f'/admin/consoles/{cid}')
        assert response.status_code == 200, response.text
    remaining = api.get('/catalog/games/gta-vi').json()['availability']['consoles']
    assert len(remaining) == 30
    assert public_ids(api) == [str(world['game']['id'])]
    with tx() as conn:
        assert one(conn, 'select count(*) n from console_game_assignments where game_id=%s',
                   (world['game']['id'],))['n'] == 50


def test_owner_removal_checks_owner_and_assignment_and_preserves_other_games(world):
    from test_owner import _owner

    api, user = _owner('dono316')
    other, _ = _owner('outro316')
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], cid))
        g = insert(conn, 'games', {'slug': 'outro316', 'title': 'Outro jogo', 'status': 'published', 'is_demo': True})
        a = insert(conn, 'console_game_assignments', {'console_id': cid, 'game_id': g['id'],
                   'starts_at': world['assignment']['ends_at'],
                   'ends_at': world['assignment']['ends_at'] + timedelta(hours=1)})
    path = f"/owner/consoles/{cid}/games/{world['assignment']['id']}"
    assert other.delete(path).status_code == 404
    assert api.delete(path).status_code == 200
    assert public_ids(api) == []
    games = api.get('/catalog/games').json()
    assert [x['id'] for x in games] == [str(g['id'])]
    with tx() as conn:
        assert one(conn, 'select status from console_game_assignments where id=%s', (a['id'],))['status'] == 'active'
