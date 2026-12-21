"""MEL-0066: contratos HTTP e travas em PostgreSQL isolado (TEST_DATABASE_URL)."""
import psycopg
import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from app.services import game_offerings, scheduling
from conftest import add_pix, enrollment_payload, TEST_DB, admin_api, at, login, make_user, pay, reserve


def recognition(conn, cid, gid, approved=True, title='CUSA00001', submitted=False, rejected=False):
    return insert(conn, 'game_launch_scripts', {
        'console_id': cid, 'game_id': gid, 'title_id': title,
        'detection_approved_at': timeutil.now() if approved else None,
        'detection_submitted_at': timeutil.now() if submitted else None,
        'detection_notes': 'Refaça o reconhecimento.' if rejected else None,
    })


@pytest.fixture
def inventory(world):
    cid, gid = world['console']['id'], world['game']['id']
    with tx() as conn:
        conn.execute('update consoles set is_published=false where id=%s', (cid,))
        conn.execute("update console_connection_configs set method='remote_play_native' where console_id=%s", (cid,))
        recognition(conn, cid, gid)
        hidden = insert(conn, 'games', {'slug': 'jogo-oculto', 'title': 'Jogo oculto', 'status': 'published',
                                       'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
        insert(conn, 'game_platforms', {'game_id': hidden['id'], 'platform_id': world['platform']['id']})
        insert(conn, 'console_game_assignments', {'console_id': cid, 'game_id': hidden['id'],
                                                 'starts_at': at(2, 10), 'ends_at': at(2, 12)})
    return {**world, 'hidden': hidden}


def publisher(inventory, role):
    cid = inventory['console']['id']
    admin, _ = admin_api()
    if role == 'admin':
        return admin, f'/admin/consoles/{cid}/publish'
    user = make_user('locador_reconhecimento', roles=('client', 'owner'))
    owner = login(user)
    terms = owner.get('/owner/terms').json()
    assert owner.post('/owner/enrollment', json=enrollment_payload(terms)).status_code == 200
    with tx() as conn:
        conn.execute('''update consoles set owner_user_id=%s, owner_review_status='approved', owner_approved_at=%s,
                        network_download_mbps=100, network_upload_mbps=50, network_tested_at=%s where id=%s''',
                     (user['id'], timeutil.now(), timeutil.now(), cid))
        insert(conn, 'owner_console_rates', {'console_id': cid, 'min_minutes': 10, 'max_minutes': 120,
                                             'rate_unit': 'minute', 'rate_cents': 100})
        add_pix(conn, user['id'])
    return owner, f'/owner/consoles/{cid}/publish'


@pytest.mark.parametrize('role', ['admin', 'owner'])
def test_partial_publication_hides_only_unrecognized_game(inventory, role):
    api, path = publisher(inventory, role)
    result = api.post(path)
    assert result.status_code == 200, result.text
    assert result.json()['is_published']
    cid = inventory['console']['id']
    report = (api.get(f'/owner/consoles/{cid}/review').json() if role == 'owner' else result.json())['publication_games']
    assert report['offered_count'] == 1
    assert report['excluded_games'] == [{'game_id': str(inventory['hidden']['id']), 'title': 'Jogo oculto'}]
    catalog = api.get('/catalog/games').json()
    assert str(inventory['game']['id']) in {g['id'] for g in catalog}
    assert str(inventory['hidden']['id']) not in {g['id'] for g in catalog}
    assert api.get('/catalog/games/jogo-oculto').status_code == 404
    with tx() as conn:
        assert scheduling.eligible_consoles(conn, inventory['game']['id'])
        assert not scheduling.eligible_consoles(conn, inventory['hidden']['id'])
        assert not scheduling.find_slots(conn, inventory['hidden']['id'], 10, 'scheduled', at(2, 10))
        assert all(w['game_id'] != inventory['hidden']['id'] for w, _ in scheduling.recovery_queue_slots(conn, 10))
    client = login(make_user('cliente_reconhecimento'))
    denied = reserve(client, {**inventory, 'game': inventory['hidden']}, 10, 'scheduled', at(2, 10))
    assert denied.status_code == 409, denied.text
    allowed = reserve(client, inventory, 10, 'scheduled', at(2, 9))
    assert allowed.status_code == 201, allowed.text


@pytest.mark.parametrize('role', ['admin', 'owner'])
@pytest.mark.parametrize('state', ['missing', 'pending', 'rejected', 'no_title'])
def test_zero_approved_does_not_publish(inventory, role, state):
    cid, gid = inventory['console']['id'], inventory['game']['id']
    api, path = publisher(inventory, role)
    with tx() as conn:
        conn.execute('delete from game_launch_scripts where console_id=%s', (cid,))
        if state != 'missing':
            recognition(conn, cid, gid, approved=state == 'no_title', title=None if state == 'no_title' else 'CUSA00001',
                        submitted=state == 'pending', rejected=state == 'rejected')
    response = api.post(path)
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'no_recognized_games'
    assert 'nenhum jogo' in response.json()['detail']
    with tx() as conn:
        assert not one(conn, 'select is_published from consoles where id=%s', (cid,))['is_published']


@pytest.mark.parametrize('role', ['admin', 'owner'])
def test_simulated_does_not_need_recognition(inventory, role):
    api, path = publisher(inventory, role)
    with tx() as conn:
        conn.execute('delete from game_launch_scripts where console_id=%s', (inventory['console']['id'],))
        conn.execute("update console_connection_configs set method='simulated' where console_id=%s", (inventory['console']['id'],))
    result = api.post(path)
    assert result.status_code == 200, result.text
    assert result.json()['publication_games']['offered_count'] == 2


def test_simulated_admin_can_publish_without_any_assignment(world):
    api, _ = admin_api()
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update consoles set is_published=false where id=%s', (cid,))
        conn.execute('delete from console_game_assignments where console_id=%s', (cid,))
        conn.execute('delete from game_launch_scripts where console_id=%s', (cid,))
    result = api.post(f'/admin/consoles/{cid}/publish')
    assert result.status_code == 200, result.text
    assert result.json()['is_published']
    assert result.json()['publication_games']['offered_count'] == 0


@pytest.mark.parametrize('published,status,assignment_status,deleted,simulated', [
    (False, 'online', 'active', False, False),
    (True, 'offline', 'active', False, False),
    (False, 'offline', 'pending_review', False, False),
    (False, 'offline', 'pending_review', False, True),
    (False, 'offline', 'active', True, False),
])
def test_catalog_visibility_requires_existing_console_and_recognition(inventory, published, status, assignment_status, deleted, simulated):
    api, _ = admin_api()
    cid, gid = inventory['console']['id'], inventory['game']['id']
    with tx() as conn:
        conn.execute('update consoles set is_published=%s, status=%s, deleted_at=%s where id=%s',
                     (published, status, timeutil.now() if deleted else None, cid))
        conn.execute('update console_game_assignments set status=%s where console_id=%s', (assignment_status, cid))
        if simulated:
            conn.execute("update console_connection_configs set method='simulated' where console_id=%s", (cid,))
            conn.execute('delete from game_launch_scripts where console_id=%s', (cid,))
        assert not scheduling.eligible_consoles(conn, gid)
    games = api.get('/catalog/games').json()
    # BUG-316: exclusão definitiva remove a oferta, sem confundir com offline.
    assert (str(gid) in {g['id'] for g in games}) == (not deleted)
    assert api.get(f"/catalog/games/{inventory['game']['slug']}").status_code == (404 if deleted else 200)
    assert (str(inventory['hidden']['id']) in {g['id'] for g in games}) == (simulated and not deleted)


def test_assignment_added_after_publication_requires_its_own_approval(inventory):
    api, path = publisher(inventory, 'admin')
    assert api.post(path).status_code == 200
    cid = inventory['console']['id']
    with tx() as conn:
        later = insert(conn, 'games', {'slug': 'posterior', 'title': 'Posterior', 'status': 'published', 'is_demo': True})
        insert(conn, 'game_platforms', {'game_id': later['id'], 'platform_id': inventory['platform']['id']})
    linked = api.post('/admin/assignments', json={'console_id': str(cid), 'game_id': str(later['id']),
                                               'starts_at': at(2, 12).isoformat(), 'ends_at': at(2, 14).isoformat()})
    assert linked.status_code == 201, linked.text
    with tx() as conn:
        assert not scheduling.eligible_consoles(conn, later['id'])
        recognition(conn, cid, later['id'])
        assert scheduling.eligible_consoles(conn, later['id'])


def test_new_reservation_rechecks_recognition_after_console_lock(inventory, monkeypatch):
    api, path = publisher(inventory, 'admin')
    assert api.post(path).status_code == 200
    original = scheduling.lock_consoles_for_capacity

    def revoke_between_reads(conn, ids):
        original(conn, ids)
        conn.execute('update game_launch_scripts set detection_approved_at=null where console_id=%s', (inventory['console']['id'],))

    monkeypatch.setattr(scheduling, 'lock_consoles_for_capacity', revoke_between_reads)
    client = login(make_user('cliente_corrida'))
    response = reserve(client, inventory, 10, 'scheduled', at(2, 9))
    assert response.status_code == 409, response.text
    with tx() as conn:
        assert one(conn, 'select count(*) n from reservations')['n'] == 0


def test_existing_reservation_can_pay_and_start_without_recognition(world, freeze, monkeypatch):
    from app.gamebridge.registry import _ADAPTERS

    client = login(make_user('cliente_anterior'))
    response = reserve(client, world, 10, 'scheduled', at(2, 9))
    assert response.status_code == 201, response.text
    rid = response.json()['id']
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native' where console_id=%s", (world['console']['id'],))
        assert not scheduling.eligible_consoles(conn, world['game']['id'])
    # Só o adaptador de teste atende: nenhuma chamada a console físico.
    monkeypatch.setitem(_ADAPTERS, 'remote_play_native', _ADAPTERS['simulated'])
    paid = pay(client, rid)
    assert paid.status_code == 200, paid.text
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'confirmed'
    freeze(at(2, 9))
    joined = client.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text


@pytest.mark.parametrize('mutation', ['reject', 'delete', 'change_method'])
def test_recognition_remains_stable_until_transaction_end(inventory, mutation):
    cid = inventory['console']['id']
    with tx() as conn:
        conn.execute('select id from consoles where id=%s for update', (cid,))
        game_offerings.require_publishable(conn, cid)
        with psycopg.connect(TEST_DB) as other:
            other.execute("set local lock_timeout='100ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                if mutation == 'reject':
                    other.execute('update game_launch_scripts set detection_approved_at=null where console_id=%s', (cid,))
                elif mutation == 'delete':
                    other.execute('delete from game_launch_scripts where console_id=%s', (cid,))
                else:
                    other.execute("update console_connection_configs set method='unconfigured' where console_id=%s", (cid,))
            other.rollback()


def test_blocked_publication_message_names_games_and_paths(inventory):
    """Card #332 no PostgreSQL real: a consulta do motivo roda junto da trava de publicação."""
    cid, gid = inventory['console']['id'], inventory['game']['id']
    api, path = publisher(inventory, 'admin')
    with tx() as conn:
        conn.execute("update games set status='draft' where id=%s", (gid,))
        conn.execute("update console_game_assignments set status='cancelled' where game_id=%s",
                     (inventory['hidden']['id'],))
        title = one(conn, 'select title from games where id=%s', (gid,))['title']
    response = api.post(path)
    assert response.status_code == 409, response.text
    assert response.json()['code'] == 'no_recognized_games'
    detail = response.json()['detail']
    assert f'no Catálogo: {title}' in detail
    assert 'Jogo oculto' not in detail   # há vínculo vigente: o cancelado não entra
    with tx() as conn:
        conn.execute("update console_game_assignments set status='cancelled' where console_id=%s", (cid,))
    detail = api.post(path).json()['detail']
    assert 'vincule novamente em "Vínculo de jogos": ' in detail and 'Jogo oculto' in detail
