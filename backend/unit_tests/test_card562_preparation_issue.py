from app.services import preparation
from app.gamebridge.contract import AdapterError
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from contextlib import contextmanager


def test_issue_only_for_known_pending_failures():
    assert preparation.public_issue('pending', 'O console demorou para responder (pode estar reconectando).') == 'O console não respondeu. Vamos tentar novamente.'
    assert preparation.public_issue('pending', 'Não foi possível falar com o computador que controla o console.') == 'Não foi possível conectar ao serviço que controla o console. Vamos tentar novamente.'
    assert preparation.public_issue('pending', preparation.CONSOLE_BUSY_MESSAGE) == 'O console está ocupado. Vamos tentar novamente.'
    assert preparation.public_issue('pending', 'O console pode estar ocupado ou houve uma falha de conexão.') == 'O console não respondeu ou está ocupado. Vamos tentar novamente.'
    assert preparation.public_issue('pending', 'Conectando ao console pelo Remote Play') is None
    assert preparation.public_issue('ready', 'O console demorou para responder') is None
    assert preparation.public_issue('failed', 'O console demorou para responder') is None


def test_issue_does_not_expose_internal_error_details():
    issue = preparation.public_issue('pending', 'O console demorou para responder. token=segredo')
    assert 'segredo' not in issue


def test_retryable_agent_failure_stays_pending_on_repetition(monkeypatch):
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    monkeypatch.setattr(preparation.agent_capacity, 'for_console', lambda *a: None)
    monkeypatch.setattr(preparation, 'console_ref', lambda *a: SimpleNamespace(settings={}))
    monkeypatch.setattr(preparation, 'deadline', lambda *a: now + timedelta(minutes=3))
    fail = Mock()
    monkeypatch.setattr(preparation, '_fail', fail)
    conn = Mock()
    error = AdapterError('agent_unreachable', 'O console demorou para responder (pode estar reconectando).')
    for _ in range(2):
        assert preparation._finish(conn, {'console_id': 'c'}, {'id': 'p'}, SimpleNamespace(simulated=False), None, error, now) == 'pending'
    fail.assert_not_called()
    assert conn.execute.call_count == 2


def test_late_prepare_result_is_discarded_after_reservation_cancelled(monkeypatch):
    original = {'console_id': 'c', 'game_id': 'g', 'starts_at': 'start'}
    reservation = {**original, 'status': 'cancelled'}
    prep = {'id': 'p', 'attempts': 1, 'status': 'pending'}
    conn = Mock()
    def execute(sql, *args):
        row = reservation if 'select * from reservations' in sql else prep if 'select * from console_preparations' in sql else None
        return SimpleNamespace(fetchone=lambda: row)
    conn.execute.side_effect = execute
    @contextmanager
    def transaction():
        yield conn
    monkeypatch.setattr(preparation, 'tx', transaction)
    monkeypatch.setattr(preparation.maintenance, 'lock', Mock())
    monkeypatch.setattr(preparation.agent_audit, 'record', Mock())
    finish = Mock()
    monkeypatch.setattr(preparation, '_finish', finish)
    assert preparation._persist_attempt('r', original, None, None, ('p', 1), None, None) == 'discarded'
    finish.assert_not_called()
