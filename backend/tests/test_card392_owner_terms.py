"""Reaceite explícito preserva evidências anteriores e não repete a inscrição."""
import pytest
import pyotp
from datetime import timedelta
from uuid import uuid4

from app.core import timeutil
from app.core.db import tx, one, insert
from app.services import ps_app_link
from conftest import enrollment_payload, login, make_user
from test_aluguel_console import v21


@pytest.fixture
def outdated(world):
    user = make_user('terms392', roles=('owner',), accept_terms=False)
    api = login(user)
    old = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(old)).status_code == 200
    with tx() as conn:
        evidence = one(conn, 'select * from policy_acceptances where user_id=%s', (user['id'],))
        conn.execute("update policy_documents set is_current=false where kind='owner_terms'")
        current = insert(conn, 'policy_documents', {'kind': 'owner_terms', 'version': str(uuid4()),
            'title': old['title'], 'body': old['body'], 'is_current': True,
            'published_at': timeutil.now(), 'requires_legal_review': False})
        account = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'label': 'Terms test',
            'status': 'linked', 'account_id': '12345', 'online_id': 'Player_1', 'owner_user_id': user['id'],
            'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc)})
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled','true') on conflict(key) do update set value='true'")
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], world['console']['id']))
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s', (account['id'], world['console']['id']))
    yield api, user, evidence, account
    with tx() as conn:
        conn.execute('update policy_documents set is_current=false where id=%s', (current['id'],))
        conn.execute('update policy_documents set is_current=true where id=%s', (old['id'],))


def test_old_acceptance_blocks_link_then_explicit_reacceptance_unblocks(outdated):
    api, user, evidence, account = outdated
    path = f"/owner/psn-accounts/{account['id']}/app-link/start"
    body = {'password': user['password'], 'action': 'link', 'version': ps_app_link.VERSION}
    denied = api.post(path, json=body)
    assert denied.status_code == 403
    assert denied.json()['code'] == 'owner_terms_outdated'
    assert denied.json()['detail'] == 'Aceite a versão vigente dos termos do proprietário para continuar'
    terms = api.get('/owner/terms').json()
    assert not terms['accepted_at']
    payload = enrollment_payload(terms)
    with tx() as conn:
        original_user = one(conn, 'select * from users where id=%s', (user['id'],))
        original_roles = conn.execute('select * from role_assignments where user_id=%s', (user['id'],)).fetchall()
    assert api.post('/owner/terms/accept', json=payload).status_code == 200
    assert api.post('/owner/terms/accept', json=payload).status_code == 200
    assert api.post('/owner/terms/accept', json={**payload, 'text_hash': '0'*64}).status_code == 409
    with tx() as conn:
        assert one(conn, 'select * from users where id=%s', (user['id'],)) == original_user
        assert conn.execute('select * from role_assignments where user_id=%s', (user['id'],)).fetchall() == original_roles
    setup = api.post('/me/mfa/setup').json()
    assert api.post('/me/mfa/confirm', json={'code': pyotp.TOTP(setup['secret']).at(timeutil.now())}).status_code == 200
    grant = api.post(path, json=body)
    assert grant.status_code == 200, grant.text
    with tx() as conn:
        assert one(conn, 'select * from policy_acceptances where id=%s', (evidence['id'],)) == evidence
        assert one(conn, 'select count(*) n from policy_acceptances where user_id=%s', (user['id'],))['n'] == 2
        acceptance = one(conn, 'select * from policy_acceptances where user_id=%s and policy_id=%s', (user['id'], terms['id']))
        assert acceptance['context'] == 'owner_enrollment'
        assert acceptance['details']['text_hash'] == terms['text_hash']
        audit = one(conn, "select details from audit_logs where action='owner.terms_reaccepted' and record_id=%s", (str(acceptance['id']),))
        assert audit['details']['text_hash'] == terms['text_hash']
        assert audit['details']['version'] == terms['version']
        assert audit['details']['ip'] == acceptance['ip']
        assert one(conn, "select count(*) n from audit_logs where action='owner.terms_reaccepted'")['n'] == 1


@pytest.mark.parametrize('change,code', [({'text_hash': '0'*64}, 'outdated_terms'),
    ({'accepted_sections': []}, 'acceptance_required'), ({'password': 'wrong'}, 'invalid_password'),
    ({'accepted': False}, 'acceptance_required')])
def test_reacceptance_validates_same_controls(outdated, change, code):
    api, user, evidence, account = outdated
    terms = api.get('/owner/terms').json()
    result = api.post('/owner/terms/accept', json={**enrollment_payload(terms), **change})
    assert result.json()['code'] == code, result.text
    with tx() as conn:
        assert not one(conn, 'select 1 from policy_acceptances where user_id=%s and policy_id=%s', (user['id'], terms['id']))


def test_non_owner_cannot_reaccept_or_gain_owner_role(world):
    api = login(make_user('client392'))
    terms = api.get('/owner/program-terms').json()
    result = api.post('/owner/terms/accept', json=enrollment_payload(terms))
    assert result.status_code == 403


@pytest.mark.parametrize('role', ['operator', 'admin', 'superadmin'])
def test_staff_and_superadmin_cannot_reaccept_even_in_owner_view(world, role):
    owner = make_user('view_owner392', roles=('owner',))
    api = login(make_user(f'staff392_{role}', roles=(role,)))
    terms = login(owner).get('/owner/terms').json()
    result = api.post('/owner/terms/accept', json=enrollment_payload(terms),
                      headers={'X-View-Owner': str(owner['id'])})
    assert result.status_code == 403
    assert result.json()['code'] == 'forbidden'
    with tx() as conn:
        assert not one(conn, 'select 1 from policy_acceptances where policy_id=%s', (terms['id'],))


def test_logical_rollout_keeps_reads_and_requires_new_acceptance_for_link(world, freeze, v21):
    freeze(v21 - timedelta(minutes=1))
    user = make_user('rollout392', roles=('owner',), accept_terms=False)
    api = login(user)
    old = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(old)).status_code == 200
    setup = api.post('/me/mfa/setup').json()
    assert api.post('/me/mfa/confirm', json={'code': pyotp.TOTP(setup['secret']).at(timeutil.now())}).status_code == 200
    with tx() as conn:
        account = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'label': 'Rollout test',
            'status': 'linked', 'account_id': '12345', 'online_id': 'Player_1', 'owner_user_id': user['id'],
            'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc)})
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], world['console']['id']))
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s', (account['id'], world['console']['id']))
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled','true') on conflict(key) do update set value='true'")
    freeze(v21)
    # O aceite é anterior ao vigente; consultas continuam disponíveis sem gravar reaceite.
    with tx() as conn:
        assert one(conn, "select 1 from policy_acceptances where user_id=%s and policy_id=%s and context='owner_enrollment'", (user['id'], old['id']))
    assert api.get('/owner/consoles').status_code == 200
    assert api.get('/owner/settlements').status_code == 200
    with tx() as conn:
        assert one(conn, 'select count(*) n from policy_acceptances where user_id=%s', (user['id'],))['n'] == 1
    path = f"/owner/psn-accounts/{account['id']}/app-link/start"
    body = {'password': user['password'], 'action': 'link', 'version': ps_app_link.VERSION}
    assert api.post(path, json=body).json()['code'] == 'owner_terms_outdated'
    terms = api.get('/owner/terms').json()
    assert terms['version'] == '2.1'
    assert api.post('/owner/terms/accept', json=enrollment_payload(terms)).status_code == 200
    # A versão 2.1 tem vigência lógica, mesmo sem is_current no documento histórico.
    result = api.post(path, json=body)
    assert result.status_code == 200, result.text
