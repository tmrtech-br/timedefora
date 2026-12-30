from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from contextlib import contextmanager

import pytest

from app.gamebridge.contract import AdapterResult
from app.services import preparation


@pytest.mark.parametrize('evidence', [{}, {'guest_seat_state': 'lost'}, {'guest_seat_state': True}])
def test_paid_multiplayer_never_starts_without_confirmed_guest(monkeypatch, evidence):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(preparation.agent_capacity, 'for_console', lambda *args: None)
    monkeypatch.setattr(preparation, 'console_ref', lambda *args: SimpleNamespace(settings={}))
    monkeypatch.setattr(preparation, 'deadline', lambda *args: now + timedelta(minutes=3))
    clock = Mock()
    monkeypatch.setattr(preparation, '_start_clock', clock)
    result = AdapterResult(True, False, data=evidence)
    assert preparation._finish(Mock(), {'console_id': 'console', 'player_count': 2}, {'id': 'p'},
                               SimpleNamespace(simulated=False), result, None, now) == 'pending'
    clock.assert_not_called()


def test_prepared_guest_result_discarded_when_identity_changes(monkeypatch):
    from app.services import multiplayer
    original = {'console_id': 'console', 'game_id': 'g', 'starts_at': 'start', 'player_count': 2}
    reservation = {**original, 'status': 'confirmed'}
    prep = {'id': 'p', 'attempts': 1, 'status': 'pending'}
    conn = Mock()
    def execute(sql, *args):
        row = reservation if 'select * from reservations' in sql else prep if 'select * from console_preparations' in sql else None
        return SimpleNamespace(fetchone=lambda: row)
    conn.execute.side_effect = execute
    @contextmanager
    def tx():
        yield conn
    monkeypatch.setattr(preparation, 'tx', tx)
    monkeypatch.setattr(preparation.maintenance, 'lock', Mock())
    monkeypatch.setattr(preparation.agent_audit, 'record', Mock())
    monkeypatch.setattr(multiplayer, 'prepare_guest_context', lambda *args: {'player_count': 2, 'guest_account_id': '456'})
    finish = Mock()
    monkeypatch.setattr(preparation, '_finish', finish)
    old = {'player_count': 2, 'guest_account_id': '123'}
    assert preparation._persist_attempt('r', original, None, None, ('p', 1), None, None, old) == 'discarded'
    finish.assert_not_called()
