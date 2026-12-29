"""MEL-0049: bloqueios de cadastro e padrão seguro no banco descartável."""
import base64
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.core.db import insert, tx
from app.core.errors import AppError
from app.services import multiplayer
from conftest import make_user


def _setup(world, *, same=False):
    owner = make_user('mel0049_owner', roles=('owner',))
    with tx() as conn:
        cid, agent = world['console']['id'], world['agent']['id']
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], cid))
        primary = insert(conn, 'psn_accounts', {'label': 'primary', 'agent_id': agent,
            'owner_user_id': owner['id'], 'status': 'linked', 'account_id': '101'})
        guest = insert(conn, 'psn_accounts', {'label': 'guest', 'agent_id': agent,
            'owner_user_id': owner['id'], 'status': 'linked', 'account_id': '101' if same else '102',
            'multiplayer_guest': True})
        conn.execute('update consoles set owner_requested_psn_account_id=%s where id=%s', (primary['id'], cid))
    return owner, cid, guest['id']


def test_defaults_and_allowlist(world):
    with tx() as conn:
        cid = world['console']['id']
        assert conn.execute('select multiplayer_sale_enabled,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone() == {'multiplayer_sale_enabled': False, 'guest_psn_account_id': None}
        assert not multiplayer.allowed(conn, '8e1b1b41-f605-4cf3-af2c-89ea6da44916')
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)", (Jsonb(['8e1b1b41-f605-4cf3-af2c-89ea6da44916']),))
        assert multiplayer.allowed(conn, '8e1b1b41-f605-4cf3-af2c-89ea6da44916')
        assert not multiplayer.allowed(conn, '8e1b1b41-f605-4cf3-af2c-89ea6da44917')


def test_identity_comparison_and_tokens(world):
    owner, cid, guest = _setup(world, same=True)
    with tx() as conn:
        with pytest.raises(AppError):
            multiplayer.validate_guest(conn, cid, guest)
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute("update psn_accounts set credentials_enc='secret' where id=%s", (guest,))


def test_guest_identity_change_disables_sale(world):
    _, cid, guest = _setup(world)
    with tx() as conn:
        multiplayer.validate_guest(conn, cid, guest)
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
        conn.execute("update psn_accounts set account_id='103' where id=%s", (guest,))
        row = conn.execute('select multiplayer_sale_enabled,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        assert row == {'multiplayer_sale_enabled': False, 'guest_psn_account_id': None}


def test_db_normalizes_base64(world):
    encoded = base64.b64encode((101).to_bytes(8, 'little')).decode()
    with tx() as conn:
        assert conn.execute('select public.mel0049_account(%s) = public.mel0049_account(%s) as equal', ('101', encoded)).fetchone()['equal']


def test_guest_oauth_discards_tokens(world, monkeypatch):
    from datetime import datetime, timezone
    from app.routers.psn_accounts import finish_account_login, FinishLogin
    owner, cid, guest = _setup(world)
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)", (Jsonb([str(owner['id'])]),))
        conn.execute('update psn_accounts set login_started_at=%s where id=%s', (datetime.now(timezone.utc),guest))
    monkeypatch.setattr('app.routers.psn_accounts.psn_oauth.login', lambda _: ({'access_token': 'private-access', 'refresh_token': 'private-refresh'}, {'account_id': '103', 'online_id': 'hidden'}))
    result = finish_account_login(guest, FinishLogin(redirect_url='https://example.invalid/callback'), str(owner['id']))
    assert 'account_id' not in result and 'online_id' not in result
    with tx() as conn:
        row = conn.execute('select account_id,credentials_enc,online_id from psn_accounts where id=%s', (guest,)).fetchone()
        assert row == {'account_id': '103', 'credentials_enc': None, 'online_id': None}


def test_two_consoles_cannot_bind_same_sony_identity(world):
    owner, cid, guest = _setup(world)
    with tx() as conn:
        agent = world['agent']['id']
        other = insert(conn, 'consoles', {'code':'PS5-02', 'name':'PS5 02', 'platform_id':world['platform']['id'], 'status':'offline', 'owner_user_id':owner['id'], 'agent_id':agent})
        insert(conn, 'console_connection_configs', {'console_id':other['id'], 'method':'simulated', 'agent_id':agent, 'connection_status':'offline'})
        guest2 = insert(conn, 'psn_accounts', {'label':'guest2', 'agent_id':agent, 'owner_user_id':owner['id'], 'status':'linked', 'account_id':base64.b64encode((102).to_bytes(8,'little')).decode(), 'multiplayer_guest':True})['id']
    barrier = Barrier(2)
    def bind(console, account):
        barrier.wait(timeout=10)
        try:
            with tx() as conn:
                conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (account,console))
            return True
        except (psycopg.errors.UniqueViolation, psycopg.errors.CheckViolation, psycopg.errors.DeadlockDetected):
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda v: bind(*v), [(cid,guest),(other['id'],guest2)]))
    assert sorted(results) == [False, True]


def test_guest_cannot_be_primary_or_change_purpose(world):
    _, cid, guest = _setup(world)
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute('update consoles set owner_requested_psn_account_id=%s where id=%s', (guest,cid))
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute('update psn_accounts set multiplayer_guest=false where id=%s', (guest,))


def test_wrong_owner_or_agent_is_rejected(world):
    other = make_user('mel0049_other', roles=('owner',))
    _, cid, guest = _setup(world)
    with tx() as conn:
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (other['id'],guest))
        with pytest.raises(AppError):
            multiplayer.validate_guest(conn, cid, guest)
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))


def test_owner_access_and_game_approval(world):
    from conftest import login, enrollment_payload, admin_api
    owner, cid, guest = _setup(world)
    api = login(owner)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    path = f'/owner/consoles/{cid}/multiplayer'
    payload = {'enabled': True, 'guest_psn_account_id': str(guest)}
    assert api.put(path, json=payload).status_code == 404
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)", (Jsonb([str(owner['id'])]),))
    response = api.put(path, json=payload)
    assert response.status_code == 200, response.text
    game = world['game']['id']
    response = api.put(f'/owner/consoles/{cid}/games/{game}/multiplayer')
    assert response.status_code == 200, response.text
    with tx() as conn:
        conn.execute("update consoles set owner_review_status='submitted' where id=%s", (cid,))
    admin, _ = admin_api('mel0049_admin')
    response = admin.post(f'/admin/owner-reviews/{cid}/approve', json={})
    assert response.status_code == 409 and response.json()['code'] == 'multiplayer_game_pending'
    response = admin.put(f'/admin/owner-reviews/{cid}/games/{game}/multiplayer', json={'approved':False,'notes':'Somente online'})
    assert response.status_code == 200, response.text
    with tx() as conn:
        row = conn.execute('select decision,decided_by from console_game_multiplayer where console_id=%s and game_id=%s', (cid,game)).fetchone()
        assert row['decision'] == 'rejected' and row['decided_by']


def test_settings_only_superadmin_and_at_most_two(world):
    from conftest import admin_api
    admin, _ = admin_api('mel0049_operator', role='admin')
    superadmin, _ = admin_api('mel0049_super')
    path = '/admin/settings/multiplayer_test_users'
    ids = ['00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000003']
    assert admin.put(path, json={'value':ids[:1], 'reason':'teste seguro'}).status_code == 403
    assert superadmin.put(path, json={'value':ids, 'reason':'teste seguro'}).status_code == 422
    assert superadmin.put(path, json={'value':ids[:2], 'reason':'teste seguro'}).status_code == 200


def test_guest_delete_is_local_and_turns_off_sale(world, monkeypatch):
    from app.routers.psn_accounts import remove_account_record
    owner, cid, guest = _setup(world)
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)", (Jsonb([str(owner['id'])]),))
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
    def unexpected(*args, **kwargs):
        pytest.fail('Conta B nunca deve contatar o agente')
    monkeypatch.setattr('app.routers.psn_accounts._agent_target', unexpected)
    assert remove_account_record(guest, 'Conta removida', owner_id=str(owner['id'])) == {'ok': True}
    with tx() as conn:
        row = conn.execute('select multiplayer_sale_enabled,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        assert not row['multiplayer_sale_enabled'] and row['guest_psn_account_id'] is None


def test_guest_app_and_agent_changes_are_guarded(world):
    from uuid import uuid4
    _, cid, guest = _setup(world)
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute("insert into psapp_links(psn_account_id,state,cleanup_pending,cleanup_vault_ref) values (%s,'incomplete',true,%s)", (guest,uuid4()))
    with tx() as conn:
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
        other = insert(conn, 'console_agents', {'name':'other-agent', 'host_name':'other', 'is_simulated':True, 'status':'online'})['id']
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute('update console_connection_configs set agent_id=%s where console_id=%s', (other,cid))
    with tx() as conn:
        conn.execute("update psn_accounts set status='expired' where id=%s", (guest,))
        row = conn.execute('select multiplayer_sale_enabled,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        assert not row['multiplayer_sale_enabled'] and row['guest_psn_account_id'] is None


def test_requires_known_primary_identity(world):
    _, cid, guest = _setup(world)
    with tx() as conn:
        conn.execute('update consoles set owner_requested_psn_account_id=null where id=%s', (cid,))
        with pytest.raises(AppError) as error:
            multiplayer.validate_guest(conn, cid, guest)
        assert error.value.code == 'multiplayer_primary_required'


def test_guest_removal_marks_future_reservation_for_staff(world):
    from datetime import timedelta
    from app.core import timeutil
    owner, cid, guest = _setup(world)
    player = make_user('mel0049_player')
    with tx() as conn:
        start = conn.execute('select now() as current').fetchone()['current'] + timedelta(days=1)
        end = start + timedelta(minutes=30)
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
        reservation = insert(conn, 'reservations', {'code':'MEL0049RES', 'user_id':player['id'], 'game_id':world['game']['id'],
            'console_id':cid, 'assignment_id':world['assignment']['id'], 'mode':'scheduled', 'minutes':30,
            'starts_at':start, 'ends_at':end, 'blocked_until':end, 'status':'confirmed', 'price_cents':100,
            'total_cents':100, 'player_count':2})
        conn.execute("update psn_accounts set status='disabled' where id=%s", (guest,))
        incident = conn.execute("select kind,description from service_incidents where reservation_id=%s and resolved_at is null", (reservation['id'],)).fetchone()
        assert incident and incident['kind'] == 'other' and 'resolução' in incident['description']
        assert conn.execute("select 1 from notifications where user_id=%s and event_code='multiplayer_account_changed'", (owner['id'],)).fetchone()


def test_proposed_primary_cannot_equal_guest(world):
    _, cid, guest = _setup(world)
    with tx() as conn:
        with pytest.raises(AppError) as error:
            multiplayer.validate_guest(conn, cid, guest, primary_id=guest)
        assert error.value.code == 'multiplayer_same_account'


def _future_two_player(world, *, status, deactivate=True):
    from datetime import timedelta
    owner, cid, guest = _setup(world)
    player = make_user('mel0049_payment_player')
    with tx() as conn:
        start = conn.execute('select now() as current').fetchone()['current'] + timedelta(days=1)
        end = start + timedelta(minutes=30)
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
        reservation = insert(conn, 'reservations', {'code':'MEL0049PAY', 'user_id':player['id'], 'game_id':world['game']['id'],
            'console_id':cid, 'assignment_id':world['assignment']['id'], 'mode':'scheduled', 'minutes':30,
            'starts_at':start, 'ends_at':end, 'blocked_until':end, 'status':status, 'price_cents':100,
            'total_cents':100, 'player_count':2, 'hold_expires_at':end})
        payment = insert(conn, 'payments', {'reservation_id':reservation['id'], 'user_id':player['id'],
            'provider':'simulated', 'method':'pix', 'status':'approved' if status=='confirmed' else 'pending',
            'amount_cents':100, 'idempotency_key':'mel0049-payment'})
        if status == 'pending_payment':
            insert(conn, 'reservation_holds', {'reservation_id':reservation['id'], 'expires_at':end})
        if deactivate:
            conn.execute("update psn_accounts set status='disabled' where id=%s", (guest,))
    return reservation['id'], payment['id'], player


def test_paid_future_requires_resolution_and_no_reschedule(world, monkeypatch):
    from types import SimpleNamespace
    from app.services import recovery, payments
    rid, pid, player = _future_two_player(world, status='confirmed')
    monkeypatch.setattr(payments, 'refund_after_commit', lambda conn, refund: refund)
    with tx() as conn:
        row = conn.execute('select * from reservations where id=%s', (rid,)).fetchone()
        assert row['status'] == 'needs_resolution' and row['multiplayer_resolution_required']
        assert recovery.eligibility(conn, row)['refund_cents'] == 100
        assert recovery.options(conn, row)['suggestions'] == []
        with pytest.raises(AppError) as error:
            recovery.reschedule(conn, SimpleNamespace(user_id=str(player['id'])), row)
        assert error.value.code == 'multiplayer_reschedule_unavailable'
        assert conn.execute('select count(*) n from refunds where payment_id=%s', (pid,)).fetchone()['n'] == 0
        with pytest.raises(AppError) as partial:
            payments.create_refund(conn, pid, 50, 'Solicitação do painel', str(player['id']))
        assert partial.value.code == 'multiplayer_full_refund_required'
        refund = recovery.refund(conn, SimpleNamespace(user_id=str(player['id'])), row)
        assert refund['amount_cents'] == 100


def test_pending_hold_late_approval_never_reconfirms_or_auto_refunds(world):
    from app.services import payments, scheduling, recovery
    rid, pid, _ = _future_two_player(world, status='pending_payment')
    with tx() as conn:
        row = conn.execute('select * from reservations where id=%s', (rid,)).fetchone()
        hold = conn.execute('select * from reservation_holds where reservation_id=%s', (rid,)).fetchone()
        assert row['status'] == 'expired' and row['multiplayer_resolution_required']
        assert hold['release_reason'] == 'expired' and hold['released_at']
        assert payments.apply_status(conn, pid, 'approved', 'webhook', amount_cents=100) == 'approved'
        row = conn.execute('select * from reservations where id=%s', (rid,)).fetchone()
        assert row['status'] == 'needs_resolution'
        assert scheduling.confirm_reservation(conn, rid, 'webhook') == 'needs_resolution'
        assert recovery.eligibility(conn, row)['refund_cents'] == 100
        assert conn.execute('select count(*) n from refunds where payment_id=%s', (pid,)).fetchone()['n'] == 0


def test_payment_approval_races_guest_loss_without_reconfirmation(world):
    from app.services import payments
    rid, pid, _ = _future_two_player(world, status='pending_payment', deactivate=False)
    with tx() as conn:
        guest = conn.execute('select guest_psn_account_id from consoles where id=%s', (world['console']['id'],)).fetchone()['guest_psn_account_id']
    barrier = Barrier(2)
    def change(kind):
        barrier.wait(timeout=10)
        for attempt in range(3):
            try:
                with tx() as conn:
                    if kind == 'loss':
                        conn.execute("update psn_accounts set status='disabled' where id=%s", (guest,))
                    else:
                        payments.apply_status(conn, pid, 'approved', 'webhook', amount_cents=100)
                return
            except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
                if attempt == 2:
                    raise
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(change, ('loss','payment')))
    with tx() as conn:
        row = conn.execute('select status,multiplayer_resolution_required from reservations where id=%s', (rid,)).fetchone()
        assert row['status'] == 'needs_resolution' and row['multiplayer_resolution_required']
        assert conn.execute('select count(*) n from refunds where payment_id=%s', (pid,)).fetchone()['n'] == 0


def test_resolution_helper_is_not_publicly_executable(world):
    with tx() as conn:
        row = conn.execute("""select exists (select 1 from pg_proc p, lateral aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
            where p.oid='public.mel0049_resolve_future_console(uuid)'::regprocedure and a.grantee=0 and a.privilege_type='EXECUTE') exposed""").fetchone()
        assert not row['exposed']


def test_expired_hold_before_guest_loss_cannot_reconfirm(world):
    from app.services import payments, scheduling
    rid, pid, _ = _future_two_player(world, status='pending_payment', deactivate=False)
    with tx() as conn:
        guest = conn.execute('select guest_psn_account_id from consoles where id=%s', (world['console']['id'],)).fetchone()['guest_psn_account_id']
        conn.execute("update reservations set status='expired' where id=%s", (rid,))
        conn.execute("update reservation_holds set release_reason='expired',released_at=now() where reservation_id=%s", (rid,))
        conn.execute("update psn_accounts set status='disabled' where id=%s", (guest,))
        row = conn.execute('select * from reservations where id=%s', (rid,)).fetchone()
        assert row['status'] == 'expired' and row['multiplayer_resolution_required']
        assert payments.apply_status(conn, pid, 'approved', 'webhook', amount_cents=100) == 'approved'
        assert scheduling.confirm_reservation(conn, rid, 'webhook') == 'needs_resolution'
        assert conn.execute('select status from reservations where id=%s', (rid,)).fetchone()['status'] == 'needs_resolution'


def test_primary_expiry_is_reversible_and_does_not_change_reservation(world):
    rid, _, _ = _future_two_player(world, status='confirmed', deactivate=False)
    cid = world['console']['id']
    with tx() as conn:
        before = conn.execute('select guest_psn_account_id,owner_requested_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s', (before['owner_requested_psn_account_id'],cid))
        conn.execute("update psn_accounts set status='expired' where id=%s", (before['owner_requested_psn_account_id'],))
        current = conn.execute('select multiplayer_sale_enabled,multiplayer_primary_suspended,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        assert not current['multiplayer_sale_enabled'] and current['multiplayer_primary_suspended']
        assert current['guest_psn_account_id'] == before['guest_psn_account_id']
        reservation = conn.execute('select status,multiplayer_resolution_required from reservations where id=%s', (rid,)).fetchone()
        assert reservation == {'status':'confirmed','multiplayer_resolution_required':False}
        conn.execute("update psn_accounts set status='linked' where id=%s", (before['owner_requested_psn_account_id'],))
        current = conn.execute('select multiplayer_sale_enabled,multiplayer_primary_suspended from consoles where id=%s', (cid,)).fetchone()
        assert current['multiplayer_sale_enabled'] and not current['multiplayer_primary_suspended']


def test_late_payment_email_never_promises_automatic_refund(world):
    from app.services import payments, notifications
    rid, pid, player = _future_two_player(world, status='pending_payment')
    with tx() as conn:
        payments.apply_status(conn, pid, 'approved', 'webhook', amount_cents=100)
        rows = conn.execute("select template_code,payload from notification_deliveries where user_id=%s and event_code='multiplayer_resolution'", (player['id'],)).fetchall()
        assert rows
        template = notifications._template(conn, 'multiplayer_resolution', 'email')
        message = notifications.render(template['body_text'], rows[-1]['payload'], False).lower()
        assert 'solicite' in message and 'integral' in message and 'automático' not in message and 'remarc' not in message
        assert not conn.execute('select 1 from refunds where payment_id=%s', (pid,)).fetchone()


def test_ex_test_owner_can_disable_delete_and_submit(world):
    from conftest import login, enrollment_payload
    owner, cid, guest = _setup(world)
    api = login(owner)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)", (Jsonb([str(owner['id'])]),))
    assert api.put(f'/owner/consoles/{cid}/multiplayer', json={'enabled':True,'guest_psn_account_id':str(guest)}).status_code == 200
    with tx() as conn:
        conn.execute("update global_settings set value='[]'::jsonb where key='multiplayer_test_users'")
    submitted = api.post(f'/owner/consoles/{cid}/submit')
    assert submitted.status_code != 404
    disabled = api.put(f'/owner/consoles/{cid}/multiplayer', json={'enabled':False})
    assert disabled.status_code == 200, disabled.text
    deleted = api.delete(f'/owner/psn-accounts/{guest}', json={'reason':'Conta removida pelo proprietário'})
    assert deleted.status_code == 200, deleted.text


def test_ex_test_owner_admin_can_disable(world):
    from conftest import admin_api
    owner, cid, guest = _setup(world)
    with tx() as conn:
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
    admin, _ = admin_api('mel0049_admin_disable')
    response = admin.put(f'/admin/consoles/{cid}/multiplayer', json={'enabled':False,'reason':'Solicitação do proprietário'})
    assert response.status_code == 200, response.text


def test_needs_resolution_is_marked_when_guest_lost(world):
    rid, pid, _ = _future_two_player(world, status='confirmed', deactivate=False)
    with tx() as conn:
        guest = conn.execute('select guest_psn_account_id from consoles where id=%s', (world['console']['id'],)).fetchone()['guest_psn_account_id']
        conn.execute("update reservations set status='needs_resolution',resolution_notes='Problema anterior' where id=%s", (rid,))
        conn.execute("update psn_accounts set status='disabled' where id=%s", (guest,))
        row = conn.execute('select status,multiplayer_resolution_required from reservations where id=%s', (rid,)).fetchone()
        assert row == {'status':'needs_resolution','multiplayer_resolution_required':True}
        from app.services import payments
        with pytest.raises(AppError) as error:
            payments.create_refund(conn, pid, 50, 'Pedido parcial', None)
        assert error.value.code == 'multiplayer_full_refund_required'


def test_admin_cannot_reschedule_two_players(world):
    from conftest import admin_api, at
    rid, _, _ = _future_two_player(world, status='confirmed')
    api, _ = admin_api('mel0049_reschedule_admin')
    response = api.post(f'/admin/reservations/{rid}/reschedule', json={'start_at':at(3,8).isoformat(),'reason':'Remarcação solicitada'})
    assert response.status_code == 409 and response.json()['code'] == 'multiplayer_reschedule_unavailable'


def test_marked_reservation_never_confirms_even_if_slot_free(world, monkeypatch):
    from datetime import timedelta
    from app.core import timeutil
    from app.services import scheduling
    from conftest import at
    player = make_user('mel0049_guard_player')
    with tx() as conn:
        start = at(2, 8)
        end = start + timedelta(minutes=10)
        row = insert(conn, 'reservations', {'code':'MEL0049GUARD', 'user_id':player['id'], 'game_id':world['game']['id'],
            'console_id':world['console']['id'], 'assignment_id':world['assignment']['id'], 'mode':'scheduled', 'minutes':10,
            'starts_at':start, 'ends_at':end, 'blocked_until':end, 'status':'expired', 'price_cents':100,
            'total_cents':100, 'player_count':2, 'multiplayer_resolution_required':True})
        monkeypatch.setattr(scheduling, 'physical_slot_available', lambda *_: True)
        monkeypatch.setattr(scheduling, 'runtime_slot_available', lambda *a,**kw: True)
        monkeypatch.setattr(scheduling.maintenance, 'intersects', lambda *a,**kw: False)
        assert scheduling.confirm_reservation(conn, row['id'], 'webhook') == 'needs_resolution'
        assert conn.execute('select status from reservations where id=%s', (row['id'],)).fetchone()['status'] == 'needs_resolution'


def test_unrelated_check_violation_is_not_masked():
    @multiplayer.translate_conflicts
    def fail():
        raise psycopg.errors.CheckViolation('profile_not_enabled')
    with pytest.raises(psycopg.errors.CheckViolation):
        fail()


def test_payment_contention_retry_is_bounded(monkeypatch):
    from app.services import payments
    calls = []
    monkeypatch.setattr(payments.time, 'sleep', lambda _: None)
    @payments._retry_schedule_contention
    def work():
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.errors.DeadlockDetected('test')
        return 'ok'
    assert work() == 'ok' and len(calls) == 2


def test_guest_change_retries_only_database_transaction(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from app.routers import psn_accounts
    calls = []
    monkeypatch.setattr(psn_accounts, 'tx', lambda *a, **kw: nullcontext(object()))
    monkeypatch.setattr(psn_accounts, '_account', lambda *a, **kw: {'label':'guest','agent_id':None,'owner_user_id':None,'multiplayer_guest':True})
    monkeypatch.setattr(psn_accounts, '_moderate_owner_account', lambda *a, **kw: None)
    monkeypatch.setattr(psn_accounts.time, 'sleep', lambda _: None)
    def save(*args):
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.errors.DeadlockDetected('test')
        return {'status':'disabled'}
    monkeypatch.setattr(psn_accounts, '_save_account_change', save)
    result = psn_accounts.change_account('id', psn_accounts.ChangeAccount(status='disabled'), SimpleNamespace(user_id='actor'))
    assert result == {'status':'disabled'} and len(calls) == 2


def test_primary_expiry_during_other_review_restores_same_account(world):
    rid, _, _ = _future_two_player(world, status='confirmed', deactivate=False)
    cid = world['console']['id']
    with tx() as conn:
        primary = conn.execute('select owner_requested_psn_account_id from consoles where id=%s', (cid,)).fetchone()['owner_requested_psn_account_id']
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s', (primary,cid))
        conn.execute("update consoles set owner_review_status='changes_pending' where id=%s", (cid,))
        conn.execute("update psn_accounts set status='expired' where id=%s", (primary,))
        conn.execute("update psn_accounts set status='linked' where id=%s", (primary,))
        c = conn.execute('select multiplayer_sale_enabled,multiplayer_primary_suspended from consoles where id=%s', (cid,)).fetchone()
        assert c['multiplayer_sale_enabled'] and not c['multiplayer_primary_suspended']
        assert conn.execute('select status from reservations where id=%s', (rid,)).fetchone()['status'] == 'confirmed'


def test_primary_changed_to_distinct_identity_preserves_reservation(world):
    rid, _, _ = _future_two_player(world, status='confirmed', deactivate=False)
    cid = world['console']['id']
    with tx() as conn:
        c = conn.execute('select guest_psn_account_id,owner_requested_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        conn.execute("update psn_accounts set account_id='104' where id=%s", (c['owner_requested_psn_account_id'],))
        after = conn.execute('select multiplayer_sale_enabled,guest_psn_account_id,multiplayer_primary_needs_review from consoles where id=%s', (cid,)).fetchone()
        assert not after['multiplayer_sale_enabled'] and after['guest_psn_account_id'] == c['guest_psn_account_id'] and after['multiplayer_primary_needs_review']
        r = conn.execute('select status,multiplayer_resolution_required from reservations where id=%s', (rid,)).fetchone()
        assert r == {'status':'confirmed','multiplayer_resolution_required':False}


def test_primary_identity_matching_guest_requires_resolution(world):
    rid, _, _ = _future_two_player(world, status='confirmed', deactivate=False)
    cid = world['console']['id']
    with tx() as conn:
        primary = conn.execute('select owner_requested_psn_account_id from consoles where id=%s', (cid,)).fetchone()['owner_requested_psn_account_id']
        conn.execute("update psn_accounts set account_id='102' where id=%s", (primary,))
        row = conn.execute('select status,multiplayer_resolution_required from reservations where id=%s', (rid,)).fetchone()
        assert row == {'status':'needs_resolution','multiplayer_resolution_required':True}
        assert conn.execute("select 1 from notifications where event_code='multiplayer_account_changed' and user_id=(select owner_user_id from consoles where id=%s)", (cid,)).fetchone()


def test_single_player_account_update_does_not_wait_for_multiplayer_lock(world):
    account_id = None
    with tx() as conn:
        account_id = insert(conn, 'psn_accounts', {'label':'unrelated', 'agent_id':world['agent']['id'], 'status':'linked', 'account_id':'77'})['id']
    def update_unrelated():
        with tx() as c:
            c.execute("set local lock_timeout='500ms'")
            c.execute("update psn_accounts set status='expired' where id=%s", (account_id,))
    with tx() as conn:
        conn.execute("select pg_advisory_xact_lock(hashtext('mel0049-multiplayer'))")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(update_unrelated).result(timeout=5)


def test_platform_admin_configures_console_and_decides_game(world):
    from conftest import admin_api
    owner, cid, guest = _setup(world)
    admin, staff = admin_api('mel0049_platform_admin')
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=null where id=%s', (cid,))
        conn.execute('update psn_accounts set owner_user_id=null where id=%s', (guest,))
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)", (Jsonb([str(staff['id'])]),))
    response = admin.put(f'/admin/consoles/{cid}/multiplayer', json={'enabled':True,'guest_psn_account_id':str(guest),'reason':'Teste do console'})
    assert response.status_code == 200, response.text
    game = world['game']['id']
    response = admin.put(f'/admin/consoles/{cid}/games/{game}/multiplayer', json={'approved':True,'notes':'Jogo validado'})
    assert response.status_code == 200, response.text
    with tx() as conn:
        row = conn.execute('select decision,decided_by from console_game_multiplayer where console_id=%s and game_id=%s', (cid,game)).fetchone()
        assert row['decision'] == 'approved' and str(row['decided_by']) == str(staff['id'])


def test_approved_game_allows_console_approval(world, monkeypatch):
    from conftest import admin_api
    from app.routers import owner, admin, psn_accounts
    from app.services import agent_capacity, ps5_cloud
    _, cid, guest = _setup(world)
    api, staff = admin_api('mel0049_approve_admin')
    with tx() as conn:
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true,owner_review_status=%s where id=%s', (guest,'submitted',cid))
        conn.execute("insert into console_game_multiplayer(console_id,game_id,requested_by,decision,decided_by,decided_at) values (%s,%s,%s,'approved',%s,now())", (cid,world['game']['id'],staff['id'],staff['id']))
    monkeypatch.setattr(owner, '_checklist', lambda *a,**kw: [])
    monkeypatch.setattr(psn_accounts, '_agent', lambda *a,**kw: None)
    monkeypatch.setattr(agent_capacity, 'validate', lambda *a,**kw: None)
    monkeypatch.setattr(ps5_cloud, 'approve_owner_cloud_binding', lambda *a,**kw: None)
    monkeypatch.setattr(admin, '_notify_owner_review', lambda *a,**kw: None)
    result = api.post(f'/admin/owner-reviews/{cid}/approve', json={})
    assert result.status_code == 200, result.text
    with tx() as conn:
        assert conn.execute('select owner_review_status from consoles where id=%s', (cid,)).fetchone()['owner_review_status'] == 'approved'


def test_configure_and_guest_update_finish_without_deadlock(world):
    from threading import Event
    from types import SimpleNamespace
    from app.routers.owner import configure_multiplayer, MultiplayerConsoleIn
    owner, cid, guest = _setup(world)
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('multiplayer_test_users',%s)", (Jsonb([str(owner['id'])]),))
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
    entered = Event()
    def configure():
        entered.set()
        try:
            return configure_multiplayer(cid, MultiplayerConsoleIn(enabled=True,guest_psn_account_id=guest), SimpleNamespace(user_id=str(owner['id'])))
        except AppError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=1) as pool:
        with tx() as conn:
            conn.execute('select id from psn_accounts where id=%s for update', (guest,))
            future = pool.submit(configure)
            assert entered.wait(2)
            conn.execute("update psn_accounts set status='disabled' where id=%s", (guest,))
        result = future.result(timeout=10)
    assert result in ('multiplayer_guest_login', 'multiplayer_invalid_guest')


def test_logical_rollback_clears_flags_without_erasing_data(world):
    from pathlib import Path
    from conftest import TEST_DB
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('multiplayer_enabled','true'::jsonb),('multiplayer_test_users','[\"00000000-0000-0000-0000-000000000001\"]'::jsonb)")
    script = (Path(__file__).resolve().parents[2] / 'scripts/rollback-mel0049-p3.sql').read_text(encoding='utf-8-sig')
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(script)
    with tx() as conn:
        values = {row['key']:row['value'] for row in conn.execute("select key,value from global_settings where key like 'multiplayer_%'").fetchall()}
        assert values['multiplayer_enabled'] is False and values['multiplayer_test_users'] == []
        assert conn.execute('select 1 from consoles where id=%s', (world['console']['id'],)).fetchone()


def test_primary_identity_change_racing_first_guest_binding_is_rechecked(world):
    from concurrent.futures import TimeoutError
    from threading import Event
    _, cid, guest = _setup(world)
    with tx() as conn:
        primary = conn.execute('select owner_requested_psn_account_id from consoles where id=%s', (cid,)).fetchone()['owner_requested_psn_account_id']
    entered = Event()
    def bind():
        entered.set()
        try:
            with tx() as conn:
                conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
            return 'bound'
        except (psycopg.errors.CheckViolation, psycopg.errors.DeadlockDetected):
            return 'rejected'
    with ThreadPoolExecutor(max_workers=1) as pool:
        with tx() as conn:
            conn.execute("update psn_accounts set account_id='102' where id=%s", (primary,))
            future = pool.submit(bind)
            assert entered.wait(2)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.5)
        assert future.result(timeout=10) == 'rejected'
    with tx() as conn:
        row = conn.execute('select multiplayer_sale_enabled,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        assert not row['multiplayer_sale_enabled'] and row['guest_psn_account_id'] is None


def test_migration_134_preserves_existing_133_console(monkeypatch):
    from uuid import uuid4
    from psycopg import sql
    from app import migrate
    from conftest import TEST_DB, assert_safe_test_database
    assert_safe_test_database(TEST_DB)
    dbname = 'mel0049_upgrade_test_' + uuid4().hex[:10]
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('create database {}').format(sql.Identifier(dbname)))
    dsn = psycopg.conninfo.make_conninfo(TEST_DB, dbname=dbname)
    migration = '134_multiplayer.sql'
    files = migrate._files()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(migrate, '_files', lambda: [p for p in files if p.name < migration])
            migrate.migrate(dsn, verbose=False)
        with psycopg.connect(dsn) as conn:
            platform = conn.execute("insert into platforms(code,name,manufacturer,family) values ('PS5','PS5','Sony','playstation') returning id").fetchone()[0]
            cid = conn.execute("insert into consoles(code,name,platform_id) values ('UPGRADE-PS5','Console existente',%s) returning id", (platform,)).fetchone()[0]
            conn.commit()
        with monkeypatch.context() as patch:
            patch.setattr(migrate, '_files', lambda: [p for p in files if p.name <= migration])
            assert migration in migrate.migrate(dsn, verbose=False)
            assert migrate.migrate(dsn, verbose=False) == []
        with psycopg.connect(dsn) as conn:
            assert conn.execute('select name,multiplayer_sale_enabled,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone() == ('Console existente',False,None)
    finally:
        with psycopg.connect(TEST_DB, autocommit=True) as admin:
            admin.execute(sql.SQL('drop database {} with (force)').format(sql.Identifier(dbname)))


def test_guest_login_retries_database_without_repeating_oauth(monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime, timezone
    from uuid import uuid4
    from app.routers import psn_accounts
    started = datetime.now(timezone.utc)
    oauth_calls, transaction_calls = [], []
    monkeypatch.setattr(psn_accounts, '_server_login_account', lambda *a,**kw: {'login_started_at':started})
    monkeypatch.setattr(psn_accounts, 'tx', lambda *a,**kw: nullcontext(object()))
    monkeypatch.setattr(psn_accounts.time, 'sleep', lambda _: None)
    monkeypatch.setattr(psn_accounts.multiplayer, 'require_access', lambda *a: None)
    monkeypatch.setattr(psn_accounts, 'audit_event', lambda *a,**kw: None)
    def login(_):
        oauth_calls.append(1)
        return {'access_token':'test-access','refresh_token':'test-refresh'}, {'account_id':'102'}
    def locked(*_):
        transaction_calls.append(1)
        if len(transaction_calls) == 1:
            raise psycopg.errors.DeadlockDetected('test')
        return {'multiplayer_guest':True,'login_started_at':started}
    monkeypatch.setattr(psn_accounts.psn_oauth, 'login', login)
    monkeypatch.setattr(psn_accounts, '_locked_account', locked)
    monkeypatch.setattr(psn_accounts, 'update', lambda conn, table, account, data: {'id':str(account),'status':data['status'],'multiplayer_guest':True})
    result = psn_accounts.finish_account_login(uuid4(), psn_accounts.FinishLogin(redirect_url='https://example.invalid/callback'), 'owner')
    assert result['status'] == 'linked' and len(oauth_calls) == 1 and len(transaction_calls) == 2


def test_late_payment_after_sale_disabled_requires_resolution(world):
    from app.services import payments
    from conftest import admin_api
    rid, pid, _ = _future_two_player(world, status='pending_payment', deactivate=False)
    cid = world['console']['id']
    with tx() as conn:
        conn.execute("update reservations set status='expired' where id=%s", (rid,))
        conn.execute("update reservation_holds set released_at=now(),release_reason='expired' where reservation_id=%s", (rid,))
    admin, _ = admin_api('mel0049_disable_payment')
    response = admin.put(f'/admin/consoles/{cid}/multiplayer', json={'enabled':False,'reason':'Desativação solicitada'})
    assert response.status_code == 200, response.text
    with tx() as conn:
        payments.apply_status(conn, pid, 'approved', 'webhook', amount_cents=100)
        row = conn.execute('select status,multiplayer_resolution_required from reservations where id=%s', (rid,)).fetchone()
        assert row == {'status':'needs_resolution','multiplayer_resolution_required':True}
        assert not conn.execute('select 1 from refunds where payment_id=%s', (pid,)).fetchone()


def test_non_test_owner_cannot_mutate_never_enabled_console(world):
    from conftest import login, enrollment_payload
    owner, cid, _ = _setup(world)
    api = login(owner)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    with tx() as conn:
        conn.execute("update consoles set owner_review_status='approved',owner_approved_at=now() where id=%s", (cid,))
    response = api.put(f'/owner/consoles/{cid}/multiplayer', json={'enabled':False})
    assert response.status_code == 404
    with tx() as conn:
        assert conn.execute('select owner_review_status from consoles where id=%s', (cid,)).fetchone()['owner_review_status'] == 'approved'
        assert not conn.execute("select 1 from audit_logs where action='owner.multiplayer_changed' and record_id=%s", (str(cid),)).fetchone()


def test_primary_relogin_after_connection_removed_stays_suspended(world):
    _, cid, guest = _setup(world)
    with tx() as conn:
        primary = conn.execute('select owner_requested_psn_account_id from consoles where id=%s', (cid,)).fetchone()['owner_requested_psn_account_id']
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s', (primary,cid))
        conn.execute('update consoles set guest_psn_account_id=%s,multiplayer_sale_enabled=true where id=%s', (guest,cid))
        conn.execute("update psn_accounts set status='expired' where id=%s", (primary,))
        conn.execute('update console_connection_configs set psn_account_id=null,agent_id=null where console_id=%s', (cid,))
        conn.execute("update psn_accounts set status='linked' where id=%s", (primary,))
        c = conn.execute('select multiplayer_sale_enabled,multiplayer_primary_suspended,guest_psn_account_id from consoles where id=%s', (cid,)).fetchone()
        assert not c['multiplayer_sale_enabled'] and c['multiplayer_primary_suspended'] and c['guest_psn_account_id'] == guest


def test_expired_unpaid_notification_does_not_claim_payment(world):
    from app.services import notifications
    rid, _, player = _future_two_player(world, status='pending_payment', deactivate=False)
    with tx() as conn:
        guest = conn.execute('select guest_psn_account_id from consoles where id=%s', (world['console']['id'],)).fetchone()['guest_psn_account_id']
        conn.execute("update reservations set status='expired' where id=%s", (rid,))
        conn.execute("update psn_accounts set status='disabled' where id=%s", (guest,))
        template = notifications._template(conn, 'multiplayer_resolution', 'email')
        row = conn.execute("select payload from notification_deliveries where user_id=%s and event_code='multiplayer_resolution'", (player['id'],)).fetchone()
        body = notifications.render(template['body_text'], row['payload'], False).lower()
        assert 'se houver pagamento' in body and 'automático' not in body
