from datetime import datetime, timedelta, timezone

from app.services import mel0049_gate as gate
from app.services import operational_leases
from types import SimpleNamespace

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
