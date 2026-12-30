from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core import db
from app.core.errors import AppError
from app.services import consoles, mel0049_gate, operational_leases


class Result:
    def __init__(self, row=None):
        self.row = row
    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, *, accepted_agent='agent', gate_generation=7, gate_lease=12):
        self.accepted_agent = accepted_agent
        self.gate_generation = gate_generation
        self.gate_lease = gate_lease
        self.queries = []
    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        if 'from operational_leases' in sql:
            return Result({'console_id': 'console', 'generation': 12, 'binding': 'binding'}
                          if params[2] == self.accepted_agent else None)
        if 'select physical_device_id from consoles' in sql:
            return Result({'physical_device_id': 'physical'})
        if 'select generation, agent_id, lease_generation' in sql:
            return Result({'generation': self.gate_generation, 'agent_id': 'agent', 'lease_generation': self.gate_lease,
                           'agent_boot_id': 'boot'})
        return Result()


def setup(monkeypatch, conn):
    @contextmanager
    def tx():
        yield conn
    monkeypatch.setattr(db, 'tx', tx)
    monkeypatch.setattr(consoles, 'console_ref', lambda *_: object())
    monkeypatch.setattr(operational_leases, '_context', lambda *_: (None, None, 'binding'))


def payload():
    return {'console_id': 'console', 'lease_generation': 12, 'binding': 'binding',
            'gate_generation': 7, 'operation': 'opened', 'clean': False, 'agent_boot_id': 'boot'}


def test_agent_signal_rejects_other_agent_before_transition(monkeypatch):
    conn = FakeConnection()
    setup(monkeypatch, conn)
    with pytest.raises(AppError) as error:
        mel0049_gate.agent_signal('other', payload())
    assert error.value.code == 'operation_lease_rejected'
    assert not any('multiplayer_session_gates' in sql for sql, _ in conn.queries)


def test_agent_signal_rejects_stale_generation(monkeypatch):
    conn = FakeConnection(gate_generation=8)
    setup(monkeypatch, conn)
    with pytest.raises(AppError) as error:
        mel0049_gate.agent_signal('agent', payload())
    assert error.value.code == 'gate_generation_rejected'
    assert not any('update multiplayer_session_gates' in sql for sql, _ in conn.queries)


def test_agent_signal_passes_bound_generation_to_transition(monkeypatch):
    conn = FakeConnection()
    setup(monkeypatch, conn)
    calls = []
    def transition(conn, console, operation, **kwargs):
        calls.append((console, operation, kwargs))
        return SimpleNamespace(state=mel0049_gate.State.ACTIVE, generation=7)
    monkeypatch.setattr(mel0049_gate, 'transition_locked', transition)
    assert mel0049_gate.agent_signal('agent', payload()) == {'state': 'active', 'generation': 7}
    assert calls == [('console', 'opened', {'generation': 7})]


def test_agent_signal_rejects_different_lease_generation(monkeypatch):
    conn = FakeConnection(gate_lease=11)
    setup(monkeypatch, conn)
    with pytest.raises(AppError) as error:
        mel0049_gate.agent_signal('agent', payload())
    assert error.value.code == 'gate_generation_rejected'
    assert not any('update multiplayer_session_gates' in sql for sql, _ in conn.queries)
