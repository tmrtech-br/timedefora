from app.core.db import insert, one, tx
from conftest import enrollment_payload, admin_api, at, login, make_user


def test_list_excludes_unlinked_game_with_saved_script_and_restores_on_relink(world):
    api, _ = admin_api()
    cid = world['console']['id']
    gid = world['game']['id']

    with tx() as conn:
        pending_game = insert(conn, 'games', {
            'slug': 'astro-bot',
            'title': 'Astro Bot',
            'status': 'published',
            'is_demo': True,
            'min_minutes': 10,
            'max_minutes': 120,
        })
        insert(conn, 'game_platforms', {'game_id': pending_game['id'], 'platform_id': world['platform']['id']})
        insert(conn, 'console_game_assignments', {
            'console_id': cid,
            'game_id': pending_game['id'],
            'starts_at': at(2, 8),
            'ends_at': at(2, 10),
            'status': 'pending_review',
        })

    save = api.put(f'/admin/consoles/{cid}/launch-scripts/{gid}', json={'steps': ['cross', 'wait:2'], 'images': {}})
    assert save.status_code == 200, save.text

    listed = api.get(f'/admin/consoles/{cid}/launch-scripts')
    assert listed.status_code == 200, listed.text
    games = {g['game_id']: g for g in listed.json()['games']}
    assert set(games) == {str(gid), str(pending_game['id'])}
    assert games[str(gid)]['steps'] == ['cross', 'wait:2']

    with tx() as conn:
        conn.execute('delete from console_game_assignments where console_id=%s and game_id=%s', (cid, gid))
        saved_script = one(conn, 'select steps from game_launch_scripts where console_id=%s and game_id=%s', (cid, gid))
        assert saved_script is not None
        assert saved_script['steps'] == ['cross', 'wait:2']

    after_unlink = api.get(f'/admin/consoles/{cid}/launch-scripts')
    assert after_unlink.status_code == 200, after_unlink.text
    assert [g['game_id'] for g in after_unlink.json()['games']] == [str(pending_game['id'])]

    with tx() as conn:
        insert(conn, 'console_game_assignments', {
            'console_id': cid,
            'game_id': gid,
            'starts_at': at(2, 8),
            'ends_at': at(2, 10),
            'status': 'active',
        })

    after_relink = api.get(f'/admin/consoles/{cid}/launch-scripts')
    assert after_relink.status_code == 200, after_relink.text
    relinked_games = {g['game_id']: g for g in after_relink.json()['games']}
    assert set(relinked_games) == {str(gid), str(pending_game['id'])}
    assert relinked_games[str(gid)]['steps'] == ['cross', 'wait:2']


def test_owner_list_also_excludes_unlinked_game_with_saved_script(world):
    owner = make_user('locador_roteiros', roles=('client', 'owner'))
    owner_api = login(owner)
    policy = owner_api.get('/owner/terms').json()
    assert owner_api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200

    cid = world['console']['id']
    gid = world['game']['id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], cid))

    admin, _ = admin_api()
    assert admin.put(f'/admin/consoles/{cid}/launch-scripts/{gid}', json={'steps': ['ps'], 'images': {}}).status_code == 200

    assert [g['game_id'] for g in owner_api.get(f'/owner/consoles/{cid}/launch-scripts').json()['games']] == [str(gid)]

    with tx() as conn:
        conn.execute('delete from console_game_assignments where console_id=%s and game_id=%s', (cid, gid))

    assert owner_api.get(f'/owner/consoles/{cid}/launch-scripts').json()['games'] == []

    with tx() as conn:
        insert(conn, 'console_game_assignments', {
            'console_id': cid,
            'game_id': gid,
            'starts_at': at(2, 8),
            'ends_at': at(2, 10),
            'status': 'active',
        })

    relinked = owner_api.get(f'/owner/consoles/{cid}/launch-scripts').json()['games']
    assert len(relinked) == 1
    assert relinked[0]['game_id'] == str(gid)
    assert relinked[0]['steps'] == ['ps']


def test_delete_assignment_hides_game_from_detection_even_with_expired_link_and_preserves_recognition(world):
    api, _ = admin_api()
    cid = world['console']['id']
    gid = world['game']['id']
    aid = world['assignment']['id']

    with tx() as conn:
        insert(conn, 'console_game_assignments', {
            'console_id': cid,
            'game_id': gid,
            'starts_at': at(2, 5),
            'ends_at': at(2, 6),
            'status': 'active',
        })

    save_title = api.put(f'/admin/consoles/{cid}/launch-scripts/{gid}/title', json={
        'title_id': 'PPSA12345',
        'title_name': 'GTA VI',
    })
    assert save_title.status_code == 200, save_title.text

    deleted = api.delete(f'/admin/assignments/{aid}')
    assert deleted.status_code == 200, deleted.text

    listed = api.get(f'/admin/consoles/{cid}/launch-scripts')
    assert listed.status_code == 200, listed.text
    assert listed.json()['games'] == []

    with tx() as conn:
        saved = one(conn, 'select title_id from game_launch_scripts where console_id=%s and game_id=%s', (cid, gid))
        assert saved is not None and saved['title_id'] == 'PPSA12345'

    relinked = api.post('/admin/assignments', json={
        'console_id': str(cid),
        'game_id': str(gid),
        'starts_at': at(2, 8).isoformat(),
        'ends_at': at(2, 10).isoformat(),
    })
    assert relinked.status_code == 201, relinked.text

    after_relink = api.get(f'/admin/consoles/{cid}/launch-scripts')
    assert after_relink.status_code == 200, after_relink.text
    games = after_relink.json()['games']
    assert len(games) == 1
    assert games[0]['game_id'] == str(gid)
    assert games[0]['title_id'] == 'PPSA12345'


def test_card385_list_exposes_game_status_and_publish_updates_it(world):
    api, _ = admin_api()
    cid = world['console']['id']
    gid = world['game']['id']
    with tx() as conn:
        conn.execute("update games set status='draft' where id=%s", (gid,))
    games = {g['game_id']: g for g in api.get(f'/admin/consoles/{cid}/launch-scripts').json()['games']}
    assert games[str(gid)]['game_status'] == 'draft'

    published = api.patch(f'/admin/games/{gid}', json={'status': 'published'})
    assert published.status_code == 200, published.text
    games = {g['game_id']: g for g in api.get(f'/admin/consoles/{cid}/launch-scripts').json()['games']}
    assert games[str(gid)]['game_status'] == 'published'


def test_card385_operator_cannot_publish_game_403(world):
    api, _ = admin_api('operador385', role='operator')
    gid = world['game']['id']
    with tx() as conn:
        conn.execute("update games set status='draft' where id=%s", (gid,))
    denied = api.patch(f'/admin/games/{gid}', json={'status': 'published'})
    assert denied.status_code == 403, denied.text
    with tx() as conn:
        assert one(conn, 'select status from games where id=%s', (gid,))['status'] == 'draft'
