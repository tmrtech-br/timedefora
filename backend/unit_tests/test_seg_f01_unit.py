"""Regressões isoladas: nenhum pool ou serviço externo é usado."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import timeutil
from app.core.context import actor_ip_var
from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import me
from app.services import auth


def principal(**kw):
    values = dict(user_id='staff', session_id='sid', username='staff', full_name='Equipe',
                  email='staff@example.invalid', status='active', email_verified=True,
                  roles={'admin'}, mfa_enabled=True, mfa_verified=True)
    return Principal(**(values | kw))


@pytest.fixture
def mfa_db(monkeypatch):
    class Conn:
        def __init__(self):
            self.buckets = {}
            self.row = None
            self.session = dict(mfa_verified_at=timeutil.now(), created_at=timeutil.now())
            self.audit = []
            self.checks = 0
            self.valid = False
            self.recovery = False
        def execute(self, sql, args=()):
            self.row = None
            if sql.startswith('insert into rate_limit_buckets'):
                self.buckets.setdefault(args[0], dict(hits=0, window_started_at=args[1]))
            elif 'from rate_limit_buckets' in sql:
                self.row = self.buckets[args[0]]
            elif sql.startswith('update rate_limit_buckets'):
                self.buckets[args[2]].update(hits=args[0], window_started_at=args[1])
            elif 'from auth_sessions' in sql:
                self.row = self.session
            elif 'from mfa_factors' in sql:
                self.row = dict(id='factor', last_used_step=None)
            elif 'from mfa_recovery_codes' in sql:
                self.row = {'id': 'recovery'} if self.recovery else None
            return self
        def fetchone(self):
            return self.row
    db = Conn()
    @contextmanager
    def tx(**kw):
        yield db
    monkeypatch.setattr(auth, 'tx', tx)
    monkeypatch.setattr(auth.security, 'rate_limit', lambda *a: None)
    monkeypatch.setattr(auth, 'insert', lambda *a: {})
    monkeypatch.setattr(auth, 'audit_event', lambda conn, action, *a, **kw: db.audit.append(action))
    def check(*a):
        db.checks += 1
        return db.valid
    monkeypatch.setattr(auth, '_check_totp', check)
    token = actor_ip_var.set('192.0.2.1')
    yield db
    actor_ip_var.reset(token)


@pytest.fixture(autouse=True)
def clock():
    timeutil.set_now(datetime(2026, 12, 1, tzinfo=timezone.utc))
    yield
    timeutil.set_now(None)


def attempt(route, p=None):
    p = p or principal()
    if route == 'confirm':
        return me.mfa_confirm(me.CodeIn(code='000000'), p)
    if route == 'disable':
        return me.mfa_disable(me.CodeIn(code='000000'), p)
    return auth.mfa_verify_session(p.user_id, p.session_id, '000000')


@pytest.mark.parametrize('fifth', ['confirm', 'verify', 'disable'])
def test_f01_shared_fifth_failure_and_expiry(mfa_db, fifth):
    for route in ['confirm', 'verify', 'disable', 'verify']:
        with pytest.raises(AppError) as exc:
            attempt(route)
        assert exc.value.code == 'invalid_code'
    with pytest.raises(AppError) as exc:
        attempt(fifth)
    assert exc.value.code == 'mfa_locked'
    assert exc.value.extra['retry_after'] == 900
    assert mfa_db.checks == 5  # TOTP + recuperação são uma única tentativa.
    for route in ['confirm', 'verify', 'disable']:
        with pytest.raises(AppError) as exc:
            attempt(route)
        assert exc.value.code == 'mfa_locked'
    assert mfa_db.checks == 5
    timeutil.set_now(timeutil.now() + timedelta(minutes=15))
    with pytest.raises(AppError) as exc:
        attempt('verify')
    assert exc.value.code == 'invalid_code'
    assert 'mfa.verification_failed' in mfa_db.audit


@pytest.mark.parametrize('verified,age,allowed', [(False, 0, False), (True, 601, False),
                                                   (True, 600, True), (True, 0, True)])
def test_f01_disable_requires_mfa_and_recent_session(mfa_db, verified, age, allowed):
    mfa_db.valid = True
    mfa_db.session.update(mfa_verified_at=timeutil.now() if verified else None,
                          created_at=timeutil.now() - timedelta(seconds=age))
    if allowed:
        attempt('disable', principal(mfa_verified=verified))
        assert 'mfa.disabled' in mfa_db.audit
    else:
        with pytest.raises(AppError) as exc:
            attempt('disable', principal(mfa_verified=verified))
        assert exc.value.code in ('mfa_required', 'recent_login_required')
        assert mfa_db.checks == 0


@pytest.mark.parametrize('rotation', ['user', 'ip'])
def test_mfa_limit_is_per_user_even_when_ip_is_shared(mfa_db, rotation):
    for _ in range(5):
        with pytest.raises(AppError): attempt('verify')
    token = actor_ip_var.set('192.0.2.2' if rotation == 'ip' else '192.0.2.1')
    try:
        p = principal(user_id='other' if rotation == 'user' else 'staff')
        with pytest.raises(AppError) as exc: attempt('verify', p)
        assert exc.value.code == ('invalid_code' if rotation == 'user' else 'mfa_locked')
        assert mfa_db.checks == (6 if rotation == 'user' else 5)
    finally:
        actor_ip_var.reset(token)
