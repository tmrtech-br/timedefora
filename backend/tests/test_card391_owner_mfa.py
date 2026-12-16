"""Login MFA do proprietário via HTTP, persistência e PostgreSQL reais."""
from datetime import timedelta

import pyotp
import pytest

from app.core import timeutil
from app.core.db import tx
from conftest import Api, login, make_user


@pytest.mark.parametrize('roles', [('owner',), ('client', 'owner')])
@pytest.mark.parametrize('revoked', [False, True])
def test_owner_login_mfa_challenge_and_revoked_role(roles, revoked, freeze):
    user = make_user('card391_owner', roles=roles)
    enrollment = login(user)
    setup = enrollment.post('/me/mfa/setup')
    assert setup.status_code == 200, setup.text
    totp = pyotp.TOTP(setup.json()['secret'])
    confirmed = enrollment.post('/me/mfa/confirm', json={'code': totp.at(timeutil.now())})
    assert confirmed.status_code == 200, confirmed.text
    assert enrollment.get('/me').json()['mfa_verified'] is True

    if revoked:
        with tx() as conn:
            conn.execute('''update role_assignments set revoked_at=%s
                where user_id=%s and role_id=(select id from roles where code='owner')''',
                         (timeutil.now(), user['id']))

    # Um novo passo TOTP: o código usado na confirmação não pode ser reutilizado.
    freeze(timeutil.now() + timedelta(seconds=30))
    api = Api()
    response = api.post('/auth/login', json={'email': user['email'], 'password': user['password']})
    assert response.status_code == 200, response.text
    assert response.json()['mfa_required'] is (not revoked)
    profile = api.get('/me')
    assert profile.status_code == 200, profile.text
    assert profile.json()['mfa_enabled'] is True
    assert profile.json()['mfa_verified'] is False
    assert set(profile.json()['roles']) == (set(roles) - {'owner'} if revoked else set(roles))

    verified = api.post('/auth/mfa/verify', json={'code': totp.at(timeutil.now())})
    if revoked:
        assert verified.status_code == 403, verified.text
        assert verified.json()['code'] == 'forbidden'
        assert api.get('/me').json()['mfa_verified'] is False
    else:
        assert verified.status_code == 200, verified.text
        assert verified.json()['ok'] is True
        assert api.get('/me').json()['mfa_verified'] is True
        # A sessão anterior não deve mascarar a verificação de uma nova sessão.
        pending = login(user)
        assert pending.get('/me').json()['mfa_verified'] is False
