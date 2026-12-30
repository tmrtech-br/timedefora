"""MEL-0105: política real em PostgreSQL descartável; sem agente/provedor físico."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from uuid import uuid4

import psycopg
import pyotp
import pytest

from app.config import settings
from app.core import security, timeutil
from app.core.db import all_, insert, one, tx
from app.core.errors import AppError
from app.services import account_deletion as deletion, auth, deletion_email, google_oauth, recovery
from conftest import Api, at, login, make_user


def payload(user, **extra):
    return {'current_password': user['password'], 'confirmed': True, 'idempotency_key': str(uuid4()), **extra}


def request(user, **extra):
    p = payload(user, **extra)
    return deletion.request_deletion(str(user['id']), p['current_password'], p.get('mfa_code', ''),
                                     p['confirmed'], p['idempotency_key'])


def reservation(conn, world, user, status='completed', owner=None):
    return insert(conn, 'reservations', {'code': uuid4().hex[:10], 'user_id': user['id'],
        'game_id': world['game']['id'], 'console_id': world['console']['id'], 'assignment_id': world['assignment']['id'],
        'mode': 'scheduled', 'minutes': 10, 'starts_at': at(2, 8), 'ends_at': at(2, 8, 10),
        'blocked_until': at(2, 8, 10), 'status': status, 'price_cents': 100, 'total_cents': 100,
        'owner_user_id': owner, 'owner_share_bps': 5000 if owner else None})


def session(conn, r, status='ended', **extra):
    return insert(conn, 'game_sessions', {'reservation_id': r['id'], 'user_id': r['user_id'],
        'console_id': r['console_id'], 'status': status, 'adapter_method': 'simulated',
        'contract_starts_at': r['starts_at'], 'contract_ends_at': r['ends_at'], **extra})


def payment(conn, r, status='approved'):
    return insert(conn, 'payments', {'reservation_id': r['id'], 'user_id': r['user_id'],
        'provider': 'simulated', 'status': status, 'amount_cents': 100, 'idempotency_key': str(uuid4())})


@pytest.mark.parametrize('password', ['', 'wrong-password'])
def test_http_missing_wrong_password_has_no_side_effect(password):
    user = make_user('password_test')
    api = login(user)
    response = api.post('/me/deletion', json=payload(user, current_password=password))
    assert response.status_code == 401, response.text
    with tx() as conn:
        assert one(conn, 'select email from users where id=%s', (user['id'],))['email'] == user['email']
        assert not one(conn, 'select 1 from data_subject_requests')


def test_google_without_password_must_define_one():
    user = make_user('google_only')
    api = login(user)
    with tx() as conn:
        conn.execute('update users set password_hash=null where id=%s', (user['id'],))
    assert api.get('/me/deletion-eligibility').json()['has_password'] is False
    assert api.post('/me/deletion', json=payload(user)).status_code == 401


def test_anonymous_csrf_confirmation_and_other_subject():
    user = make_user('subject_one')
    other = make_user('subject_two')
    assert Api().get('/me/deletion-eligibility').status_code == 401
    assert Api().post('/me/deletion', json=payload(user)).status_code in (401, 403)
    api = login(user)
    assert api.c.post('/me/deletion', json=payload(user)).status_code == 403
    assert api.post('/me/deletion', json=payload(user, confirmed=False)).status_code == 400
    assert api.post('/me/deletion', json=payload(user, user_id=str(other['id']))).status_code == 422
    assert api.post('/me/deletion', json=payload(user)).status_code == 202
    with tx() as conn:
        assert one(conn, 'select status from users where id=%s', (other['id'],))['status'] == 'active'


def mfa(api):
    secret = api.post('/me/mfa/setup').json()['secret']
    code = pyotp.TOTP(secret).at(timeutil.now())
    response = api.post('/me/mfa/confirm', json={'code': code})
    assert response.status_code == 200, response.text
    return secret, code, response.json()['recovery_codes']


def test_mfa_absent_replay_and_fresh(freeze):
    make_user('mfa_successor', roles=('superadmin',))
    user = make_user('mfa_fresh', roles=('operator',))
    api = login(user)
    secret, previous, _ = mfa(api)
    for code in ('', previous):
        response = api.post('/me/deletion', json=payload(user, mfa_code=code))
        assert response.status_code == 401 and response.json()['code'] == 'invalid_code', response.text
    freeze(timeutil.now() + timedelta(seconds=60))
    response = api.post('/me/deletion', json=payload(user, mfa_code=pyotp.TOTP(secret).at(timeutil.now())))
    assert response.status_code == 202, response.text


def test_recovery_consumed_even_if_deletion_rolls_back(monkeypatch):
    make_user('mfa_successor', roles=('superadmin',))
    user = make_user('recovery_test', roles=('operator',))
    api = login(user)
    _, _, codes = mfa(api)
    original = deletion._minimize
    monkeypatch.setattr(deletion, '_minimize', lambda *a: (_ for _ in ()).throw(RuntimeError('rollback')))
    with pytest.raises(RuntimeError):
        request(user, mfa_code=codes[0])
    monkeypatch.setattr(deletion, '_minimize', original)
    response = api.post('/me/deletion', json=payload(user, mfa_code=codes[0]))
    assert response.status_code == 401
    assert api.post('/me/deletion', json=payload(user, mfa_code=codes[1])).status_code == 202


def test_mfa_limit_survives_rollback():
    user = make_user('mfa_limit', roles=('operator',))
    api = login(user)
    mfa(api)
    for i in range(5):
        response = api.post('/me/deletion', json=payload(user, mfa_code='bad'))
        assert response.status_code == (401 if i < 4 else 429)
    with tx() as conn:
        assert one(conn, "select hits from rate_limit_buckets where bucket_key=%s", (f"mfa-fail:user:{user['id']}",))['hits'] == 5
        assert not one(conn, 'select 1 from data_subject_requests')


CASES = ([('reservations', s) for s in ('pending_payment','confirmed','active','needs_resolution')]
    + [('sessions', s) for s in ('ready','active','cleanup','connection')]
    + [('preparations', s) for s in ('pending','attempt')]
    + [('payments', s) for s in ('created','pending','charged_back')]
    + [('refunds', s) for s in ('requested','processing','failed')]
    + [('settlements', s) for s in ('held','eligible')]
    + [('payouts', s) for s in ('scheduled','waiting_destination','awaiting_manual','processing','failed')]
    + [(k, '') for k in ('holds','leases','psn','pairings','console_integrations','shared_psn','email_sending')])


def test_each_obligation_blocks_without_partial_deletion(world):
    # Reutiliza o schema descartável; cada cenário tem titular e hardware próprios.
    # Todas as combinações são verificadas, com o cenário incluído na asserção.
    for kind, state in CASES:
        _assert_obligation(world, kind, state)


def _assert_obligation(world, kind, state):
    user = make_user('o_' + kind[:8] + '_' + state[:8])
    with tx() as conn:
        c = insert(conn, 'consoles', {'code': 'TEST-' + uuid4().hex[:10].upper(), 'name': 'Teste',
            'platform_id': world['platform']['id'], 'agent_id': world['agent']['id'], 'status': 'online'})
        n = timeutil.now()
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'agent_id': world['agent']['id'],
            'method': 'simulated', 'connection_status': 'online', 'validated_at': n,
            'video_validated_at': n, 'audio_validated_at': n, 'control_validated_at': n, 'heartbeat_validated_at': n})
        conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
        a = insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': world['game']['id'],
            'starts_at': at(2, 8), 'ends_at': at(2, 10)})
        world = {**world, 'console': c, 'assignment': a}
    with tx() as conn:
        r = reservation(conn, world, user, state if kind == 'reservations' else 'completed')
        if kind == 'sessions':
            s = session(conn, r, state if state in ('ready','active') else 'ended', agent_cleanup_pending=state == 'cleanup')
            if state == 'connection': insert(conn, 'session_connections', {'session_id': s['id']})
        elif kind == 'preparations':
            insert(conn, 'console_preparations', {'reservation_id': r['id'], 'console_id': r['console_id'],
                'status': 'pending' if state == 'pending' else 'failed',
                'attempt_until': timeutil.now() + timedelta(minutes=1) if state == 'attempt' else None})
        elif kind in ('payments','refunds'):
            p = payment(conn, r, state if kind == 'payments' else 'approved')
            # Origem desconhecida é conservadoramente tratada como obrigação real.
            conn.execute("update payments set provider='mercadopago',provider_environment=null where id=%s", (p['id'],))
            if kind == 'refunds': insert(conn, 'refunds', {'payment_id': p['id'], 'reservation_id': r['id'],
                'status': state, 'amount_cents': 100, 'reason': 'Teste'})
        elif kind in ('settlements','payouts'):
            s = session(conn, r)
            settlement = insert(conn, 'owner_settlements', {'session_id': s['id'], 'reservation_id': r['id'],
                'owner_user_id': user['id'], 'base_cents': 100, 'owner_share_bps': 5000, 'owner_cents': 50,
                'status': state if kind == 'settlements' else 'paid'})
            if kind == 'payouts': insert(conn, 'owner_payouts', {'settlement_id': settlement['id'],
                'owner_user_id': user['id'], 'amount_cents': 50, 'status': state, 'scheduled_for': timeutil.now()})
        elif kind == 'holds':
            insert(conn, 'reservation_holds', {'reservation_id': r['id'], 'expires_at': timeutil.now() + timedelta(minutes=1)})
        elif kind == 'leases':
            insert(conn, 'operational_leases', {'console_id': r['console_id'], 'agent_id': world['agent']['id'],
                'owner_user_id': user['id'], 'binding': 'a' * 64, 'resources': ['test'], 'expires_at': timeutil.now()})
        elif kind == 'pairings':
            conn.execute('update consoles set owner_user_id=%s,is_published=%s where id=%s',
                         (user['id'], False, r['console_id']))
            insert(conn, 'remote_play_pairings', {'console_id': r['console_id']})
        elif kind == 'psn':
            insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'owner_user_id': user['id'], 'label': 'Teste'})
        elif kind == 'console_integrations':
            conn.execute('update consoles set owner_user_id=%s,is_published=false where id=%s', (user['id'], r['console_id']))
            conn.execute("update console_connection_configs set method='remote_play_direct' where console_id=%s", (r['console_id'],))
        elif kind == 'shared_psn':
            a = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'owner_user_id': user['id'],
                'label': 'Shared account', 'status': 'disabled'})
            conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s', (a['id'], r['console_id']))
        elif kind == 'email_sending':
            insert(conn, 'notification_deliveries', {'user_id': user['id'], 'channel': 'email', 'event_code': 'test',
                'template_code': 'test', 'dedupe_key': 'test', 'status': 'sending'})
    with pytest.raises(AppError) as exc:
        request(user)
    assert exc.value.status == 409 and kind in [b['code'] for b in exc.value.extra['impediments']], (kind, state, exc.value.code)
    assert exc.value.extra['protocol']
    with tx() as conn:
        u = one(conn, 'select * from users where id=%s', (user['id'],))
        assert u['email'] == user['email'] and u['password_hash'] and u['deleted_at'] is None
        assert not one(conn, 'select 1 from deleted_email_blocks')


@pytest.mark.parametrize('role', ['client','owner','operator','admin','superadmin'])
def test_role_matrix_with_successor(role):
    make_user('successor', roles=('superadmin',))
    user = make_user('leaving', roles=(role,))
    assert request(user)['execution_state'] == 'cleanup_pending'


@pytest.mark.parametrize('role', ['operator','admin','superadmin'])
def test_staff_needs_other_active_administrator(role):
    user = make_user('last_staff', roles=(role,))
    with pytest.raises(AppError) as exc:
        request(user)
    assert 'last_admin' in [b['code'] for b in exc.value.extra['impediments']]


def test_last_admin_concurrent_deletions():
    users = [make_user(f'admin_{n}', roles=('superadmin',)) for n in range(2)]
    barrier = Barrier(2)
    def leave(user):
        barrier.wait(timeout=10)
        try: return request(user)['execution_state']
        except AppError as e: return e.code
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(leave, users))
    assert sorted(results) == ['cleanup_pending', 'deletion_blocked']
    with tx() as conn:
        assert one(conn, "select count(*) n from users where status='active'")['n'] == 1


def test_same_key_concurrent_is_single_protocol():
    user = make_user('same_key_race')
    key = str(uuid4())
    barrier = Barrier(2)
    def leave():
        barrier.wait(timeout=10)
        try: return request(user, idempotency_key=key)
        except AppError as error:
            # Se a segunda prova começou após a revogação, a conta já não pode autenticar.
            assert error.status == 401
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: leave(), range(2)))
    accepted = [r for r in results if r]
    assert accepted and len({r['protocol'] for r in accepted}) == 1
    with tx() as conn:
        assert one(conn, 'select count(*) n from data_subject_requests')['n'] == 1
        assert one(conn, 'select count(*) n from deletion_idempotency')['n'] == 1


def test_idempotency_and_duplicate_blocked_requests(world):
    user = make_user('duplicate')
    with tx() as conn: r = reservation(conn, world, user, 'confirmed')
    key = str(uuid4())
    protocols = []
    for k in (key, key, str(uuid4())):
        with pytest.raises(AppError) as exc: request(user, idempotency_key=k)
        protocols.append(exc.value.extra['protocol'])
    assert len(set(protocols)) == 1
    with tx() as conn: conn.execute("update reservations set status='completed' where id=%s", (r['id'],))
    accepted = request(user, idempotency_key=key)
    assert request(user, idempotency_key=key) == accepted
    with tx() as conn: assert one(conn, 'select count(*) n from data_subject_requests')['n'] == 1


def test_failure_rolls_back_email_block_and_all_pii(monkeypatch):
    user = make_user('rollback_user')
    original = deletion._minimize
    def fail(conn, u, did):
        original(conn, u, did)
        raise RuntimeError('forced after minimizing')
    monkeypatch.setattr(deletion, '_minimize', fail)
    with pytest.raises(RuntimeError): request(user)
    with tx() as conn:
        u = one(conn, 'select * from users where id=%s', (user['id'],))
        assert u['email'] == user['email'] and u['password_hash'] and u['deleted_at'] is None
        for t in ('deleted_email_blocks','account_deletion_outbox','data_subject_requests'):
            assert not one(conn, f'select 1 from {t}')


def test_missing_hmac_key_rolls_back(monkeypatch):
    user = make_user('missing_key')
    monkeypatch.setattr(settings, 'deletion_email_hmac_keys', '')
    with pytest.raises(AppError) as exc: request(user)
    assert exc.value.status == 503
    with tx() as conn:
        assert one(conn, 'select email from users where id=%s', (user['id'],))['email'] == user['email']
        assert not one(conn, 'select 1 from data_subject_requests')


def test_email_blocked_case_spaces_rotation_login_reset_callback(monkeypatch):
    user = make_user('email_blocked')
    api = login(user)
    with tx() as conn:
        token = 'reset-token'
        insert(conn, 'password_reset_tokens', {'user_id': user['id'], 'token_hash': security.sha256(token),
            'expires_at': timeutil.now() + timedelta(minutes=20)})
    assert api.post('/me/deletion', json=payload(user)).status_code == 202
    assert api.get('/me').status_code == 401
    assert api.post('/auth/login', json={'email': user['email'], 'password': user['password']}).status_code in (401,403)
    with pytest.raises(AppError): auth.reset_password(token, 'NewStrongPassword123', 'NewStrongPassword123')
    with tx() as conn:
        for value in (user['email'], '  ' + user['email'].upper() + ' '):
            with pytest.raises(AppError) as exc: deletion_email.assert_available(conn, value)
            assert exc.value.code == 'email_unavailable'
    old_keys = settings.deletion_email_hmac_keys
    monkeypatch.setattr(settings, 'deletion_email_hmac_keys', '{"v2":"new-dedicated-email-key-for-tests-0105"}')
    monkeypatch.setattr(settings, 'deletion_email_hmac_version', 'v2')
    with tx() as conn:
        with pytest.raises(AppError) as exc: deletion_email.assert_available(conn, user['email'])
        assert exc.value.status == 503  # Não esquecer uma versão antiga durante rotação.
    monkeypatch.setattr(settings, 'deletion_email_hmac_keys', old_keys)
    monkeypatch.setattr(settings, 'deletion_email_hmac_version', 'v1')
    monkeypatch.setattr(settings, 'google_client_id', 'test')
    monkeypatch.setattr(settings, 'google_client_secret', 'test')
    with tx() as conn:
        insert(conn, 'oauth_states', {'state_hash': security.sha256('oauth-state'), 'provider': 'google',
            'code_verifier': 'verifier', 'intent': 'login', 'expires_at': timeutil.now() + timedelta(minutes=5)})
    class Response:
        def raise_for_status(self): pass
        def json(self): return {'access_token': 'token', 'sub': 'google-sub', 'email': '  ' + user['email'].upper() + ' ', 'email_verified': True}
    monkeypatch.setattr(google_oauth.httpx, 'post', lambda *a, **k: Response())
    monkeypatch.setattr(google_oauth.httpx, 'get', lambda *a, **k: Response())
    with pytest.raises(AppError) as exc: google_oauth.callback('code','oauth-state','127.0.0.1','test')
    assert exc.value.code == 'email_unavailable'
    with tx() as conn: assert one(conn, 'select count(*) n from users')['n'] == 1


def test_retains_proofs_minimizes_pii_and_retries_physical_cleanup(world, tmp_path, monkeypatch, freeze):
    from app.services import support_attachments
    user = make_user('history_owner')
    api = login(user)
    avatars = tmp_path / 'avatars'
    avatars.mkdir()
    avatar = avatars / 'old.png'
    avatar.write_bytes(b'avatar')
    attachment = tmp_path / 'support.png'
    attachment.write_bytes(b'attachment')
    monkeypatch.setenv('MEDIA_DIR', str(tmp_path))
    monkeypatch.setattr(settings, 'support_attachments_dir', str(tmp_path))
    monkeypatch.setattr(settings, 'supabase_url', '')
    with tx() as conn:
        conn.execute("update users set avatar_url='/api/media/avatars/old.png',input_bindings='{}',marketing_opt_in=true where id=%s", (user['id'],))
        r = reservation(conn, world, user)
        s = session(conn, r)
        p = payment(conn, r)
        policy = one(conn, 'select id from policy_documents limit 1')
        acceptance = insert(conn, 'policy_acceptances', {'user_id': user['id'], 'policy_id': policy['id'], 'context': 'signup', 'ip': '127.0.0.1'})
        feedback = insert(conn, 'session_feedback', {'user_id': user['id'], 'session_id': s['id'], 'rating': 5, 'comment': 'Private comment'})
        ticket = insert(conn, 'support_tickets', {'user_id': user['id'], 'subject': 'Private subject'})
        insert(conn, 'support_messages', {'ticket_id': ticket['id'], 'author_user_id': user['id'], 'body': 'Private message'})
        a = insert(conn, 'support_attachments', {'ticket_id': ticket['id'], 'user_id': user['id'],
            'storage_key': 'support.png', 'mime_type': 'image/png', 'size_bytes': 10, 'sha256': 'a'*64})
        insert(conn, 'linked_accounts', {'user_id': user['id'], 'provider': 'google', 'link_type': 'oauth',
            'provider_subject': 'private-google', 'provider_email': user['email']})
        insert(conn, 'notification_deliveries', {'user_id': user['id'], 'channel': 'email', 'event_code': 'test',
            'template_code': 'test', 'dedupe_key': 'test', 'to_address': user['email']})
        conn.execute('insert into dev_mailbox(to_address,subject,body_text) values (%s,%s,%s)', (user['email'], 'Private subject', 'Private body'))
        audit_before = all_(conn, 'select * from audit_logs order by id')
    response = api.post('/me/deletion', json=payload(user))
    assert response.status_code == 202, response.text
    protocol = response.json()['protocol']
    assert api.c.cookies.get('lp_session') is None and api.c.cookies.get('lp_csrf') is None
    assert avatar.exists() and attachment.exists()  # Fora da transação principal.
    original_delete = support_attachments.delete_object
    monkeypatch.setattr(support_attachments, 'delete_object', lambda *a: (_ for _ in ()).throw(OSError('offline')))
    deletion.process_cleanup()
    assert not avatar.exists() and attachment.exists()
    with tx() as conn:
        assert one(conn, 'select status from data_subject_requests where id=%s', (protocol,))['status'] == 'in_progress'
        assert one(conn, 'select attempts from account_deletion_outbox where kind=\'attachment\'')['attempts'] == 1
        pending = one(conn, 'select purged_at,storage_key from support_attachments where id=%s', (a['id'],))
        assert pending['purged_at'] is not None and pending['storage_key'] == 'support.png'
    monkeypatch.setattr(support_attachments, 'delete_object', original_delete)
    freeze(timeutil.now() + timedelta(minutes=2))
    deletion.process_cleanup()
    assert not attachment.exists()
    with tx() as conn:
        u = one(conn, 'select * from users where id=%s', (user['id'],))
        assert u['status'] == 'deleted' and u['full_name'] == 'Usuário removido'
        for col in ('password_hash','avatar_url','input_bindings','owner_interest_at','owner_interest_source','suspended_reason'):
            assert u[col] is None
        assert u['marketing_opt_in'] is False
        assert not one(conn, 'select 1 from auth_sessions where user_id=%s and (ip is not null or user_agent is not null or revoked_at is null)', (user['id'],))
        assert one(conn, 'select status,total_cents from reservations where id=%s', (r['id'],)) == {'status': 'completed','total_cents': 100}
        assert one(conn, 'select status,amount_cents from payments where id=%s', (p['id'],)) == {'status': 'approved','amount_cents': 100}
        assert one(conn, 'select ip from policy_acceptances where id=%s', (acceptance['id'],))['ip'] == '127.0.0.1'
        assert all_(conn, 'select * from audit_logs where id<=%s order by id', (audit_before[-1]['id'],)) == audit_before
        assert one(conn, 'select rating,comment from session_feedback where id=%s', (feedback['id'],)) == {'rating': 5,'comment': ''}
        assert one(conn, 'select purged_at,storage_key from support_attachments where id=%s', (a['id'],))['storage_key'] == ''
        for t in ('linked_accounts','favorites','mfa_factors','mfa_recovery_codes','oauth_states','email_verification_codes','password_reset_tokens','dev_mailbox'):
            assert not one(conn, f'select 1 from {t}')
        assert one(conn, 'select payload,to_address,status from notification_deliveries')['payload'] == {}
        assert one(conn, 'select status,execution_state from data_subject_requests where id=%s', (protocol,)) == {'status': 'excluido','execution_state': 'done'}


def test_register_and_access_cannot_reactivate_deleted_account(world):
    user = make_user('cannot_revive')
    request(user)
    data = {'full_name': 'New Person', 'username': 'different_name', 'email': '  ' + user['email'].upper() + ' ',
        'password': 'NewStrongPassword123', 'password_confirm': 'NewStrongPassword123', 'accept_terms': True, 'accept_privacy': True, 'confirm_adult': True}
    with pytest.raises(AppError) as exc: auth.register(data, '127.0.0.1', 'test')
    assert exc.value.code == 'email_unavailable'
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn: conn.execute("update users set status='active',deleted_at=null where id=%s", (user['id'],))
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn: reservation(conn, world, user, 'confirmed')
    with pytest.raises(AppError):
        with tx() as conn: auth.create_session(conn, str(user['id']), '127.0.0.1', 'test')


def test_reservation_owner_obligation_includes_third_party(world):
    owner = make_user('owner_leave', roles=('owner',))
    renter = make_user('other_renter')
    with tx() as conn: reservation(conn, world, renter, 'confirmed', owner=owner['id'])
    with pytest.raises(AppError) as exc: request(owner)
    assert 'reservations' in [b['code'] for b in exc.value.extra['impediments']]


def test_concurrent_checkout_barrier_observes_new_obligation(world):
    user = make_user('concurrent_checkout')
    writing = Event()
    release = Event()
    def checkout():
        with tx() as conn:
            r = reservation(conn, world, user, 'confirmed')
            payment(conn, r, 'pending')
            writing.set()
            assert release.wait(10)
    with ThreadPoolExecutor(2) as pool:
        checkout_future = pool.submit(checkout)
        assert writing.wait(10)
        deletion_future = pool.submit(request, user)
        release.set()
        checkout_future.result(timeout=15)
        with pytest.raises(AppError) as exc: deletion_future.result(timeout=15)
    assert exc.value.status == 409


def test_deleted_legacy_accounts_are_not_backfilled():
    user = make_user('legacy_deleted')
    with tx() as conn:
        conn.execute("update users set status='deleted',deleted_at=%s,password_hash=null,email='legacy@removido.invalid' where id=%s", (timeutil.now(), user['id']))
        assert not one(conn, 'select 1 from deleted_email_blocks')


def test_key_cannot_be_silently_replaced_under_same_version(monkeypatch):
    user = make_user('immutable_key')
    request(user)
    monkeypatch.setattr(settings, 'deletion_email_hmac_keys', '{"v1":"different-dedicated-key-for-tests-0105"}')
    with tx() as conn:
        with pytest.raises(AppError) as exc: deletion_email.assert_available(conn, user['email'])
        assert exc.value.status == 503


def test_exclusive_profile_requires_assisted_removal(world):
    user = make_user('exclusive_user')
    with tx() as conn:
        device = one(conn, 'select physical_device_id from consoles where id=%s', (world['console']['id'],))['physical_device_id']
        profile = insert(conn, 'console_profiles', {'physical_device_id': device, 'version': 1,
            'profile_kind': 'cliente_exclusivo', 'client_user_id': user['id'], 'display_name': 'Private profile',
            'psn_online_id': 'PrivatePsn', 'expected_account_enc': security.encrypt('123'), 'expected_account_hash': 'hash',
            'proposed_by': user['id'], 'proposed_at': timeutil.now()})
    with pytest.raises(AppError) as exc: request(user)
    assert 'exclusive_profile' in [b['code'] for b in exc.value.extra['impediments']]
    with tx() as conn:
        conn.execute("update console_profiles set state='retirado',is_current=false where id=%s", (profile['id'],))
    request(user)
    with tx() as conn:
        p = one(conn, 'select * from console_profiles where id=%s', (profile['id'],))
        assert p['expected_account_enc'] == '' and p['display_name'] == 'Conta excluída'


def test_psapp_history_and_notice_remain_immutable(world):
    user = make_user('psapp_owner', roles=('owner',))
    with tx() as conn:
        account = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'owner_user_id': user['id'],
            'label': 'Private label', 'online_id': 'PrivatePsn', 'account_id': '123', 'status': 'disabled'})
        insert(conn, 'psapp_links', {'psn_account_id': account['id'], 'confirmed_account_id': '123', 'confirmed_online_id': 'PrivatePsn'})
        # Só o histórico deste vínculo: a tabela é imutável e guarda linhas de testes anteriores.
        history = all_(conn, 'select * from psapp_link_history where psn_account_id=%s order by revision', (account['id'],))
        notice = all_(conn, 'select * from psapp_notices')
    request(user)
    with tx() as conn:
        assert all_(conn, 'select * from psapp_link_history where psn_account_id=%s and revision=1', (account['id'],)) == history
        assert all_(conn, 'select * from psapp_notices') == notice
        link = one(conn, 'select * from psapp_links where psn_account_id=%s', (account['id'],))
        assert link['state'] == 'revoked' and link['confirmed_account_id'] is None and link['confirmed_online_id'] is None
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn: conn.execute("update psapp_link_history set state='revoked'")


def test_staff_transfers_open_tickets_before_leaving():
    make_user('other_admin', roles=('superadmin',))
    user = make_user('operator_leave', roles=('operator',))
    client = make_user('ticket_client')
    with tx() as conn:
        insert(conn, 'support_tickets', {'user_id': client['id'], 'subject': 'Open ticket', 'assigned_to': user['id']})
    with pytest.raises(AppError) as exc: request(user)
    assert 'staff_responsibilities' in [b['code'] for b in exc.value.extra['impediments']]


def _cancelled_preparation(conn, world, user, *, legacy):
    r = reservation(conn, world, user, 'cancelled')
    prep = insert(conn, 'console_preparations', {'reservation_id': r['id'], 'console_id': r['console_id'],
        'status': 'pending', 'attempts': 1})
    if legacy:
        conn.execute('insert into preparation_cleanup_cutovers values (%s,2)', (prep['id'],))
    else:
        conn.execute('''insert into preparation_cleanup_receipts
            (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,1,%s)''',
            (prep['id'], r['id'], r['console_id'], world['agent']['id']))
    return r, prep


def _codes(user):
    return [b['code'] for b in deletion.eligibility(str(user['id']))['impediments']]


@pytest.mark.parametrize('legacy', [True, False])
def test_resolved_preparation_stops_blocking_deletion(world, legacy):
    user = make_user('prep_resolved')
    with tx() as conn:
        r, prep = _cancelled_preparation(conn, world, user, legacy=legacy)
    assert _codes(user) == ['preparations']  # pendente sem resolução continua bloqueando
    resolve = recovery.resolve_legacy_preparation if legacy else recovery.resolve_unleased_preparation
    with tx() as conn:
        resolve(conn, r, 'Verificação operacional registrada', str(user['id']))
    assert _codes(user) == []
    # Consulta em andamento segue bloqueando, mesmo com resolução.
    with tx() as conn:
        conn.execute("update console_preparations set attempt_until=clock_timestamp()+interval '1 minute' where id=%s",
                     (prep['id'],))
    assert _codes(user) == ['preparations']
    # Tentativa posterior à decisão não é coberta por ela.
    with tx() as conn:
        conn.execute('update console_preparations set attempts=2,attempt_until=null where id=%s', (prep['id'],))
    assert _codes(user) == ['preparations']
    with tx() as conn:
        conn.execute('update console_preparations set attempts=1 where id=%s', (prep['id'],))
    assert request(user)['status'] == 'in_progress'


def test_resolution_of_one_preparation_does_not_release_another(world):
    user = make_user('prep_two')
    with tx() as conn:
        resolved, _ = _cancelled_preparation(conn, world, user, legacy=True)
        _cancelled_preparation(conn, world, user, legacy=True)
        recovery.resolve_legacy_preparation(conn, resolved, 'Verificação operacional registrada', str(user['id']))
    assert _codes(user) == ['preparations']
    with pytest.raises(AppError) as error:
        request(user)
    assert error.value.code == 'deletion_blocked'


def _later_attempt(conn, world, r, prep):
    conn.execute('update console_preparations set attempts=2 where id=%s', (prep['id'],))
    conn.execute('''insert into preparation_cleanup_receipts
        (preparation_id,reservation_id,console_id,attempt,dispatch_agent_id) values (%s,%s,%s,2,%s)''',
        (prep['id'], r['id'], r['console_id'], world['agent']['id']))


def test_legacy_preparation_requires_legacy_resolution(world):
    user = make_user('prep_mixed')
    with tx() as conn:
        r, prep = _cancelled_preparation(conn, world, user, legacy=True)
        _later_attempt(conn, world, r, prep)
        recovery.resolve_unleased_preparation(conn, r, 'Verificação operacional registrada', str(user['id']))
    assert _codes(user) == ['preparations']  # a decisão cobriu só a tentativa 2, não as anteriores ao corte
    with tx() as conn:
        recovery.resolve_legacy_preparation(conn, r, 'Verificação operacional registrada', str(user['id']))
    assert _codes(user) == []


def test_later_attempt_with_proof_keeps_resolved_preparation_released(world):
    user = make_user('prep_proven')
    with tx() as conn:
        r, prep = _cancelled_preparation(conn, world, user, legacy=True)
        recovery.resolve_legacy_preparation(conn, r, 'Verificação operacional registrada', str(user['id']))
        _later_attempt(conn, world, r, prep)
    assert _codes(user) == ['preparations']
    with tx() as conn:
        conn.execute('update preparation_cleanup_receipts set unleased_confirmed_at=clock_timestamp() where preparation_id=%s',
                     (prep['id'],))
    assert _codes(user) == []
