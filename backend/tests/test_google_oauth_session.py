from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from app.core import security, timeutil
from app.core.db import tx
from app.core.deps import SESSION_COOKIE
from app.core.errors import AppError
from app.services import google_oauth
from conftest import Api, login, make_user


def _mock_google(monkeypatch, *, sub='test-sub', email='google@example.com', on_token=None):
    monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'test')
    monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'test')
    calls = {'token': 0}

    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    def fake_post(*args, **kwargs):
        calls['token'] += 1
        if on_token:
            on_token()
        return Response({'access_token': 'test'})

    monkeypatch.setattr(google_oauth.httpx, 'post', fake_post)
    monkeypatch.setattr(
        google_oauth.httpx,
        'get',
        lambda *a, **k: Response({'sub': sub, 'email': email, 'email_verified': True, 'name': 'Jogador Google'}),
    )
    return calls


def _session_id_for(api: Api) -> str:
    token = api.c.cookies.get(SESSION_COOKIE)
    assert token
    with tx() as conn:
        row = conn.execute('select id from auth_sessions where token_hash=%s', (security.sha256(token),)).fetchone()
    assert row
    return str(row['id'])


def _start_google(api: Api, intent: str) -> str:
    resp = api.get(f'/auth/google/start?intent={intent}', follow_redirects=False)
    assert resp.status_code == 302, resp.text
    return parse_qs(urlparse(resp.headers['location']).query)['state'][0]


@pytest.mark.parametrize(
    'condition',
    ['active', 'revoked', 'expired', 'other_session', 'legacy', 'missing_session', 'different_session_same_user'],
)
def test_google_link_requires_initiating_session(monkeypatch, condition):
    calls = _mock_google(monkeypatch)
    user = make_user('google_link_session')
    api = login(user)
    session = _session_id_for(api)
    url = google_oauth.start('link', str(user['id']), session)
    state = parse_qs(urlparse(url).query)['state'][0]
    callback_session: str | None = session
    if condition == 'other_session':
        other = make_user('google_link_other')
        other_api = login(other)
        other_id = _session_id_for(other_api)
        with tx() as conn:
            conn.execute('update oauth_states set session_id=%s where state_hash=%s', (other_id, security.sha256(state)))
        callback_session = other_id
    elif condition == 'different_session_same_user':
        second_api = login(user)
        callback_session = _session_id_for(second_api)
    elif condition == 'missing_session':
        callback_session = None
    elif condition in ('revoked', 'expired', 'legacy'):
        with tx() as conn:
            if condition == 'revoked':
                conn.execute('update auth_sessions set revoked_at=%s where id=%s', (timeutil.now(), session))
            elif condition == 'expired':
                conn.execute('update auth_sessions set expires_at=%s where id=%s', (timeutil.now() - timedelta(seconds=1), session))
            elif condition == 'legacy':
                conn.execute('update oauth_states set session_id=null where state_hash=%s', (security.sha256(state),))

    if condition == 'active':
        assert google_oauth.callback('code', state, '127.0.0.1', 'test', callback_session)['redirect'] == '/perfil?google=vinculado'
        assert calls['token'] == 1
    else:
        with pytest.raises(AppError) as exc:
            google_oauth.callback('code', state, '127.0.0.1', 'test', callback_session)
        assert exc.value.code == 'invalid_state'
        assert calls['token'] == 0
    with tx() as conn:
        count = conn.execute("select count(*) n from linked_accounts where user_id=%s and provider='google'", (user['id'],)).fetchone()['n']
    assert count == (1 if condition == 'active' else 0)


def test_google_link_callback_same_browser_succeeds_and_blocks_replay(monkeypatch):
    calls = _mock_google(monkeypatch, sub='google-sub-same', email='same@example.com')
    base = google_oauth.settings.frontend_url.rstrip('/')
    user = make_user('google_same_browser')
    browser_a = login(user)

    state = _start_google(browser_a, 'link')
    cb = browser_a.get(f'/auth/google/callback?code=code-1&state={state}', follow_redirects=False)
    assert cb.status_code == 302
    assert cb.headers['location'] == f'{base}/perfil?google=vinculado'
    assert calls['token'] == 1

    replay = browser_a.get(f'/auth/google/callback?code=code-1&state={state}', follow_redirects=False)
    assert replay.status_code == 302
    assert replay.headers['location'] == f'{base}/entrar?erro=invalid_state'
    assert calls['token'] == 1

    with tx() as conn:
        count = conn.execute("select count(*) n from linked_accounts where user_id=%s and provider='google'", (user['id'],)).fetchone()['n']
    assert count == 1


@pytest.mark.parametrize('other_kind', ['unauthenticated', 'other_user', 'same_user_other_session'])
def test_google_link_callback_different_browser_rejected(monkeypatch, other_kind):
    calls = _mock_google(monkeypatch, sub=f'google-sub-{other_kind}', email=f'{other_kind}@example.com')
    base = google_oauth.settings.frontend_url.rstrip('/')
    user = make_user('google_diff_browser')
    browser_a = login(user)
    state = _start_google(browser_a, 'link')

    if other_kind == 'unauthenticated':
        browser_b = Api()
    elif other_kind == 'other_user':
        other = make_user('google_diff_other')
        browser_b = login(other)
    else:
        browser_b = login(user)

    rejected = browser_b.get(f'/auth/google/callback?code=code-1&state={state}', follow_redirects=False)
    assert rejected.status_code == 302
    assert rejected.headers['location'] == f'{base}/entrar?erro=invalid_state'
    assert calls['token'] == 0
    with tx() as conn:
        count = conn.execute("select count(*) n from linked_accounts where provider='google'").fetchone()['n']
    assert count == 0

    # O navegador iniciador ainda consegue concluir o vínculo legítimo.
    ok = browser_a.get(f'/auth/google/callback?code=code-1&state={state}', follow_redirects=False)
    assert ok.status_code == 302
    assert ok.headers['location'] == f'{base}/perfil?google=vinculado'
    assert calls['token'] == 1
    with tx() as conn:
        count = conn.execute("select count(*) n from linked_accounts where user_id=%s and provider='google'", (user['id'],)).fetchone()['n']
    assert count == 1


@pytest.mark.parametrize('mode', ['logout', 'revoked_db', 'expired_db', 'revoked_midflight', 'expired_midflight'])
def test_google_link_callback_revoked_and_expired_session_rejected(monkeypatch, mode):
    base = google_oauth.settings.frontend_url.rstrip('/')
    user = make_user('google_revoked_exp')
    browser_a = login(user)
    session_id = _session_id_for(browser_a)

    def mutate_session():
        with tx() as conn:
            if mode.startswith('revoked'):
                conn.execute('update auth_sessions set revoked_at=%s where id=%s', (timeutil.now(), session_id))
            else:
                conn.execute('update auth_sessions set expires_at=%s where id=%s', (timeutil.now() - timedelta(seconds=1), session_id))

    calls = _mock_google(
        monkeypatch,
        sub=f'google-sub-{mode}',
        email=f'{mode}@example.com',
        on_token=mutate_session if mode.endswith('_midflight') else None,
    )
    state = _start_google(browser_a, 'link')

    if mode == 'logout':
        out = browser_a.post('/auth/logout')
        assert out.status_code == 200
    elif mode in ('revoked_db', 'expired_db'):
        mutate_session()

    cb = browser_a.get(f'/auth/google/callback?code=code-1&state={state}', follow_redirects=False)
    assert cb.status_code == 302
    assert cb.headers['location'] == f'{base}/entrar?erro=invalid_state'
    if not mode.endswith('_midflight'):
        assert calls['token'] == 0
    with tx() as conn:
        count = conn.execute("select count(*) n from linked_accounts where user_id=%s and provider='google'", (user['id'],)).fetchone()['n']
    assert count == 0


def test_google_login_callback_works_without_session_cookie(monkeypatch):
    _mock_google(monkeypatch, sub='google-login-sub', email='login-google@example.com')
    base = google_oauth.settings.frontend_url.rstrip('/')

    anon = Api()
    state_new = _start_google(anon, 'login')
    cb_new = anon.get(f'/auth/google/callback?code=login-1&state={state_new}', follow_redirects=False)
    assert cb_new.status_code == 302
    assert cb_new.headers['location'] == f'{base}/aceite-termos'
    set_cookies = cb_new.headers.get_list('set-cookie')
    session_hdr = next(c for c in set_cookies if c.startswith(f'{SESSION_COOKIE}='))
    assert 'httponly' in session_hdr.lower()
    assert 'samesite=lax' in session_hdr.lower()

    anon2 = Api()
    state_existing = _start_google(anon2, 'login')
    cb_existing = anon2.get(f'/auth/google/callback?code=login-2&state={state_existing}', follow_redirects=False)
    assert cb_existing.status_code == 302
    assert cb_existing.headers['location'] == f'{base}/'
    assert cb_existing.cookies.get(SESSION_COOKIE)


@pytest.mark.parametrize('migration_applied', [False, True])
def test_google_start_compatible_with_migration(monkeypatch, migration_applied):
    from contextlib import contextmanager

    monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'test')
    monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'test')
    inserted = []

    class Connection:
        def execute(self, query):
            assert 'pg_attribute' in query
            return self

        def fetchone(self):
            return {'exists': 1} if migration_applied else None

    @contextmanager
    def fake_tx(**kwargs):
        yield Connection()

    def fake_insert(conn, table, values):
        assert table == 'oauth_states'
        assert migration_applied or 'session_id' not in values
        inserted.append(values)

    monkeypatch.setattr(google_oauth, 'tx', fake_tx)
    monkeypatch.setattr(google_oauth, 'insert', fake_insert)
    assert 'state=' in google_oauth.start('login', None)
    assert 'session_id' not in inserted[-1]
    if migration_applied:
        assert 'state=' in google_oauth.start('link', 'user', 'session')
        assert inserted[-1]['session_id'] == 'session'
    else:
        with pytest.raises(AppError) as exc:
            google_oauth.start('link', 'user', 'session')
        assert exc.value.code == 'google_link_unavailable'
        assert len(inserted) == 1
