"""Edição do cadastro preserva a versão pública e as relações do jogo."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.core.db import insert, one, tx
from app.core import timeutil
from conftest import admin_api, login, make_user, pay, reserve
from test_owner import _owner


@pytest.fixture
def editing(world):
    api, user = _owner('dono_edita')
    cid, gid = world['console']['id'], world['game']['id']
    with tx() as conn:
        conn.execute("update consoles set owner_user_id=%s, owner_review_status='approved', owner_approved_at=%s where id=%s",
                     (user['id'], timeutil.now(), cid))
        conn.execute("update games set created_by=%s, cover_url='https://example.com/old.jpg' where id=%s", (user['id'], gid))
        insert(conn, 'owner_console_rates', {'console_id': cid, 'min_minutes': 10, 'max_minutes': 120,
                                            'rate_unit': 'minute', 'rate_cents': 100})
    return api, user, f'/owner/consoles/{cid}/game-drafts/{gid}'


def proposal(**changes):
    return {'title': 'GTA VI', 'slug': 'gta-vi', 'description': 'Descrição revisada', **changes}


def review(api, gid):
    return next(r for r in api.get('/admin/owner-reviews/game-changes').json() if r['game_id'] == str(gid))


def test_published_edit_keeps_catalog_bookings_and_console(editing, world):
    api, _, path = editing
    player = login(make_user('cliente_edicao'))
    booking = reserve(player, world, 30)
    assert booking.status_code == 201, booking.text
    pay(player, booking.json()['id'])
    response = api.patch(path, json=proposal(cover_url='https://example.com/new.jpg'))
    assert response.status_code == 200, response.text
    public = api.get('/catalog/games/gta-vi').json()
    assert public['cover_url'] == 'https://example.com/old.jpg'
    assert public['description'] != 'Descrição revisada'
    assert 'revision' not in public
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (booking.json()['id'],))['status'] == 'confirmed'
        c = one(conn, 'select * from consoles where id=%s', (world['console']['id'],))
        assert c['is_published'] and c['owner_review_status'] == 'approved'
        assert one(conn, 'select status from console_game_assignments where id=%s', (world['assignment']['id'],))['status'] == 'active'


@pytest.mark.parametrize('approved', [False, True])
def test_review_decision_and_resubmit(editing, world, approved):
    api, user, path = editing
    admin, _ = admin_api()
    with tx() as conn:
        script = insert(conn, 'game_launch_scripts', {'console_id': world['console']['id'], 'game_id': world['game']['id'],
                        'title_id': 'PPSA12345', 'detection_approved_at': timeutil.now()})
    assert api.patch(path, json=proposal()).status_code == 200
    r = review(admin, world['game']['id'])
    assert r['before']['description'] != r['after']['description']
    decision = f"/admin/owner-reviews/game-changes/{r['game_id']}/decision"
    assert admin.post(decision, json={'revision_id': r['revision_id'], 'approve': False, 'notes': ''}).status_code == 422
    response = admin.post(decision, json={'revision_id': r['revision_id'], 'approve': approved, 'notes': 'Ajuste as artes' if not approved else ''})
    assert response.status_code == 200, response.text
    with tx() as conn:
        g = one(conn, 'select * from games where id=%s', (world['game']['id'],))
        assert (g['description'] == 'Descrição revisada') == approved
        assert g['cover_url'] == 'https://example.com/old.jpg'
        assert g['status'] == 'published'
        assert one(conn, 'select * from game_launch_scripts where id=%s', (script['id'],)) == script
        assert one(conn, 'select 1 from notifications where user_id=%s and event_code=%s', (user['id'], 'owner_game_review'))
        assert one(conn, "select 1 from audit_logs where action=%s", ('owner.game_edit_approved' if approved else 'owner.game_edit_rejected',))
    detail = api.get(path).json()
    assert detail['revision']['status'] == ('approved' if approved else 'rejected')
    if not approved:
        assert detail['revision']['notes'] == 'Ajuste as artes'
        assert detail['editable']['description'] == 'Descrição revisada'
        assert api.patch(path, json=proposal(description='Corrigida')).status_code == 200
        assert review(admin, world['game']['id'])['revision_id'] != r['revision_id']


@pytest.mark.parametrize('approved_console', [False, True])
def test_edit_draft_uses_existing_review_flow(editing, world, approved_console):
    api, _, path = editing
    with tx() as conn:
        conn.execute("update games set status='draft' where id=%s", (world['game']['id'],))
        if not approved_console:
            conn.execute("update consoles set is_published=false, owner_review_status='draft', owner_approved_at=null where id=%s", (world['console']['id'],))
    response = api.patch(path, json=proposal())
    assert response.status_code == 200, response.text
    with tx() as conn:
        g = one(conn, 'select * from games where id=%s', (world['game']['id'],))
        assert g['status'] == 'draft' and g['description'] == 'Descrição revisada'
        assert not one(conn, 'select 1 from owner_game_revisions where game_id=%s', (g['id'],))
        assert one(conn, 'select owner_review_status from consoles where id=%s', (world['console']['id'],))['owner_review_status'] == ('changes_pending' if approved_console else 'draft')


def test_replaced_pending_cannot_be_decided_from_old_screen(editing, world):
    api, _, path = editing
    admin, _ = admin_api()
    assert api.patch(path, json=proposal()).status_code == 200
    old = review(admin, world['game']['id'])
    assert api.patch(path, json=proposal(description='Outra versão')).status_code == 200
    decision = f"/admin/owner-reviews/game-changes/{old['game_id']}/decision"
    for approve in (True, False):
        assert admin.post(decision, json={'revision_id': old['revision_id'], 'approve': approve, 'notes': 'Recusar versão antiga'}).status_code == 409
    new = review(admin, world['game']['id'])
    assert admin.post(decision, json={'revision_id': new['revision_id'], 'approve': True}).status_code == 200
    assert admin.post(decision, json={'revision_id': new['revision_id'], 'approve': True}).status_code == 409


def test_simultaneous_edit_and_approval_never_publish_unseen_version(editing, world):
    api, _, path = editing
    admin, _ = admin_api()
    assert api.patch(path, json=proposal()).status_code == 200
    seen = review(admin, world['game']['id'])
    barrier = Barrier(2)

    def edit():
        barrier.wait(timeout=10)
        return api.patch(path, json=proposal(description='Versão não conferida'))

    def approve():
        barrier.wait(timeout=10)
        return admin.post(f"/admin/owner-reviews/game-changes/{seen['game_id']}/decision",
                          json={'revision_id': seen['revision_id'], 'approve': True})

    with ThreadPoolExecutor(max_workers=2) as executor:
        edited, decided = executor.submit(edit), executor.submit(approve)
        assert edited.result(timeout=20).status_code == 200
        assert decided.result(timeout=20).status_code in (200, 409)
    with tx() as conn:
        assert one(conn, 'select description from games where id=%s', (world['game']['id'],))['description'] != 'Versão não conferida'
    assert review(admin, world['game']['id'])['after']['description'] == 'Versão não conferida'


def test_other_owner_and_under_review_denied(editing, world):
    api, _, path = editing
    other, _ = _owner('outro_dono')
    assert other.get(path).status_code == 404
    assert other.patch(path, json=proposal()).status_code == 404
    # Console do próprio atacante não dá acesso ao jogo de outro dono.
    with tx() as conn:
        c = insert(conn, 'consoles', {'code': 'PS5-03', 'name': 'Console de outro dono', 'platform_id': world['platform']['id'],
                                     'owner_user_id': other.get('/me').json()['id']})
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'unconfigured'})
    other_path = path.replace(str(world['console']['id']), str(c['id']))
    assert other.patch(other_path, json=proposal()).status_code == 404
    with tx() as conn:
        conn.execute("update consoles set owner_review_status='submitted' where id=%s", (world['console']['id'],))
    assert api.patch(path, json=proposal()).json()['code'] == 'under_review'


@pytest.mark.parametrize('same_owner', [False, True])
def test_shared_game_blocked_at_edit_and_approval(editing, world, same_owner):
    api, user, path = editing
    admin, _ = admin_api()
    assert api.patch(path, json=proposal()).status_code == 200
    r = review(admin, world['game']['id'])
    with tx() as conn:
        c = insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'Outro console', 'platform_id': world['platform']['id'],
                                     'owner_user_id': user['id'] if same_owner else None})
        insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': world['game']['id'],
                                                'starts_at': world['assignment']['starts_at'], 'ends_at': world['assignment']['ends_at']})
    assert api.patch(path, json=proposal()).json()['code'] == 'game_in_use'
    response = admin.post(f"/admin/owner-reviews/game-changes/{r['game_id']}/decision", json={'revision_id': r['revision_id'], 'approve': True})
    assert response.status_code == 409 and response.json()['code'] == 'game_in_use'


@pytest.mark.parametrize('change', ['deleted', 'metadata'])
def test_changed_base_or_deleted_game_cannot_be_approved(editing, world, change):
    api, _, path = editing
    admin, _ = admin_api()
    assert api.patch(path, json=proposal()).status_code == 200
    r = review(admin, world['game']['id'])
    with tx() as conn:
        if change == 'deleted':
            conn.execute('update games set deleted_at=%s where id=%s', (timeutil.now(), world['game']['id']))
        else:
            conn.execute("update games set description='Edição da equipe' where id=%s", (world['game']['id'],))
    assert admin.post(f"/admin/owner-reviews/game-changes/{r['game_id']}/decision", json={'revision_id': r['revision_id'], 'approve': True}).status_code in (404, 409)


@pytest.mark.parametrize('bad', [
    {'title': ' '}, {'min_minutes': 30, 'max_minutes': 10}, {'max_minutes': 481},
    {'cover_url': 'javascript:alert(1)'}, {'age_rating': '21'}, {'description': 'x' * 5001},
])
def test_same_registration_validation(editing, world, bad):
    api, _, path = editing
    data = proposal(**bad)
    assert api.post(f"/owner/consoles/{world['console']['id']}/game-drafts", json={**data, 'slug': 'outro-slug'}).status_code == 422
    assert api.patch(path, json=data).status_code == 422


@pytest.mark.parametrize('bad', [{'title': 'Outro jogo'}, {'slug': 'outro-jogo'}, {'platform_codes': ['PS4']}])
def test_identity_fields_cannot_change(editing, bad):
    api, _, path = editing
    response = api.patch(path, json=proposal(**bad))
    assert response.status_code == 409 and response.json()['code'] == 'game_identity_locked'


def test_edit_media_genres_and_notifications_are_private_until_approved(editing, world):
    api, _, path = editing
    admin, staff = admin_api()
    assert api.patch(path, json=proposal(cover_url='https://example.com/new.jpg', banner_url='https://example.com/banner.jpg',
                                       release_date='2026-01-01', genres=['Ação', 'Aventura'])).status_code == 200
    pending = api.get(path).json()
    assert pending['editable']['cover_url'] == 'https://example.com/new.jpg'
    assert pending['current']['cover_url'] == 'https://example.com/old.jpg'
    with tx() as conn:
        assert one(conn, "select 1 from notifications where user_id=%s and event_code='staff_incident'", (staff['id'],))
        assert one(conn, "select 1 from notification_deliveries where user_id=%s and event_code='staff_incident'", (staff['id'],))
    # Um PATCH parcial mantém inclusive as artes da proposta anterior.
    assert api.patch(path, json=proposal(description='Nova descrição')).status_code == 200
    r = review(admin, world['game']['id'])
    assert api.post(f"/admin/owner-reviews/game-changes/{r['game_id']}/decision", json={'revision_id': r['revision_id'], 'approve': True}).status_code == 403
    assert admin.post(f"/admin/owner-reviews/game-changes/{r['game_id']}/decision", json={'revision_id': r['revision_id'], 'approve': True}).status_code == 200
    public = api.get('/catalog/games/gta-vi').json()
    assert public['cover_url'] == 'https://example.com/new.jpg'
    assert public['banner_url'] == 'https://example.com/banner.jpg'
    assert public['release_date'] == '2026-01-01'
    assert sorted(public['genres']) == ['Aventura', 'Ação']
    with tx() as conn:
        assert one(conn, "select 1 from notification_deliveries where event_code='owner_game_review'")
