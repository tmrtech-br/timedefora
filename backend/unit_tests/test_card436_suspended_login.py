"""Card 436: login em conta suspensa só informa suspensão após validar a senha."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from threading import Barrier, Lock
from types import SimpleNamespace

import pytest

from app.core import security, timeutil
from app.core.errors import AppError
from app.services import auth


class _FakeUsersStore:
    """Simula a tabela users com bloqueio por linha (SELECT ... FOR UPDATE)."""

    def __init__(self, rows: dict[str, dict]):
        self.rows = {k: dict(v) for k, v in rows.items()}
        self._lock = Lock()
        self.for_update_calls = 0
        self.sessions_created: list[str] = []

    def _find_by_email(self, email: str) -> dict | None:
        for row in self.rows.values():
            if row['email'].lower() == email.lower() and row.get('deleted_at') is None:
                return dict(row)
        return None

    def _find_by_id(self, user_id: str) -> dict | None:
        row = self.rows.get(user_id)
        if not row or row.get('deleted_at') is not None:
            return None
        return dict(row)

    def _make_conn(self, locked: bool):
        store = self

        class _Conn:
            def execute(self, sql: str, params=()):
                norm = ' '.join(sql.lower().split())
                if norm.startswith('select * from users where lower(email)=%s'):
                    return SimpleNamespace(fetchone=lambda: store._find_by_email(params[0]))
                if norm.startswith('select * from users where id=%s') and 'for update' in norm:
                    assert locked, 'SELECT ... FOR UPDATE precisa rodar dentro de tx()'
                    store.for_update_calls += 1
                    return SimpleNamespace(fetchone=lambda: store._find_by_id(params[0]))
                if norm.startswith('update users set failed_login_count=case'):
                    assert locked
                    max_fails, max_fails_2, lock_until, uid = params
                    assert max_fails == max_fails_2 == auth.MAX_FAILED_LOGINS
                    row = store.rows[uid]
                    nxt = row['failed_login_count'] + 1
                    if nxt >= max_fails:
                        row['failed_login_count'] = 0
                        row['locked_until'] = lock_until
                    else:
                        row['failed_login_count'] = nxt
                        row['locked_until'] = None
                    return SimpleNamespace(fetchone=lambda: None)
                if norm.startswith('update users set failed_login_count=0, locked_until=null, last_login_at=%s'):
                    assert locked
                    last_login_at, uid = params
                    row = store.rows[uid]
                    row['failed_login_count'] = 0
                    row['locked_until'] = None
                    row['last_login_at'] = last_login_at
                    return SimpleNamespace(fetchone=lambda: None)
                if 'from mfa_factors' in norm:
                    return SimpleNamespace(fetchone=lambda: None)
                if 'from auth_sessions' in norm:
                    return SimpleNamespace(fetchone=lambda: {'exists': True})
                raise AssertionError(f'SQL inesperado no teste: {sql}')

        return _Conn()

    @contextmanager
    def connection(self):
        yield self._make_conn(locked=False)

    @contextmanager
    def tx(self, actor_id: str | None = None):
        with self._lock:
            yield self._make_conn(locked=True)


def _setup_store(monkeypatch, users: dict[str, dict]):
    store = _FakeUsersStore(users)
    monkeypatch.setattr(auth, 'get_pool', lambda: SimpleNamespace(connection=store.connection))
    monkeypatch.setattr(auth, 'tx', store.tx)
    monkeypatch.setattr(auth.security, 'rate_limit', lambda *args: None)

    def fake_create_session(conn, user_id, ip, ua, mfa_verified=False):
        store.sessions_created.append(user_id)
        return f'tok-{user_id}'

    monkeypatch.setattr(auth, 'create_session', fake_create_session)
    return store


def _user_row(uid: str, email: str, password: str, status: str = 'active') -> dict:
    return {
        'id': uid,
        'email': email,
        'password_hash': security.hash_password(password),
        'status': status,
        'deleted_at': None,
        'failed_login_count': 0,
        'locked_until': None,
        'last_login_at': None,
        'email_verified_at': datetime(2026, 12, 1, 10, 0, tzinfo=timeutil.TZ),
    }


def _login_error(email: str, password: str) -> AppError:
    with pytest.raises(AppError) as exc:
        auth.login(email, password, '127.0.0.1', 'pytest')
    return exc.value


def test_senha_errada_em_conta_suspensa_normal_e_inexistente_responde_igual(monkeypatch):
    normal = _user_row('u-normal', 'normal@teste.com', 'SenhaValida2026', status='active')
    suspended = _user_row('u-susp', 'suspensa@teste.com', 'SenhaSuspensa2026', status='suspended')
    store = _setup_store(monkeypatch, {normal['id']: normal, suspended['id']: suspended})

    verify_calls: list[str | None] = []
    real_verify = security.verify_password

    def spy_verify(pw_hash, pw):
        verify_calls.append(pw_hash)
        return real_verify(pw_hash, pw)

    monkeypatch.setattr(security, 'verify_password', spy_verify)

    err_missing = _login_error('inexistente@teste.com', 'SenhaErrada2026')
    err_normal = _login_error('normal@teste.com', 'SenhaErrada2026')
    err_suspended = _login_error('suspensa@teste.com', 'SenhaErrada2026')

    for err in (err_missing, err_normal, err_suspended):
        assert (err.status, err.code, err.message, err.extra) == (
            401,
            'invalid_credentials',
            'E-mail ou senha incorretos.',
            {},
        )

    assert verify_calls == [None, normal['password_hash'], suspended['password_hash']]
    assert store.rows['u-normal']['failed_login_count'] == 1
    assert store.rows['u-susp']['failed_login_count'] == 1
    assert store.sessions_created == []
    assert store.for_update_calls == 2


def test_senha_correta_em_conta_suspensa_normal_e_inexistente(monkeypatch):
    normal = _user_row('u-normal', 'normal@teste.com', 'SenhaValida2026', status='active')
    normal['failed_login_count'] = 3
    suspended = _user_row('u-susp', 'suspensa@teste.com', 'SenhaSuspensa2026', status='suspended')
    suspended['failed_login_count'] = 2
    store = _setup_store(monkeypatch, {normal['id']: normal, suspended['id']: suspended})

    err_missing = _login_error('inexistente@teste.com', 'QualquerSenha2026')
    assert (err_missing.status, err_missing.code) == (401, 'invalid_credentials')

    err_suspended = _login_error('suspensa@teste.com', 'SenhaSuspensa2026')
    assert (err_suspended.status, err_suspended.code, err_suspended.message) == (
        403,
        'account_suspended',
        'Conta suspensa. Entre em contato com o suporte.',
    )
    assert store.rows['u-susp']['failed_login_count'] == 2
    assert store.rows['u-susp']['last_login_at'] is None
    assert store.sessions_created == []

    user, token, mfa = auth.login('normal@teste.com', 'SenhaValida2026', '127.0.0.1', 'pytest')
    assert user['id'] == 'u-normal'
    assert token == 'tok-u-normal'
    assert mfa is False
    assert store.rows['u-normal']['failed_login_count'] == 0
    assert store.rows['u-normal']['locked_until'] is None
    assert store.sessions_created == ['u-normal']


def test_conta_suspensa_preserva_contador_e_bloqueio_temporario(monkeypatch):
    base_now = datetime(2026, 12, 20, 10, 0, tzinfo=timeutil.TZ)
    timeutil.set_now(base_now)
    try:
        suspended = _user_row('u-susp', 'suspensa@teste.com', 'SenhaSuspensa2026', status='suspended')
        store = _setup_store(monkeypatch, {suspended['id']: suspended})

        for attempt in range(1, auth.MAX_FAILED_LOGINS + 1):
            err = _login_error('suspensa@teste.com', 'SenhaErrada2026')
            assert (err.status, err.code) == (401, 'invalid_credentials')
            if attempt < auth.MAX_FAILED_LOGINS:
                assert store.rows['u-susp']['failed_login_count'] == attempt
                assert store.rows['u-susp']['locked_until'] is None
            else:
                assert store.rows['u-susp']['failed_login_count'] == 0
                assert store.rows['u-susp']['locked_until'] == base_now + auth.LOCK_TIME

        # Enquanto bloqueada, nem a senha correta revela suspensão.
        locked_err = _login_error('suspensa@teste.com', 'SenhaSuspensa2026')
        assert (locked_err.status, locked_err.code) == (429, 'account_locked')

        # Após expirar o bloqueio, senha errada volta a 401 e senha certa informa suspensão.
        timeutil.set_now(base_now + auth.LOCK_TIME + timedelta(seconds=1))
        after_wrong = _login_error('suspensa@teste.com', 'SenhaErrada2026')
        assert (after_wrong.status, after_wrong.code) == (401, 'invalid_credentials')
        assert store.rows['u-susp']['failed_login_count'] == 1
        assert store.rows['u-susp']['locked_until'] is None

        after_right = _login_error('suspensa@teste.com', 'SenhaSuspensa2026')
        assert (after_right.status, after_right.code) == (403, 'account_suspended')
        assert store.sessions_created == []
    finally:
        timeutil.set_now(None)


def test_conta_suspensa_preserva_serializacao_pr561(monkeypatch):
    suspended = _user_row('u-susp', 'suspensa@teste.com', 'SenhaSuspensa2026', status='suspended')
    store = _setup_store(monkeypatch, {suspended['id']: suspended})

    barrier = Barrier(2, timeout=10)
    real_verify = security.verify_password

    def synchronized_verify(pw_hash, pw):
        result = real_verify(pw_hash, pw)
        barrier.wait()
        return result

    monkeypatch.setattr(security, 'verify_password', synchronized_verify)

    def attempt():
        err = _login_error('suspensa@teste.com', 'SenhaErrada2026')
        return err.status, err.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: attempt(), range(2)))

    assert results == [(401, 'invalid_credentials'), (401, 'invalid_credentials')]
    assert store.rows['u-susp']['failed_login_count'] == 2
    assert store.for_update_calls == 2
    assert store.sessions_created == []


def test_conta_suspensa_revalida_hash_alterado_antes_do_lock(monkeypatch):
    suspended = _user_row('u-susp', 'suspensa@teste.com', 'SenhaAntiga2026', status='suspended')
    store = _setup_store(monkeypatch, {suspended['id']: suspended})

    real_verify = security.verify_password
    calls = 0

    def swap_hash_on_first_verify(pw_hash, pw):
        nonlocal calls
        result = real_verify(pw_hash, pw)
        calls += 1
        if calls == 1:
            store.rows['u-susp']['password_hash'] = security.hash_password('SenhaNova2026')
        return result

    monkeypatch.setattr(security, 'verify_password', swap_hash_on_first_verify)

    err = _login_error('suspensa@teste.com', 'SenhaAntiga2026')
    assert (err.status, err.code) == (401, 'invalid_credentials')
    assert calls == 2
    assert store.rows['u-susp']['failed_login_count'] == 1
    assert store.sessions_created == []


def test_http_login_conta_suspensa_normal_e_inexistente(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main

    normal = _user_row('u-normal', 'normal@teste.com', 'SenhaValida2026', status='active')
    suspended = _user_row('u-susp', 'suspensa@teste.com', 'SenhaSuspensa2026', status='suspended')
    store = _setup_store(monkeypatch, {normal['id']: normal, suspended['id']: suspended})

    client = TestClient(main.app)
    r_missing = client.post('/auth/login', json={'email': 'inexistente@teste.com', 'password': 'errada'})
    r_normal_wrong = client.post('/auth/login', json={'email': 'normal@teste.com', 'password': 'errada'})
    r_susp_wrong = client.post('/auth/login', json={'email': 'suspensa@teste.com', 'password': 'errada'})

    expected_invalid = {'detail': 'E-mail ou senha incorretos.', 'code': 'invalid_credentials'}
    for resp in (r_missing, r_normal_wrong, r_susp_wrong):
        assert resp.status_code == 401
        assert resp.json() == expected_invalid
        assert 'set-cookie' not in resp.headers

    r_susp_right = client.post('/auth/login', json={'email': 'suspensa@teste.com', 'password': 'SenhaSuspensa2026'})
    assert r_susp_right.status_code == 403
    assert r_susp_right.json() == {
        'detail': 'Conta suspensa. Entre em contato com o suporte.',
        'code': 'account_suspended',
    }
    assert 'set-cookie' not in r_susp_right.headers
    assert store.sessions_created == []

    r_normal_right = client.post('/auth/login', json={'email': 'normal@teste.com', 'password': 'SenhaValida2026'})
    assert r_normal_right.status_code == 200
    assert r_normal_right.json() == {'mfa_required': False, 'email_verified': True}
    assert 'set-cookie' in r_normal_right.headers
    assert store.sessions_created == ['u-normal']
