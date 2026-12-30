from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app.core.errors import AppError
from app.services import owner_payouts
from app.services import legal


@pytest.fixture(autouse=True)
def payout_clock(monkeypatch):
    monkeypatch.setattr(owner_payouts.payout_deadline, 'lock', lambda conn: None)
    monkeypatch.setattr(owner_payouts.payout_deadline, 'delay', lambda conn: timedelta(days=7))


def test_existing_payout_cannot_be_marked_paid_before_delay(monkeypatch):
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    monkeypatch.setattr(owner_payouts.timeutil, 'now', lambda: now)
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [
        {'id': 'p', 'settlement_id': 's', 'status': 'awaiting_manual'}, None,
    ]
    with pytest.raises(AppError) as error:
        owner_payouts.mark_paid(conn, 'p', 'u', None, 'teste')
    assert error.value.code == 'payout_unavailable'
    assert conn.execute.call_args.args[1] == ('s', now - timedelta(hours=24), now - timedelta(days=7))


def test_dispatch_uses_24_hour_cutoff():
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = []
    conn.execute.return_value.fetchone.return_value = None
    from unittest.mock import patch
    with patch.object(owner_payouts, 'cancel_stale'), patch.object(owner_payouts, 'provider'):
        assert owner_payouts.dispatch(conn, now) == 0
    selected = next(call for call in conn.execute.call_args_list if 'select p.* from owner_payouts' in call.args[0])
    assert selected.args[1] == (now, now - timedelta(hours=24), now - timedelta(days=7))


def test_scheduling_uses_24_hour_cutoff():
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = []
    assert owner_payouts.schedule_due(conn, now) == 0
    assert conn.execute.call_args.args[1] == (now - timedelta(hours=24), now - timedelta(days=7))


def test_payout_delay_is_readable_in_legacy_terms():
    assert legal.variables_from_settings({})['{prazo_repasse}'] == '24 horas'
