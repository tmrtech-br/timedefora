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
