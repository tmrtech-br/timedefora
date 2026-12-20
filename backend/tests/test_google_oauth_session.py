from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from app.core import security, timeutil
from app.core.db import tx
from app.core.errors import AppError
from app.services import google_oauth
from conftest import login, make_user


@pytest.mark.parametrize('condition', ['active', 'revoked', 'expired', 'other_session', 'legacy'])
def test_google_link_requires_initiating_session(monkeypatch, condition):
    monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'test')
    monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'test')
    user = make_user('google_link_session')
    api = login(user)
    token = api.cookies.get('lp_session')
    with tx() as conn:
        session = conn.execute('select id from auth_sessions where token_hash=%s', (security.sha256(token),)).fetchone()['id']
    url = google_oauth.start('link', str(user['id']), str(session))
    state = parse_qs(urlparse(url).query)['state'][0]
    with tx() as conn:
        if condition == 'revoked':
            conn.execute('update auth_sessions set revoked_at=%s where id=%s', (timeutil.now(), session))
        elif condition == 'expired':
            conn.execute('update auth_sessions set expires_at=%s where id=%s', (timeutil.now() - timedelta(seconds=1), session))
        elif condition == 'other_session':
            other = make_user('google_link_other')
            other_api = login(other)
            other_token = other_api.cookies.get('lp_session')
            other_id = conn.execute('select id from auth_sessions where token_hash=%s', (security.sha256(other_token),)).fetchone()['id']
            conn.execute('update oauth_states set session_id=%s where state_hash=%s', (other_id, security.sha256(state)))
        elif condition == 'legacy':
            conn.execute('update oauth_states set session_id=null where state_hash=%s', (security.sha256(state),))

    class Response:
        def __init__(self, data): self.data = data
        def raise_for_status(self): pass
        def json(self): return self.data

    monkeypatch.setattr(google_oauth.httpx, 'post', lambda *a, **k: Response({'access_token': 'test'}))
    monkeypatch.setattr(google_oauth.httpx, 'get', lambda *a, **k: Response({'sub': 'test-sub', 'email': 'google@example.com', 'email_verified': True}))
    if condition == 'active':
        assert google_oauth.callback('code', state, '127.0.0.1', 'test')['redirect'] == '/perfil?google=vinculado'
    else:
        with pytest.raises(AppError) as exc:
            google_oauth.callback('code', state, '127.0.0.1', 'test')
        assert exc.value.code == 'invalid_state'
    with tx() as conn:
        count = conn.execute("select count(*) n from linked_accounts where user_id=%s and provider='google'", (user['id'],)).fetchone()['n']
    assert count == (1 if condition == 'active' else 0)
