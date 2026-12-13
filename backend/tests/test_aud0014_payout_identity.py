"""AUD-0014: identidade, atomicidade, aviso e isolamento do código de repasse."""
from datetime import timedelta

import pytest

from app.core import timeutil
from app.core.db import one, tx
from app.services import notifications
from conftest import enrollment_payload, last_email, login, make_user


def owner(name='payout_owner', oauth=False):
    user = make_user(name, roles=('client', 'owner'))
    api = login(user)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    assert api.put('/owner/payout-destination', json=payload(current_password=user['password'])).status_code == 200
    if oauth:
        with tx() as conn:
            conn.execute('update users set password_hash=null where id=%s', (user['id'],))
    return api, user


def payload(**extra):
    return {'kind': 'pix', 'pix_key': 'novo@exemplo.com', **extra}


def destination(user):
    with tx() as conn:
        return one(conn, 'select * from owner_payout_destinations where user_id=%s', (user['id'],))


def code(api, user):
    r = api.post('/owner/payout-destination/confirmation')
    assert r.status_code == 200, r.text
    assert 'codigo' not in r.text
    with tx() as conn:
        delivery = one(conn, "select * from notification_deliveries where user_id=%s and event_code='payout_destination_confirmation' order by created_at desc, id desc limit 1", (user['id'],))
    assert delivery and delivery['to_address'] == user['email']
    assert delivery['payload']['codigo'] not in r.text
    return delivery['payload']['codigo']


@pytest.mark.parametrize('password', [None, '', 'errada'])
def test_stolen_password_session_cannot_change(password):
    api, user = owner()
    before = destination(user)
    r = api.put('/owner/payout-destination', json=payload(current_password=password or ''))
    assert r.status_code == 403
    assert destination(user) == before


def test_oauth_without_identity_cannot_change():
    api, user = owner(oauth=True)
    before = destination(user)
    assert api.put('/owner/payout-destination', json=payload()).status_code == 403
    assert destination(user) == before


@pytest.mark.parametrize('failure', ['invalid', 'expired', 'other_user', 'reset_token'])
def test_oauth_rejects_invalid_confirmation(failure):
    api, user = owner(oauth=True)
    token = code(api, user)
    if failure == 'invalid':
        token = 'invalido'
    elif failure == 'expired':
        with tx() as conn:
            conn.execute('update password_reset_tokens set expires_at=%s where user_id=%s', (timeutil.now() - timedelta(seconds=1), user['id']))
    elif failure == 'other_user':
        api2, user2 = owner('other_owner', oauth=True)
        token = code(api2, user2)
    else:
        from app.core import security
        with tx() as conn:
            conn.execute('update password_reset_tokens set token_hash=%s where user_id=%s', (security.sha256(token), user['id']))
    before = destination(user)
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=token)).status_code == 403
    assert destination(user) == before


def test_oauth_code_single_use_and_not_password_reset():
    api, user = owner(oauth=True)
    token = code(api, user)
    r = api.post('/auth/password/reset', json={'token': token, 'password': 'NovaSenhaForte123', 'password_confirm': 'NovaSenhaForte123'})
    assert r.status_code == 400
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=token)).status_code == 200
    before = destination(user)
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=token)).status_code == 403
    assert destination(user) == before


def test_oauth_code_concurrent_requests_only_one_wins():
    from concurrent.futures import ThreadPoolExecutor
    from conftest import Api

    api, user = owner(oauth=True)
    token = code(api, user)
    clients = [Api(), Api()]
    for client in clients:
        client.c.cookies.update(api.c.cookies)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda client: client.put('/owner/payout-destination', json=payload(confirmation_code=token)), clients))
    assert sorted(r.status_code for r in responses) == [200, 403]
    with tx() as conn:
        assert one(conn, "select count(*) n from audit_logs where action='owner.payout_destination_changed' and actor_user_id=%s", (user['id'],))['n'] == 2


def test_oauth_failed_transaction_preserves_code_and_destination(monkeypatch):
    from app.routers import owner as router

    api, user = owner(oauth=True)
    token = code(api, user)
    before = destination(user)
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError('falha simulada de auditoria')
        patch.setattr(router, 'audit_event', fail)
        with pytest.raises(RuntimeError, match='falha simulada'):
            api.put('/owner/payout-destination', json=payload(confirmation_code=token))
    assert destination(user) == before
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=token)).status_code == 200


def test_oauth_resend_invalidates_previous_code():
    api, user = owner(oauth=True)
    previous = code(api, user)
    current = code(api, user)
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=previous)).status_code == 403
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=current)).status_code == 200
    notifications.process_deliveries(limit=100)
    with tx() as conn:
        assert one(conn, "select count(*) n from dev_mailbox where to_address=%s and body_text like %s", (user['email'], '%' + current + '%'))['n'] == 1


def test_oauth_code_bound_to_current_email():
    api, user = owner(oauth=True)
    token = code(api, user)
    with tx() as conn:
        conn.execute('update users set email=%s where id=%s', ('changed@exemplo.com', user['id']))
    before = destination(user)
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=token)).status_code == 403
    assert destination(user) == before


def test_oauth_rate_limit_survives_invalid_attempts():
    api, user = owner(oauth=True)
    token = code(api, user)
    before = destination(user)
    # A gravação inicial já consumiu uma tentativa desta janela.
    for _ in range(4):
        assert api.put('/owner/payout-destination', json=payload(confirmation_code='errado')).status_code == 403
    assert api.put('/owner/payout-destination', json=payload(confirmation_code=token)).status_code == 429
    assert destination(user) == before


def test_oauth_request_rate_limit():
    api, user = owner(oauth=True)
    for _ in range(3):
        assert api.post('/owner/payout-destination/confirmation').status_code == 200
    assert api.post('/owner/payout-destination/confirmation').status_code == 429


def test_password_account_cannot_substitute_email_code():
    api, user = owner()
    before = destination(user)
    assert api.post('/owner/payout-destination/confirmation').status_code == 403
    assert api.put('/owner/payout-destination', json=payload(confirmation_code='12345678')).status_code == 403
    assert destination(user) == before


@pytest.mark.parametrize('oauth', [False, True])
def test_bank_destination_requires_identity(oauth):
    api, user = owner(oauth=oauth)
    bank = {'kind': 'bank', 'bank_code': '001', 'branch': '1234', 'account_number': '987654-1',
            'account_type': 'checking', 'holder_document': '12345678909'}
    before = destination(user)
    assert api.put('/owner/payout-destination', json=bank).status_code == 403
    assert destination(user) == before
    proof = {'confirmation_code': code(api, user)} if oauth else {'current_password': user['password']}
    assert api.put('/owner/payout-destination', json={**bank, **proof}).status_code == 200
    notifications.process_deliveries(limit=100)
    with tx() as conn:
        delivery = one(conn, "select payload from notification_deliveries where user_id=%s and event_code='payout_destination_changed' and payload->>'tipo'='bank'", (user['id'],))
    assert delivery and '987654' not in str(delivery['payload']) and '12345678909' not in str(delivery['payload'])


@pytest.mark.parametrize('key,key_type', [('12345678909', 'phone'), ('dono@exemplo.com', 'cpf'), ('12345678909', 'cnpj'), ('+5511999998888', 'email'), ('550e8400-e29b-41d4-a716-446655440000', 'phone')])
def test_explicit_pix_type_is_enforced(key, key_type):
    api, user = owner()
    before = destination(user)
    assert api.put('/owner/payout-destination', json=payload(pix_key=key, pix_key_type=key_type, current_password=user['password'])).status_code == 422
    assert destination(user) == before


@pytest.mark.parametrize('key', ['11999998888', '11111111111', '12345678900', '11111111111111', '12345678901234', 'x@', '+5510999998888', '+55118888', 'zzzzzzzz-0000-0000-0000-000000000000'])
def test_invalid_pix_preserves_destination(key):
    api, user = owner()
    before = destination(user)
    r = api.put('/owner/payout-destination', json=payload(pix_key=key, current_password=user['password']))
    assert r.status_code == 422
    assert destination(user) == before


@pytest.mark.parametrize('key', ['123.456.789-09', '11.222.333/0001-81', 'dono@exemplo.com', '+55 (11) 99999-8888', '550e8400-e29b-41d4-a716-446655440000'])
def test_valid_pix_password_and_security_email(key):
    api, user = owner()
    assert api.put('/owner/payout-destination', json=payload(pix_key=key, current_password=user['password'])).status_code == 200
    notifications.process_deliveries(limit=100)
    email = last_email(user['email'])
    assert 'repasse' in email['subject'].lower()
    assert key not in email['body_text'] and key not in email['body_html']
    with tx() as conn:
        assert one(conn, "select count(*) n from audit_logs where action='owner.payout_destination_changed' and actor_user_id=%s", (user['id'],))['n'] == 2
        assert one(conn, "select count(*) n from notification_deliveries where user_id=%s and event_code='payout_destination_changed'", (user['id'],))['n'] == 2
