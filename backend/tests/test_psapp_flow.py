"""P3: PostgreSQL descartável, HTTP real e agente/Sony substituídos em memória."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from dataclasses import replace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from app.core.db import tx, insert, one
from app.core.errors import AppError
from app.services import psapp_flow as flow, psapp_link as data, ps_app_link as auth
from conftest import admin_api, at, enrollment_payload, make_user, login, reserve
from test_psapp_link_data import link_world
from test_console_reconnect import active


def enabled(conn, value=True):
    conn.execute('''insert into global_settings(key,value) values ('psapp_link_enabled',%s)
        on conflict(key) do update set value=excluded.value''', (Jsonb(value),))


@pytest.fixture
def linked_world(link_world, monkeypatch):
    w = link_world
    with tx() as conn:
        enabled(conn)
    monkeypatch.setattr(flow, '_transport', lambda conn, aid: ('https://agent.invalid', 'synthetic-token'))
    calls = []
    def send(target, action, payload):
        calls.append((action, payload))
        identity = {'account_id': '12345', 'online_id': 'Player_1'}
        if action == 'identify':
            return identity
        if action == 'confirm':
            return {'ok': True, 'vault_ref': payload['attempt_id'], **identity}
        return {'ok': True}
    monkeypatch.setattr(flow, '_send', send)
    return {**w, 'calls': calls, 'send': send}


def issue(w, action='link'):
    return flow.start(w['p'], w['account']['id'], auth.StartIn(
        password=w['user']['password'], action=action, version=auth.VERSION))['authorization']


def candidate(w):
    token = issue(w)
    result = flow.identify(w['p'], w['account']['id'], flow.IdentifyIn(
        authorization=token, revision=1, npsso='synthetic-npsso'))
    body = flow.ConfirmIn(authorization=token, revision=1, account_id=result['account_id'],
        online_id=result['online_id'], identity_confirmed=True, identity_proof=result['identity_proof'],
        accepted=True, notice_version=result['notice']['version'], notice_hash=result['notice']['hash'])
    return body


def test_complete_link_and_revoke_preserve_immutable_evidence(linked_world):
    w = linked_world
    body = candidate(w)
    result = flow.confirm(w['p'], w['account']['id'], body)
    assert result['state'] == 'active' and not result['cleanup_pending']
    assert not {'vault_ref', 'confirmed_online_id', 'confirmed_account_id'} & result.keys()
    with tx() as conn:
        evidence = one(conn, 'select * from psapp_acceptances where psn_account_id=%s', (w['account']['id'],))
        private = one(conn, 'select * from psapp_links where psn_account_id=%s', (w['account']['id'],))
        assert private['confirmed_online_id'] == 'Player_1'
        assert private['acceptance_id'] == evidence['id']
    revoke = flow.ProofIn(authorization=issue(w, 'revoke'), revision=result['revision'])
    result = flow.revoke(w['p'], w['account']['id'], revoke)
    assert result['state'] == 'revoked' and result['revoked_at'] and not result['cleanup_pending']
    with tx() as conn:
        saved = one(conn, 'select * from psapp_acceptances where id=%s', (evidence['id'],))
        assert saved == evidence
        private = one(conn, 'select * from psapp_links where psn_account_id=%s', (w['account']['id'],))
        assert private['vault_ref'] is None and private['cleanup_vault_ref'] is None
        assert private['confirmed_online_id'] == 'Player_1'


def test_wrong_visual_identity_or_unconfirmed_cannot_activate(linked_world):
    w = linked_world
    body = candidate(w)
    for change in ({'online_id': 'Wrong_1'}, {'account_id': '999'}, {'identity_confirmed': False}):
        with pytest.raises(AppError) as exc:
            flow.confirm(w['p'], w['account']['id'], body.model_copy(update=change))
        assert exc.value.code == 'psapp_identity'
    assert [c[0] for c in w['calls']] == ['identify']


@pytest.mark.parametrize('online,account', [('', '12345'), ('Player_1', '999')])
def test_sony_identity_mismatch_rejected_before_acceptance(linked_world, monkeypatch, online, account):
    w = linked_world
    monkeypatch.setattr(flow, '_send', lambda *args: {'online_id': online, 'account_id': account})
    with pytest.raises(AppError) as exc:
        candidate(w)
    assert exc.value.code == 'psapp_identity'
    with tx() as conn:
        assert data.state(conn, w['account']['id'])['state'] == 'incomplete'
        assert not one(conn, 'select id from psapp_acceptances where psn_account_id=%s', (w['account']['id'],))


def test_sony_offline_leaves_incomplete_and_tracks_cleanup(linked_world, monkeypatch):
    w = linked_world
    body = candidate(w)
    def unavailable(*args):
        raise AppError(503, 'synthetic-network-failure', 'must-never-leak')
    monkeypatch.setattr(flow, '_send', unavailable)
    with pytest.raises(AppError) as exc:
        flow.confirm(w['p'], w['account']['id'], body)
    assert exc.value.code == 'psapp_incomplete' and 'must-never-leak' not in exc.value.message
    with tx() as conn:
        saved = one(conn, 'select * from psapp_links where psn_account_id=%s', (w['account']['id'],))
        assert saved['state'] == 'incomplete' and saved['vault_ref'] is None
        assert saved['cleanup_pending'] and saved['cleanup_vault_ref']
        with pytest.raises(AppError) as exc:
            flow.require_console_link(conn, w['console']['id'])
        assert exc.value.code == 'psapp_incomplete'


def test_revision_changed_during_agent_call_cannot_activate(linked_world, monkeypatch):
    w = linked_world
    body = candidate(w)
    def send(target, action, payload):
        if action == 'confirm':
            with tx() as conn:
                conn.execute('update psapp_links set revision=revision+1 where psn_account_id=%s', (w['account']['id'],))
        return w['send'](target, action, payload)
    monkeypatch.setattr(flow, '_send', send)
    with pytest.raises(AppError) as exc:
        flow.confirm(w['p'], w['account']['id'], body)
    assert exc.value.code == 'psapp_incomplete'
    assert any(action == 'revoke' for action, _ in w['calls'])
    with tx() as conn:
        assert data.state(conn, w['account']['id'])['state'] == 'incomplete'


def test_mfa_revoked_during_external_call_cannot_activate(linked_world, monkeypatch):
    w = linked_world
    body = candidate(w)
    def send(target, action, payload):
        if action == 'confirm':
            with tx() as conn:
                conn.execute('update mfa_factors set disabled_at=clock_timestamp() where user_id=%s', (w['p'].user_id,))
        return w['send'](target, action, payload)
    monkeypatch.setattr(flow, '_send', send)
    with pytest.raises(AppError) as exc:
        flow.confirm(w['p'], w['account']['id'], body)
    assert exc.value.code == 'psapp_incomplete'
    with tx() as conn:
        assert data.state(conn, w['account']['id'])['state'] == 'incomplete'


def test_ps4_admission_and_existing_session_unchanged(linked_world):
    w = linked_world
    with tx() as conn:
        ps4 = one(conn, "select id from platforms where code='PS4'")
        console = insert(conn, 'consoles', {'code': 'PS4-P3', 'name': 'Synthetic PS4',
            'platform_id': ps4['id'], 'agent_id': w['agent']['id']})
        flow.require_console_link(conn, console['id'])
        flow.require_console_link(conn, w['console']['id'], existing_session=True)
        with pytest.raises(AppError):
            flow.require_console_link(conn, w['console']['id'])


def test_session_wins_race_and_blocks_identify_and_revoke(linked_world, freeze):
    w = linked_world
    result = flow.confirm(w['p'], w['account']['id'], candidate(w))
    _, _, sid = active(w, freeze)
    token = issue(w, 'revoke')
    with pytest.raises(AppError) as exc:
        flow.revoke(w['p'], w['account']['id'], flow.ProofIn(authorization=token, revision=result['revision']))
    assert exc.value.code == 'app_link_busy'
    with tx() as conn:
        assert data.state(conn, w['account']['id'])['state'] == 'active'
        assert one(conn, 'select status from game_sessions where id=%s', (sid,))['status'] == 'active'


def test_session_cannot_start_while_agent_confirmation_is_in_flight(linked_world, freeze):
    w = linked_world
    body = candidate(w)
    entered, release = Event(), Event()
    def send(target, action, payload):
        if action == 'confirm':
            entered.set()
            assert release.wait(20)
        return w['send'](target, action, payload)
    from unittest.mock import patch
    with patch.object(flow, '_send', send), ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(flow.confirm, w['p'], w['account']['id'], body)
        try:
            assert entered.wait(20)
            with tx() as conn:
                with pytest.raises(AppError) as exc:
                    from app.services import sessions
                    sessions.prepare_session(conn, {'id': uuid4(), 'console_id': w['console']['id']})
                assert exc.value.code == 'psapp_incomplete'
        finally:
            release.set()
        assert future.result(timeout=20)['state'] == 'active'


def test_owner_routes_scope_mfa_csrf_and_disabled_flag(world, monkeypatch):
    user = make_user('psapp_owner', roles=('owner',))
    api = login(user)
    client = login(make_user('psapp_client_mfa', roles=('client',)))
    denied = client.post('/me/mfa/setup')
    assert denied.status_code == 403 and denied.json()['code'] == 'forbidden'
    setup = api.post('/me/mfa/setup')
    assert setup.status_code == 200, setup.text
    from app.core import timeutil
    import pyotp
    secret = setup.json()['secret']
    assert setup.json()['otpauth_uri'].startswith('otpauth://totp/')
    confirmed = api.post('/me/mfa/confirm', json={'code': pyotp.TOTP(secret).at(timeutil.now())})
    assert confirmed.status_code == 200, confirmed.text
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    with tx() as conn:
        enabled(conn)
        account = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'label': 'Synthetic owner',
            'status': 'linked', 'account_id': '12345', 'online_id': 'Player_1', 'owner_user_id': user['id'],
            'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc)})
        other = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'label': 'Other account',
            'status': 'linked', 'account_id': '999', 'online_id': 'Other_1'})
    prefix = '/owner/psn-accounts/'
    body = {'password': user['password'], 'action': 'link', 'version': auth.VERSION}
    assert api.post(prefix + str(other['id']) + '/app-link/start', json=body).status_code == 404
    grant = api.post(prefix + str(account['id']) + '/app-link/start', json=body)
    assert grant.status_code == 200, grant.text
    token = grant.json()['authorization']
    identify = {'authorization': token, 'revision': 1, 'npsso': 'synthetic-npsso'}
    confirm_payload = dict(authorization=token, revision=1, account_id='12345', online_id='Player_1',
        identity_confirmed=True, identity_proof='0' * 64, accepted=True,
        notice_version=data.NOTICE_VERSION, notice_hash=data.notice()['hash'])
    for endpoint, payload in [('identify', identify), ('confirm', confirm_payload),
                              ('revoke', {'authorization': token, 'revision': 1})]:
        r = api.post(prefix + str(other['id']) + '/app-link/' + endpoint, json=payload)
        assert r.status_code == 404, r.text
    r = api.get(prefix + str(other['id']) + '/app-link/state', headers={'X-PSApp-Authorization': token})
    assert r.status_code == 404
    # Uma conta própria não concede acesso a consoles de outro titular.
    with tx() as conn:
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s',
            (account['id'], world['console']['id']))
    assert api.post(prefix + str(account['id']) + '/app-link/identify', json=identify).status_code == 404
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], world['console']['id']))
    monkeypatch.setattr(flow, '_transport', lambda conn, aid: ('https://agent.invalid', 'synthetic-token'))
    def send(target, action, payload):
        result = {'account_id': '12345', 'online_id': 'Player_1'}
        if action == 'confirm':
            result.update(ok=True, vault_ref=payload['attempt_id'])
        return result
    monkeypatch.setattr(flow, '_send', send)
    r = api.post(prefix + str(account['id']) + '/app-link/identify', json=identify)
    assert r.status_code == 200, r.text
    confirm_payload.update(identity_proof=r.json()['identity_proof'])
    r = api.post(prefix + str(account['id']) + '/app-link/confirm', json=confirm_payload)
    assert r.status_code == 200 and r.json()['state'] == 'active', r.text
    with tx() as conn:
        conn.execute('update auth_sessions set mfa_verified_at=null where user_id=%s', (user['id'],))
    assert api.post(prefix + str(account['id']) + '/app-link/identify', json=identify).status_code == 403
    with tx() as conn:
        enabled(conn, False)
    assert api.post(prefix + str(account['id']) + '/app-link/start', json=body).status_code == 404


def test_admin_http_complete_flow_csrf_replay_and_state(linked_world):
    w = linked_world
    api, user = admin_api('psapp_http_admin')
    prefix = f"/admin/psn-accounts/{w['account']['id']}/app-link/"
    start = {'password': user['password'], 'action': 'link', 'version': auth.VERSION}
    r = api.post(prefix + 'start', json=start)
    assert r.status_code == 200, r.text
    token = r.json()['authorization']
    r = api.get(prefix + 'state', headers={'X-PSApp-Authorization': token})
    assert r.status_code == 200 and r.json()['state'] == 'incomplete'
    assert r.headers['cache-control'] == 'no-store'
    identify = {'authorization': token, 'revision': r.json()['revision'], 'npsso': 'synthetic-npsso'}
    r = api.c.post(prefix + 'identify', json=identify)  # sem header CSRF
    assert r.status_code == 403 and r.json()['code'] == 'csrf'
    r = api.post(prefix + 'identify', json=identify)
    assert r.status_code == 200, r.text
    identity = r.json()
    confirm = {k: identity[k] for k in ('account_id', 'online_id', 'revision', 'identity_proof')}
    confirm.update(authorization=token, identity_confirmed=True, accepted=True,
        notice_version=identity['notice']['version'], notice_hash=identity['notice']['hash'])
    r = api.post(prefix + 'confirm', json=confirm)
    assert r.status_code == 200 and r.json()['state'] == 'active', r.text
    revision = r.json()['revision']
    assert api.post(prefix + 'confirm', json=confirm).status_code == 409
    start['action'] = 'revoke'
    r = api.post(prefix + 'start', json=start)
    assert r.status_code == 200, r.text
    r = api.post(prefix + 'revoke', json={'authorization': r.json()['authorization'], 'revision': revision})
    assert r.status_code == 200 and r.json()['state'] == 'revoked', r.text
    assert not r.json()['cleanup_pending']


def test_history_keeps_revoked_identity_after_relink_and_is_immutable(linked_world, freeze):
    from psycopg.errors import CheckViolation
    w = linked_world
    result = flow.confirm(w['p'], w['account']['id'], candidate(w))
    revoke = flow.ProofIn(authorization=issue(w, 'revoke'), revision=result['revision'])
    revoked = flow.revoke(w['p'], w['account']['id'], revoke)
    with tx() as conn:
        rows = conn.execute('select * from psapp_link_history where psn_account_id=%s order by revision',
            (w['account']['id'],)).fetchall()
        assert any(r['state'] == 'active' and r['confirmed_online_id'] == 'Player_1' for r in rows)
        assert any(r['state'] == 'revoked' and r['revoked_at'] for r in rows)
        with pytest.raises(CheckViolation), conn.transaction():
            conn.execute('delete from psapp_link_history where psn_account_id=%s', (w['account']['id'],))
        assert 'vault_ref' not in rows[-1] and 'refresh_token' not in rows[-1]
    from app.core import timeutil
    from datetime import timedelta
    freeze(timeutil.now() + timedelta(seconds=301))
    token = issue(w)
    identity = flow.identify(w['p'], w['account']['id'], flow.IdentifyIn(
        authorization=token, revision=revoked['revision'], npsso='synthetic-npsso'))
    body = flow.ConfirmIn(authorization=token, revision=revoked['revision'], account_id=identity['account_id'],
        online_id=identity['online_id'], identity_confirmed=True, identity_proof=identity['identity_proof'],
        accepted=True, notice_version=data.NOTICE_VERSION, notice_hash=data.notice()['hash'])
    assert flow.confirm(w['p'], w['account']['id'], body)['state'] == 'active'
    with tx() as conn:
        assert one(conn, "select 1 from psapp_link_history where psn_account_id=%s and state='revoked'",
            (w['account']['id'],))


def test_expired_authorization_after_sony_cannot_activate(linked_world, monkeypatch, freeze):
    from app.core import timeutil
    from datetime import timedelta
    w = linked_world
    body = candidate(w)
    def send(target, action, payload):
        if action == 'confirm':
            freeze(timeutil.now() + timedelta(seconds=121))
        return w['send'](target, action, payload)
    monkeypatch.setattr(flow, '_send', send)
    with pytest.raises(AppError) as exc:
        flow.confirm(w['p'], w['account']['id'], body)
    assert exc.value.code == 'psapp_incomplete'
    with tx() as conn:
        assert data.state(conn, w['account']['id'])['state'] == 'incomplete'


def test_revoke_offline_preserves_pending_cleanup_and_can_retry(linked_world, monkeypatch, freeze):
    w = linked_world
    result = flow.confirm(w['p'], w['account']['id'], candidate(w))
    def offline(*args):
        raise AppError(503, 'synthetic-offline', 'offline')
    monkeypatch.setattr(flow, '_send', offline)
    r = flow.revoke(w['p'], w['account']['id'], flow.ProofIn(authorization=issue(w, 'revoke'), revision=result['revision']))
    assert r['state'] == 'revoked' and r['cleanup_pending']
    # Cota persistente de provas do P1: avança somente o relógio descartável.
    from app.core import timeutil
    from datetime import timedelta
    freeze(timeutil.now() + timedelta(seconds=301))
    monkeypatch.setattr(flow, '_send', w['send'])
    result = flow.revoke(w['p'], w['account']['id'], flow.ProofIn(authorization=issue(w, 'revoke'), revision=r['revision']))
    assert result['state'] == 'revoked' and not result['cleanup_pending']


def test_mel333_cleanup_pending_repete_ate_o_agente_confirmar(linked_world, monkeypatch, freeze):
    """Vínculo revogado com limpeza pendente (agente respondeu não-ok): relink recusado, revogar de novo conclui."""
    w = linked_world
    result = flow.confirm(w['p'], w['account']['id'], candidate(w))
    monkeypatch.setattr(flow, '_send', lambda *a: {'ok': False})
    r = flow.revoke(w['p'], w['account']['id'], flow.ProofIn(authorization=issue(w, 'revoke'), revision=result['revision']))
    assert r['state'] == 'revoked' and r['cleanup_pending']
    from app.core import timeutil
    from datetime import timedelta
    freeze(timeutil.now() + timedelta(seconds=301))
    with pytest.raises(AppError) as exc:
        flow.identify(w['p'], w['account']['id'], flow.IdentifyIn(
            authorization=issue(w), revision=r['revision'], npsso='synthetic-npsso'))
    assert exc.value.code == 'psapp_relink'
    # a tela repete a mesma revogação com a mesma confirmação de senha
    sent = []
    monkeypatch.setattr(flow, '_send', lambda target, action, payload: sent.append((action, payload)) or {'ok': True})
    again = flow.revoke(w['p'], w['account']['id'], flow.ProofIn(authorization=issue(w, 'revoke'), revision=r['revision']))
    assert again['state'] == 'revoked' and not again['cleanup_pending']
    assert [a for a, _ in sent] == ['revoke']


def test_mel333_incomplete_com_limpeza_pendente_tambem_conclui(linked_world, monkeypatch, freeze):
    w = linked_world
    body = candidate(w)
    def unavailable(*args):
        raise AppError(503, 'synthetic-network-failure', 'offline')
    monkeypatch.setattr(flow, '_send', unavailable)
    with pytest.raises(AppError):
        flow.confirm(w['p'], w['account']['id'], body)
    with tx() as conn:
        saved = one(conn, 'select * from psapp_links where psn_account_id=%s', (w['account']['id'],))
    assert saved['state'] == 'incomplete' and saved['cleanup_pending']
    from app.core import timeutil
    from datetime import timedelta
    freeze(timeutil.now() + timedelta(seconds=301))
    monkeypatch.setattr(flow, '_send', w['send'])
    r = flow.revoke(w['p'], w['account']['id'], flow.ProofIn(authorization=issue(w, 'revoke'), revision=saved['revision']))
    assert r['state'] == 'revoked' and not r['cleanup_pending']
    assert [a for a, _ in w['calls']].count('revoke') == 1


def test_mel333_proprietario_repete_limpeza_so_da_propria_conta(world, monkeypatch, freeze):
    user = make_user('psapp_owner333', roles=('owner',))
    api = login(user)
    client = login(make_user('psapp_client333_mfa', roles=('client',)))
    denied = client.post('/me/mfa/setup')
    assert denied.status_code == 403 and denied.json()['code'] == 'forbidden'
    setup = api.post('/me/mfa/setup')
    assert setup.status_code == 200, setup.text
    from app.core import timeutil
    from datetime import timedelta
    import pyotp
    secret = setup.json()['secret']
    assert setup.json()['otpauth_uri'].startswith('otpauth://totp/')
    confirmed = api.post('/me/mfa/confirm', json={'code': pyotp.TOTP(secret).at(timeutil.now())})
    assert confirmed.status_code == 200, confirmed.text
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    with tx() as conn:
        enabled(conn)
        account = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'label': 'Synthetic owner',
            'status': 'linked', 'account_id': '12345', 'online_id': 'Player_1', 'owner_user_id': user['id'],
            'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc)})
        other = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'label': 'Other account',
            'status': 'linked', 'account_id': '999', 'online_id': 'Other_1'})
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s',
            (account['id'], world['console']['id']))
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], world['console']['id']))
    prefix = '/owner/psn-accounts/'
    monkeypatch.setattr(flow, '_transport', lambda conn, aid: ('https://agent.invalid', 'synthetic-token'))
    mode = {'revoke_ok': False}
    def send(target, action, payload):
        result = {'account_id': '12345', 'online_id': 'Player_1'}
        if action == 'confirm':
            result.update(ok=True, vault_ref=payload['attempt_id'])
        if action == 'revoke':
            return {'ok': mode['revoke_ok']}
        return result
    monkeypatch.setattr(flow, '_send', send)
    clock = {'extra': 0}
    def grant(action):
        # A cota de provas é persistente (5 por 5 min): avança só o relógio descartável.
        clock['extra'] += 301
        freeze(timeutil.now() + timedelta(seconds=clock['extra']))
        r = api.post(prefix + str(account['id']) + '/app-link/start',
                     json={'password': user['password'], 'action': action, 'version': auth.VERSION})
        assert r.status_code == 200, r.text
        return r.json()['authorization']
    token = grant('link')
    r = api.post(prefix + str(account['id']) + '/app-link/identify',
                 json={'authorization': token, 'revision': 1, 'npsso': 'synthetic-npsso'})
    assert r.status_code == 200, r.text
    r = api.post(prefix + str(account['id']) + '/app-link/confirm', json=dict(
        authorization=token, revision=1, account_id='12345', online_id='Player_1', identity_confirmed=True,
        identity_proof=r.json()['identity_proof'], accepted=True,
        notice_version=data.NOTICE_VERSION, notice_hash=data.notice()['hash']))
    assert r.status_code == 200 and r.json()['state'] == 'active', r.text
    r = api.post(prefix + str(account['id']) + '/app-link/revoke',
                 json={'authorization': grant('revoke'), 'revision': r.json()['revision']})
    assert r.status_code == 200 and r.json()['state'] == 'revoked' and r.json()['cleanup_pending'], r.text
    revision = r.json()['revision']
    row = [a for a in api.get('/owner/psn-accounts').json() if a['id'] == str(account['id'])][0]
    assert row['app_link_status'] == 'revoked' and row['app_link_cleanup_pending'] is True
    assert all(a['id'] != str(other['id']) for a in api.get('/owner/psn-accounts').json())
    # conta de outro titular continua inacessível, mesmo com autorização válida da própria conta
    assert api.post(prefix + str(other['id']) + '/app-link/revoke',
                    json={'authorization': grant('revoke'), 'revision': revision}).status_code == 404
    mode['revoke_ok'] = True
    r = api.post(prefix + str(account['id']) + '/app-link/revoke',
                 json={'authorization': grant('revoke'), 'revision': revision})
    assert r.status_code == 200 and r.json()['state'] == 'revoked' and not r.json()['cleanup_pending'], r.text
    row = [a for a in api.get('/owner/psn-accounts').json() if a['id'] == str(account['id'])][0]
    assert row['app_link_cleanup_pending'] is False


def test_console_edit_blocked_during_session(linked_world, freeze):
    w = linked_world
    flow.confirm(w['p'], w['account']['id'], candidate(w))
    active(w, freeze)
    with tx() as conn:
        with pytest.raises(AppError) as exc:
            flow.guard_console_change(conn, w['console']['id'])
        assert exc.value.code in ('active_session', 'operation_busy')
        from app.services import ps5_selection
        with pytest.raises(AppError) as exc:
            ps5_selection.persist_resolved_selection('ab' * 32, w['console']['id'], w['account']['id'],
                destination='configuration', conn=conn)
        assert exc.value.code in ('active_session', 'operation_busy')


def test_changed_remote_play_identity_blocks_new_ps5_use(linked_world):
    w = linked_world
    flow.confirm(w['p'], w['account']['id'], candidate(w))
    with tx() as conn:
        conn.execute('update psn_accounts set account_id=%s where id=%s', ('999', w['account']['id']))
        with pytest.raises(AppError) as exc:
            flow.require_console_link(conn, w['console']['id'])
        assert exc.value.code == 'psapp_incomplete'


def test_console_sem_vinculo_nao_recebe_reserva_e_preparo_falha_com_causa(linked_world):
    """BUG-0105: PS5 sem o PlayStation App completo some da oferta e o preparo falha já, com a causa."""
    w = linked_world
    from app.services import scheduling
    with tx() as conn:
        assert flow.console_link_ready(conn, w['console']['id']) is False
        assert all(str(row['id']) != str(w['console']['id']) for row in scheduling.eligible_consoles(conn, None))
        enabled(conn, False)
        assert flow.console_link_ready(conn, w['console']['id']) is True


def test_mel0123_link_switch_is_superadmin_only_and_counts_unlinked_ps5():
    path = '/admin/settings/psapp_link_enabled'
    body = {'value': True, 'reason': 'MEL-0123'}
    adm, _ = admin_api('psapp_switch_adm', role='admin')
    assert adm.put(path, json=body).status_code == 403
    sup, _ = admin_api('psapp_switch_sup')
    settings = sup.get('/admin/settings').json()
    assert 'psapp_link_enabled' in settings['critical']
    assert settings['psapp_unlinked_ps5'] == 0
    assert sup.put(path, json=body).status_code == 200
    with tx() as conn:
        event = one(conn, "select reason from audit_logs where action='settings.changed' and record_id='psapp_link_enabled'")
        assert event['reason'] == 'MEL-0123'


def test_mel0123_conta_reservas_que_vao_falhar(world, freeze):
    """Ligar a exigência não cancela nada, mas a confirmação informa as reservas que falharão no horário."""
    freeze(at(2, 8))
    api = login(make_user())
    sup, _ = admin_api('psapp_switch_sup2')
    assert sup.get('/admin/settings').json()['psapp_unlinked_reservations'] == 0
    assert reserve(api, world, 10).status_code == 201
    assert sup.get('/admin/settings').json()['psapp_unlinked_reservations'] == 1
