"""Card 440: vínculo Google exige que o navegador do callback corresponda à sessão iniciadora."""
from contextlib import contextmanager
from datetime import timedelta
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core import security, timeutil
from app.core.deps import Principal, SESSION_COOKIE
from app.routers import auth as auth_router
from app.services import google_oauth


class _FakeOAuthEnv:
    def __init__(self, monkeypatch):
        self.now = timeutil.now()
        self.users: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.tokens: dict[str, str] = {}
        self.oauth_states: dict[str, dict] = {}
        self.linked_accounts: list[dict] = []
        self.token_exchange_calls = 0
        self.on_token_exchange = None
        self.google_profile = {'sub': 'google-sub-1', 'email': 'google@example.invalid',
                               'email_verified': True, 'name': 'Jogador Google', 'given_name': 'Jogador'}

        monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'test-client-id')
        monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'test-client-secret')
        monkeypatch.setattr(google_oauth.settings, 'frontend_url', 'http://localhost:3000')
        monkeypatch.setattr(auth_router.settings, 'frontend_url', 'http://localhost:3000')
        monkeypatch.setattr(timeutil, 'now', lambda: self.now)
        monkeypatch.setattr(main, 'load_principal', self.load_principal)
        monkeypatch.setattr(main, '_maintenance_status', lambda: {'state': 'inactive'})
        monkeypatch.setattr(auth_router, 'tx', self.tx)
        monkeypatch.setattr(auth_router, 'require_enabled', lambda conn, key, msg: None)
        monkeypatch.setattr(google_oauth, 'tx', self.tx)
        monkeypatch.setattr(google_oauth, 'insert', self.insert)
        monkeypatch.setattr(google_oauth.deletion_email, 'assert_available', lambda conn, email: None)
        monkeypatch.setattr(google_oauth, 'get_settings', lambda conn: {'signup_enabled': True})
        monkeypatch.setattr(google_oauth.auth, 'create_session', self.create_session)
        monkeypatch.setattr(google_oauth.httpx, 'post', self.fake_post)
        monkeypatch.setattr(google_oauth.httpx, 'get', self.fake_get)

    def add_user(self, email: str, username: str, status: str = 'active') -> dict:
        uid = str(uuid4())
        row = {'id': uid, 'email': email, 'username': username, 'full_name': username,
               'status': status, 'deleted_at': None, 'email_verified_at': self.now}
        self.users[uid] = row
        return row

    def create_session(self, conn, user_id: str, ip: str, ua: str, mfa_verified: bool = False) -> str:
        sid = str(uuid4())
        token = security.new_token()
        self.sessions[sid] = {
            'id': sid, 'user_id': user_id, 'token_hash': security.sha256(token),
            'revoked_at': None, 'expires_at': self.now + timedelta(days=7),
        }
        self.tokens[security.sha256(token)] = sid
        return token

    def add_session(self, user_id: str) -> tuple[str, str]:
        token = self.create_session(None, user_id, '127.0.0.1', 'test')
        sid = self.tokens[security.sha256(token)]
        return sid, token

    def load_principal(self, token: str | None) -> Principal | None:
        if not token:
            return None
        sid = self.tokens.get(security.sha256(token))
        if not sid:
            return None
        sess = self.sessions.get(sid)
        if not sess or sess['revoked_at'] is not None or sess['expires_at'] <= self.now:
            return None
        user = self.users.get(sess['user_id'])
        if not user or user['deleted_at'] is not None or user['status'] in ('suspended', 'deleted'):
            return None
        return Principal(user_id=user['id'], session_id=sid, username=user['username'],
                         full_name=user['full_name'], email=user['email'], status=user['status'],
                         email_verified=user['email_verified_at'] is not None, roles={'client'})

    def insert(self, conn, table: str, values: dict) -> dict:
        row = {'id': str(uuid4()), **values}
        if table == 'oauth_states':
            row.setdefault('used_at', None)
            self.oauth_states[row['state_hash']] = row
        elif table == 'linked_accounts':
            row.setdefault('unlinked_at', None)
            self.linked_accounts.append(row)
        elif table == 'users':
            row.setdefault('deleted_at', None)
            self.users[row['id']] = row
        return row

    @contextmanager
    def tx(self, **kwargs):
        env = self

        class _Result:
            def __init__(self, row):
                self._row = row

            def fetchone(self):
                return self._row

        class _Conn:
            def execute(self, sql: str, params=()):
                q = ' '.join(sql.lower().split())
                if 'from pg_attribute' in q and 'session_id' in q:
                    return _Result({'exists': 1})
                if q.startswith('select * from oauth_states where state_hash=%s'):
                    return _Result(env.oauth_states.get(params[0]))
                if q.startswith('update oauth_states set used_at=%s where id=%s'):
                    for row in env.oauth_states.values():
                        if row['id'] == params[1]:
                            row['used_at'] = params[0]
                    return _Result(None)
                if q.startswith('select 1 from users where id=%s'):
                    user = env.users.get(str(params[0]))
                    ok = user and user['deleted_at'] is None and user['status'] not in ('deleted', 'suspended')
                    return _Result({'ok': 1} if ok else None)
                if q.startswith('select 1 from auth_sessions where id=%s and user_id=%s'):
                    sid, uid, now = params
                    sess = env.sessions.get(str(sid)) if sid else None
                    ok = (sess and str(sess['user_id']) == str(uid)
                          and sess['revoked_at'] is None and sess['expires_at'] > now)
                    return _Result({'ok': 1} if ok else None)
                if 'from linked_accounts l join users u' in q:
                    sub = params[0]
                    for link in env.linked_accounts:
                        if link['provider'] == 'google' and link['provider_subject'] == sub and link['unlinked_at'] is None:
                            user = env.users.get(str(link['user_id']))
                            if user and user['deleted_at'] is None:
                                return _Result({'user_id': link['user_id']})
                    return _Result(None)
                if q.startswith("select 1 from linked_accounts where provider='google'"):
                    found = any(link['provider'] == 'google' and link['provider_subject'] == params[0]
                                and link['unlinked_at'] is None for link in env.linked_accounts)
                    return _Result({'ok': 1} if found else None)
                if q.startswith('select status from users where id=%s'):
                    user = env.users.get(str(params[0]))
                    return _Result({'status': user['status']} if user else None)
                if q.startswith('select 1 from users where lower(email)=%s'):
                    email = params[0]
                    for user in env.users.values():
                        if user['deleted_at'] is None and user['email'].lower() == email:
                            return _Result({'ok': 1})
                    return _Result(None)
                if q.startswith('select 1 from users where lower(username)=lower(%s)'):
                    uname = params[0].lower()
                    for user in env.users.values():
                        if user['username'].lower() == uname:
                            return _Result({'ok': 1})
                    return _Result(None)
                if (q.startswith('insert into role_assignments')
                        or q.startswith('insert into notification_preferences')
                        or q.startswith('update users set last_login_at=')):
                    return _Result(None)
                raise AssertionError(f'SQL não mapeado no stub: {q}')

        yield _Conn()

    def fake_post(self, *args, **kwargs):
        self.token_exchange_calls += 1
        if self.on_token_exchange:
            self.on_token_exchange()

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return {'access_token': 'google-access-token'}

        return _Resp()

    def fake_get(self, *args, **kwargs):
        profile = dict(self.google_profile)

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return profile

        return _Resp()

    def browser(self, session_token: str | None = None) -> TestClient:
        # Sem context manager: não iniciar lifespan, pool ou worker.
        client = TestClient(main.app)
        if session_token:
            client.cookies.set(SESSION_COOKIE, session_token)
        return client


def _start_link(client: TestClient) -> str:
    resp = client.get('/auth/google/start?intent=link', follow_redirects=False)
    assert resp.status_code == 302
    return parse_qs(urlparse(resp.headers['location']).query)['state'][0]


def test_google_link_same_browser_succeeds_and_blocks_replay(monkeypatch):
    env = _FakeOAuthEnv(monkeypatch)
    user = env.add_user('jogador@example.invalid', 'jogador1')
    _, token = env.add_session(user['id'])
    browser_a = env.browser(token)

    state = _start_link(browser_a)
    cb = browser_a.get(f'/auth/google/callback?code=auth-code&state={state}', follow_redirects=False)
    assert cb.status_code == 302
    assert cb.headers['location'] == 'http://localhost:3000/perfil?google=vinculado'
    assert len(env.linked_accounts) == 1
    assert env.linked_accounts[0]['user_id'] == user['id']
    assert env.token_exchange_calls == 1

    replay = browser_a.get(f'/auth/google/callback?code=auth-code&state={state}', follow_redirects=False)
    assert replay.status_code == 302
    assert replay.headers['location'] == 'http://localhost:3000/entrar?erro=invalid_state'
    assert env.token_exchange_calls == 1


@pytest.mark.parametrize('other_kind', ['unauthenticated', 'other_user', 'same_user_other_session'])
def test_google_link_different_browser_is_rejected_without_breaking_initiator(monkeypatch, other_kind):
    env = _FakeOAuthEnv(monkeypatch)
    user = env.add_user('titular@example.invalid', 'titular1')
    _, token_a = env.add_session(user['id'])
    browser_a = env.browser(token_a)
    state = _start_link(browser_a)

    if other_kind == 'unauthenticated':
        browser_b = env.browser()
    elif other_kind == 'other_user':
        other = env.add_user('outro@example.invalid', 'outro1')
        _, token_b = env.add_session(other['id'])
        browser_b = env.browser(token_b)
    else:
        _, token_b = env.add_session(user['id'])
        browser_b = env.browser(token_b)

    rejected = browser_b.get(f'/auth/google/callback?code=auth-code&state={state}', follow_redirects=False)
    assert rejected.status_code == 302
    assert rejected.headers['location'] == 'http://localhost:3000/entrar?erro=invalid_state'
    assert env.linked_accounts == []
    assert env.token_exchange_calls == 0

    # O fluxo legítimo no navegador iniciador não foi consumido pela tentativa externa.
    ok = browser_a.get(f'/auth/google/callback?code=auth-code&state={state}', follow_redirects=False)
    assert ok.status_code == 302
    assert ok.headers['location'] == 'http://localhost:3000/perfil?google=vinculado'
    assert len(env.linked_accounts) == 1
    assert env.linked_accounts[0]['user_id'] == user['id']


@pytest.mark.parametrize('mode', ['revoked_before', 'expired_before', 'revoked_midflight', 'expired_midflight'])
def test_google_link_revoked_or_expired_session_rejected(monkeypatch, mode):
    env = _FakeOAuthEnv(monkeypatch)
    user = env.add_user('sessao@example.invalid', 'sessao1')
    sid, token = env.add_session(user['id'])
    browser_a = env.browser(token)
    state = _start_link(browser_a)

    if mode == 'revoked_before':
        env.sessions[sid]['revoked_at'] = env.now
    elif mode == 'expired_before':
        env.sessions[sid]['expires_at'] = env.now - timedelta(seconds=1)
    elif mode == 'revoked_midflight':
        env.on_token_exchange = lambda: env.sessions[sid].update({'revoked_at': env.now})
    elif mode == 'expired_midflight':
        env.on_token_exchange = lambda: env.sessions[sid].update({'expires_at': env.now - timedelta(seconds=1)})

    cb = browser_a.get(f'/auth/google/callback?code=auth-code&state={state}', follow_redirects=False)
    assert cb.status_code == 302
    assert cb.headers['location'] == 'http://localhost:3000/entrar?erro=invalid_state'
    assert env.linked_accounts == []
    if mode.endswith('_before'):
        assert env.token_exchange_calls == 0


def test_google_login_without_session_cookie_still_works_and_sets_lax_cookies(monkeypatch):
    env = _FakeOAuthEnv(monkeypatch)
    anon = env.browser()

    start_new = anon.get('/auth/google/start?intent=login', follow_redirects=False)
    assert start_new.status_code == 302
    state_new = parse_qs(urlparse(start_new.headers['location']).query)['state'][0]

    cb_new = anon.get(f'/auth/google/callback?code=login-code-1&state={state_new}', follow_redirects=False)
    assert cb_new.status_code == 302
    assert cb_new.headers['location'] == 'http://localhost:3000/aceite-termos'
    set_cookies = cb_new.headers.get_list('set-cookie')
    session_hdr = next(c for c in set_cookies if c.startswith(f'{SESSION_COOKIE}='))
    assert 'httponly' in session_hdr.lower()
    assert 'samesite=lax' in session_hdr.lower()
    assert len(env.linked_accounts) == 1

    anon2 = env.browser()
    start_existing = anon2.get('/auth/google/start?intent=login', follow_redirects=False)
    assert start_existing.status_code == 302
    state_existing = parse_qs(urlparse(start_existing.headers['location']).query)['state'][0]

    cb_existing = anon2.get(f'/auth/google/callback?code=login-code-2&state={state_existing}', follow_redirects=False)
    assert cb_existing.status_code == 302
    assert cb_existing.headers['location'] == 'http://localhost:3000/'
    assert cb_existing.cookies.get(SESSION_COOKIE)
