from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import sys

import pytest

from app.services import mel0049_gate as g


def test_next_open_requires_interval_and_success():
    t = datetime(2026, 12, 30, tzinfo=timezone.utc)
    active = g.opened(g.begin(g.Gate(), t), 1, t)
    waiting = g.closed(active, active.generation, t, clean=True)
    with pytest.raises(ValueError):
        g.begin(waiting, t + timedelta(seconds=9))
    opening = g.begin(waiting, t + timedelta(seconds=10))
    assert opening.state == g.State.OPENING
    assert g.opened(opening, opening.generation, t + timedelta(seconds=11)).state == g.State.ACTIVE


def test_only_one_retry_and_uncertainty_blocks():
    t = datetime(2026, 12, 30, tzinfo=timezone.utc)
    gate = g.closed(g.opened(g.begin(g.Gate(), t), 1, t), 1, t, clean=True)
    first = g.begin(gate, t + timedelta(seconds=10))
    retry = g.failed(first, first.generation, t + timedelta(seconds=11), clean=True)
    with pytest.raises(ValueError):
        g.begin(retry, t + timedelta(seconds=40))
    second = g.begin(retry, t + timedelta(seconds=41))
    assert g.failed(second, second.generation, t + timedelta(seconds=42), clean=True).state == g.State.BLOCKED
    assert g.failed(first, first.generation, t + timedelta(seconds=11), clean=False).state == g.State.BLOCKED


def test_restart_fences_old_opening_and_active_session():
    t = datetime(2026, 12, 30, tzinfo=timezone.utc)
    opening = g.begin(g.Gate(), t)
    recovered = g.restarted(opening)
    assert recovered.state == g.State.BLOCKED
    with pytest.raises(ValueError):
        g.opened(recovered, opening.generation, t)
    active = g.opened(opening, opening.generation, t)
    assert g.restarted(active).state == g.State.BLOCKED
    with pytest.raises(ValueError):
        g.closed(active, active.generation - 1, t, clean=True)
    assert g.restarted(g.closed(active, active.generation, t, clean=True)).state == g.State.WAITING


def test_operation_state_is_locked_for_physical_device():
    queries = []
    class Connection:
        def execute(self, sql, params=()):
            queries.append((sql, params))
            return SimpleNamespace(fetchone=lambda: {'gate': 'multiplayer_session_gates'}
                                   if 'to_regclass' in sql else {'state': 'blocked'})
    assert g.state_for_operation(Connection(), 'console') == g.State.BLOCKED
    assert 'physical_device_id' in queries[-1][0]
    assert 'for share of g' in queries[-1][0]


@pytest.mark.parametrize(('state', 'prior', 'allowed'), [
    (None, False, True), (g.State.READY, False, True),
    (g.State.BLOCKED, True, False), (g.State.WAITING, True, False),
    (g.State.RETRY_WAIT, True, False), (g.State.OPENING, False, False),
    (g.State.ACTIVE, False, False), (g.State.OPENING, True, True),
    (g.State.ACTIVE, True, True), (g.State.GUEST_ACTIVE, True, True),
    (g.State.GUEST_ACTIVE, False, False),
])
def test_operation_gate_fails_closed(state, prior, allowed):
    assert g.operation_allowed(state, prior) is allowed


def test_recovery_requires_exact_persisted_wait_and_never_allows_blocked():
    t = datetime(2026, 12, 30, tzinfo=timezone.utc)
    row = {'state': 'waiting', 'closed_at': t, 'interval_seconds': 10,
           'retry_after': None, 'now': t + timedelta(seconds=9)}
    assert not g.recovery_allowed(row)
    assert g.recovery_allowed({**row, 'now': t + timedelta(seconds=10)})
    assert not g.recovery_allowed({**row, 'state': 'blocked', 'now': t + timedelta(days=1)})
    retry = {**row, 'state': 'retry_wait', 'retry_after': t + timedelta(seconds=30)}
    assert not g.recovery_allowed(retry)
    assert g.recovery_allowed({**retry, 'now': t + timedelta(seconds=30)})


def test_guest_use_blocks_and_restart_fences_it():
    t = datetime(2026, 12, 30, tzinfo=timezone.utc)
    active = g.opened(g.begin(g.Gate(), t), 1, t)
    guest = g.guest_begin(active, active.generation, t)
    assert guest.state == g.State.GUEST_ACTIVE
    assert g.restarted(guest).state == g.State.BLOCKED
    assert g.closed(guest, guest.generation, t, clean=False).state == g.State.BLOCKED


def test_manual_release_requires_reason_and_audits_atomically(monkeypatch):
    audit = []
    monkeypatch.setitem(sys.modules, 'app.core.db', SimpleNamespace(audit_event=lambda *a, **kw: audit.append((a, kw))))
    monkeypatch.setitem(sys.modules, 'app.core.errors', SimpleNamespace(conflict=lambda *a: RuntimeError(a[0])))
    queries = []
    class Connection:
        def execute(self, sql, params=()):
            queries.append(sql)
            if 'select id from consoles' in sql:
                return SimpleNamespace(fetchall=lambda: [{'id': 'one'}, {'id': 'alias'}])
            if 'update multiplayer_session_gates' in sql:
                return SimpleNamespace(fetchone=lambda: {'generation': 8})
            return SimpleNamespace(fetchone=lambda: None)
    conn = Connection()
    with pytest.raises(ValueError):
        g.manual_release_locked(conn, 'one', 'short')
    assert not queries and not audit
    assert g.manual_release_locked(conn, 'one', 'Conferência manual concluída') == 8
    assert audit[0][0][1] == 'console.multiplayer_gate_released'
    assert audit[0][1]['reason'] == 'Conferência manual concluída'
    assert any('pg_advisory_xact_lock' in query for query in queries)


def test_manual_release_refuses_active_alias(monkeypatch):
    audit = []
    monkeypatch.setitem(sys.modules, 'app.core.db', SimpleNamespace(audit_event=lambda *a, **kw: audit.append(a)))
    monkeypatch.setitem(sys.modules, 'app.core.errors', SimpleNamespace(conflict=lambda *a: RuntimeError(a[0])))
    statements = []
    class Connection:
        def execute(self, sql, params=()):
            statements.append(sql)
            if 'select id from consoles' in sql:
                return SimpleNamespace(fetchall=lambda: [{'id': 'one'}, {'id': 'alias'}])
            if 'from game_sessions' in sql:
                assert params[0] == ['one', 'alias']
                return SimpleNamespace(fetchone=lambda: {'exists': 1})
            return SimpleNamespace(fetchone=lambda: None)
    with pytest.raises(RuntimeError, match='active_session'):
        g.manual_release_locked(Connection(), 'one', 'Conferência manual concluída')
    assert not audit and not any('update multiplayer_session_gates' in sql for sql in statements)


def test_enrollment_starts_blocked_and_is_audited(monkeypatch):
    audit, statements = [], []
    monkeypatch.setitem(sys.modules, 'app.core.db', SimpleNamespace(audit_event=lambda *a, **kw: audit.append((a, kw))))
    monkeypatch.setitem(sys.modules, 'app.core.errors', SimpleNamespace(conflict=lambda *a: RuntimeError(a[0])))
    class Connection:
        def execute(self, sql, params=()):
            statements.append((sql, params))
            if 'select id,physical_device_id' in sql:
                return SimpleNamespace(fetchall=lambda: [{'id': 'one', 'physical_device_id': 'physical'}])
            if 'insert into multiplayer_session_gates' in sql:
                return SimpleNamespace(fetchone=lambda: {'generation': 0})
            return SimpleNamespace(fetchone=lambda: None)
    assert g.enroll_locked(Connection(), 'one', 'Identidade física conferida') == 0
    assert any("values (%s,%s,'blocked')" in sql for sql, _ in statements)
    assert audit[0][0][1] == 'console.multiplayer_gate_enrolled'


def test_enrollment_accepts_owner_on_physical_alias(monkeypatch):
    audit = []
    monkeypatch.setitem(sys.modules, 'app.core.db', SimpleNamespace(audit_event=lambda *a, **kw: audit.append(a)))
    monkeypatch.setitem(sys.modules, 'app.core.errors', SimpleNamespace(conflict=lambda *a: RuntimeError(a[0])))
    class Connection:
        def execute(self, sql, params=()):
            if 'select id,physical_device_id' in sql:
                return SimpleNamespace(fetchall=lambda: [
                    {'id': 'one', 'physical_device_id': 'physical', 'owner_user_id': None},
                    {'id': 'alias', 'physical_device_id': 'physical', 'owner_user_id': 'owner'},
                ])
            if 'insert into multiplayer_session_gates' in sql:
                return SimpleNamespace(fetchone=lambda: {'generation': 0})
            return SimpleNamespace(fetchone=lambda: None)
    assert g.enroll_locked(Connection(), 'one', 'Identidade física conferida') == 0
    assert audit[0][1] == 'console.multiplayer_gate_enrolled'
