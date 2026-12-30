from datetime import datetime, timedelta, timezone

from app.services import mel0049_gate as gate
from app.services import operational_leases
from app.core.errors import AppError
from types import SimpleNamespace
from contextlib import contextmanager

import pytest


def test_normal_preparation_allowed_after_clean_close_interval():
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    row = {'state': 'waiting', 'closed_at': now - timedelta(seconds=10),
           'interval_seconds': 10, 'retry_after': None, 'now': now}
    assert gate.normal_open_allowed(row)


def test_sale_remains_visible_after_clean_close_but_not_guest_active():
    sql = gate.sale_guard_sql()
    assert "'waiting'" in sql
    assert "'guest_active'" not in sql


@pytest.mark.parametrize('action', ['input/revoke', 'stream/status', 'preparation/status'])
def test_revocation_and_observation_do_not_create_or_renew_grants(monkeypatch, action):
    calls = []
    monkeypatch.setattr(operational_leases, 'acquire', lambda ref, **kwargs: calls.append(kwargs))
    ref = SimpleNamespace(settings={'central_exclusion_enabled': True}, console_id='console')
    assert operational_leases.for_dispatch(ref, action) is None
    assert calls == [dict(cleanup=False, existing_only=True, renew_existing=False, bypass_gate=True)]


def test_normal_preparation_does_not_bypass_gate(monkeypatch):
    calls = []
    monkeypatch.setattr(operational_leases, 'acquire', lambda ref, **kwargs: calls.append(kwargs))
    ref = SimpleNamespace(settings={'central_exclusion_enabled': True}, console_id='console')
    operational_leases.for_dispatch(ref, 'prepare')
    assert calls == [dict(cleanup=False, existing_only=False, renew_existing=True, bypass_gate=False)]


@pytest.mark.parametrize('state', ['waiting', 'retry_wait'])
def test_existing_live_bound_lease_can_prepare_after_gate_interval(monkeypatch, state):
    now = datetime.now(timezone.utc)
    lease = {'generation': 12, 'console_id': 'c', 'agent_id': 'a', 'binding': 'correct',
             'resources': [], 'expires_at': now + timedelta(seconds=60), 'live': True}
    class Connection:
        def execute(self, *_args):
            return None
    @contextmanager
    def tx():
        yield Connection()
    monkeypatch.setattr(operational_leases, 'tx', tx)
    monkeypatch.setattr(operational_leases, 'get_settings', lambda _: {'ps5_psn_enabled': True})
    monkeypatch.setattr(operational_leases, '_ledger_exists', lambda _: True)
    monkeypatch.setattr(operational_leases, 'one', lambda *_args: lease)
    monkeypatch.setattr(operational_leases, '_context', lambda *_args: ({}, [], 'correct'))
    monkeypatch.setattr(operational_leases, '_bind_diagnostic', lambda _conn, row: row)
    monkeypatch.setattr(operational_leases, '_bind_preparation', lambda *_args: None)
    gate_row = {
        'state': state, 'generation': 5, 'interval_seconds': 10, 'retry_seconds': 30,
        'closed_at': now - timedelta(seconds=11), 'retry_after': now - timedelta(seconds=1), 'now': now}
    monkeypatch.setattr(gate, 'gate_for_operation', lambda *_args: gate_row)
    ref = SimpleNamespace(settings={'central_exclusion_enabled': True}, console_id='c')
    assert operational_leases.acquire(ref)['generation'] == 12
    lease['live'] = False
    with pytest.raises(AppError) as expired:
        operational_leases.acquire(ref)
    assert expired.value.code == 'operation_cleanup_pending'
    lease['live'] = True
    lease['binding'] = 'other'
    with pytest.raises(AppError) as wrong_binding:
        operational_leases.acquire(ref)
    assert wrong_binding.value.code == 'operation_busy'
    lease['binding'] = 'correct'
    gate_row['closed_at'] = now
    gate_row['retry_after'] = now + timedelta(seconds=1)
    with pytest.raises(AppError) as early:
        operational_leases.acquire(ref)
    assert early.value.code == 'operation_cleanup_pending'
