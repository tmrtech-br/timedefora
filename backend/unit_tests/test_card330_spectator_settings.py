"""Card 330: validação de spectator_console_ids e teto 1..50 para spectator_max_per_console."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import admin
from app.services import spectator_authority
from app.services.spectators import Denied, SpectatorRegistry
from consoleagent.spectators import SpectatorHub


def _superadmin() -> Principal:
    return Principal(
        user_id=str(uuid4()),
        session_id=str(uuid4()),
        username='superadmin',
        full_name='Super Admin',
        email='super@teste.local',
        status='active',
        email_verified=True,
        roles={'superadmin'},
        mfa_enabled=True,
        mfa_verified=True,
    )


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeSettingsConn:
    def __init__(self, ps5_ids: set[str], initial_allowlist=None, deleted_ids: set[str] | None = None):
        self.ps5_ids = ps5_ids
        self.deleted_ids = deleted_ids or set()
        self.saved = {'spectator_console_ids': list(initial_allowlist or [])}
        self.audit_calls = []

    def execute(self, sql: str, params=()):
        if 'from consoles c join platforms p' in sql:
            assert 'c.deleted_at is null' in sql
            requested = set(params[0]) if params else set()
            return _FakeCursor([
                {'id': cid} for cid in requested
                if cid in self.ps5_ids and cid not in self.deleted_ids
            ])
        if 'insert into global_settings' in sql:
            key, jsonb_val, _ = params
            self.saved[key] = jsonb_val.obj
            return _FakeCursor([])
        if 'insert into audit_logs' in sql:
            self.audit_calls.append(params)
            return _FakeCursor([])
        return _FakeCursor([])


def test_put_setting_replaces_legacy_ps4_id_and_normalizes_ps5_list(monkeypatch):
    ps4_id = str(uuid4())
    ps5_id = str(uuid4())
    deleted_ps5_id = str(uuid4())
    conn = _FakeSettingsConn({ps5_id, deleted_ps5_id}, initial_allowlist=[ps4_id], deleted_ids={deleted_ps5_id})

    @contextmanager
    def fake_tx():
        yield conn

    monkeypatch.setattr(admin, 'tx', fake_tx)
    monkeypatch.setattr('app.services.owner_terms.lock', lambda *a, **k: None)
    monkeypatch.setattr('app.services.owner_terms.validate_setting', lambda *a, **k: None)

    res = admin.put_setting(
        'spectator_console_ids',
        admin.SettingIn(value=[ps5_id.upper(), ps5_id], reason='Substitui PS4 por PS5'),
        _superadmin(),
    )
    assert res == {'ok': True}
    assert conn.saved['spectator_console_ids'] == [ps5_id]

    for rejected_id in (ps4_id, deleted_ps5_id):
        with pytest.raises(AppError) as exc:
            admin.put_setting(
                'spectator_console_ids',
                admin.SettingIn(value=[rejected_id], reason='Console invalido ou deletado'),
                _superadmin(),
            )
        assert exc.value.status == 422


def test_put_setting_spectator_max_per_console_accepts_1_to_50(monkeypatch):
    conn = _FakeSettingsConn(set())

    @contextmanager
    def fake_tx():
        yield conn

    monkeypatch.setattr(admin, 'tx', fake_tx)
    monkeypatch.setattr('app.services.owner_terms.lock', lambda *a, **k: None)
    monkeypatch.setattr('app.services.owner_terms.validate_setting', lambda *a, **k: None)

    for valid in (1, 10, 11, 50):
        res = admin.put_setting(
            'spectator_max_per_console',
            admin.SettingIn(value=valid, reason='Teste teto 50'),
            _superadmin(),
        )
        assert res == {'ok': True}
        assert conn.saved['spectator_max_per_console'] == valid

    for invalid in (0, -1, 51, True, '11', 10.5):
        with pytest.raises(AppError) as exc:
            admin.put_setting(
                'spectator_max_per_console',
                admin.SettingIn(value=invalid, reason='Invalido'),
                _superadmin(),
            )
        assert exc.value.status == 422


def test_spectator_authority_and_hub_support_limit_up_to_50(monkeypatch):
    ps5_id = uuid4()
    dev_id = uuid4()
    sess_id = uuid4()
    res_id = uuid4()
    uid = uuid4()
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)

    class _IssueConn:
        def __init__(self, limit):
            self.limit = limit

        def execute(self, sql: str, params=()):
            if 'select * from spectator_attempts' in sql:
                return _FakeCursor([{'id': params[0], 'user_id': uid, 'reservation_id': res_id, 'cancelled': False}])
            if 'select count(*) n from spectator_grants' in sql:
                return _FakeCursor([{'n': 10}])
            if 'select 1 from spectator_grants' in sql:
                return _FakeCursor([])
            if 'insert into spectator_grants' in sql:
                return _FakeCursor([{'id': params[0]}])
            return _FakeCursor([])

    monkeypatch.setattr(
        spectator_authority,
        'eligible',
        lambda conn, u, r, lock=False: (
            {
                'reservation_id': res_id,
                'user_id': u,
                'physical_device_id': dev_id,
                'session_id': sess_id,
                'console_id': ps5_id,
                'media_generation': 1,
                'broadcast_allowed': True,
                'contract_ends_at': now + timedelta(minutes=10),
                'instant': now,
            },
            {'spectator_max_per_console': conn.limit},
        ),
    )

    _, grant11 = spectator_authority.issue(_IssueConn(11), uid, res_id)
    assert grant11['id']
    _, grant50 = spectator_authority.issue(_IssueConn(50), uid, res_id)
    assert grant50['id']

    for invalid_limit in (0, 51, '50'):
        with pytest.raises(Denied):
            spectator_authority.issue(_IssueConn(invalid_limit), uid, res_id)

    assert SpectatorRegistry(cap=50).cap == 50
    with pytest.raises(ValueError):
        SpectatorRegistry(cap=51)
    assert SpectatorHub(cap=50).cap == 50
    with pytest.raises(ValueError):
        SpectatorHub(cap=51)
