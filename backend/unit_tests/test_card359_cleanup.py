"""Idade de limpeza não libera runtime; apenas limita o guard de configuração."""
import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


def policy():
    path = Path(__file__).resolve().parents[1] / 'app/services/psapp_flow.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name == '_cleanup_blocks_console_change']
    ns = {'timedelta': timedelta}
    exec(compile(tree, str(path), 'exec'), ns)
    return ns['_cleanup_blocks_console_change']


@pytest.mark.parametrize('status', ['ended', 'expired', 'failed'])
def test_terminal_cleanup_expires_after_fifteen_minutes(status):
    now = datetime(2026, 12, 15, 23, tzinfo=timezone.utc)
    blocks = policy()
    row = {'status': status, 'ended_at': now - timedelta(minutes=15),
           'agent_cleanup_attempt_until': None}
    assert not blocks(row, now)
    row['ended_at'] += timedelta(microseconds=1)
    assert blocks(row, now)


@pytest.mark.parametrize('change', [
    {'status': 'active'}, {'status': 'ready'}, {'ended_at': None},
    {'agent_cleanup_attempt_until': datetime(2026, 12, 15, 23, 1, tzinfo=timezone.utc)},
])
def test_never_expires_active_unknown_or_inflight_cleanup(change):
    now = datetime(2026, 12, 15, 23, tzinfo=timezone.utc)
    row = {'status': 'ended', 'ended_at': now - timedelta(hours=4),
           'agent_cleanup_attempt_until': None, **change}
    assert policy()(row, now)


def test_expired_attempt_does_not_extend_terminal_cleanup_forever():
    now = datetime(2026, 12, 15, 23, tzinfo=timezone.utc)
    row = {'status': 'ended', 'ended_at': now - timedelta(hours=4),
           'agent_cleanup_attempt_until': now}
    assert not policy()(row, now)


@pytest.mark.parametrize('minutes,blocked', [(14, True), (15, False), (280, False)])
def test_guard_uses_terminal_age_without_clearing_pending(monkeypatch, minutes, blocked):
    from unittest.mock import MagicMock, Mock
    from app.services import connection_config, psapp_flow
    from app.core.errors import AppError
    now = datetime(2026, 12, 15, 23, tzinfo=timezone.utc)
    monkeypatch.setattr(psapp_flow, 'get_settings', lambda c: {'psapp_link_enabled': True})
    monkeypatch.setattr(psapp_flow.timeutil, 'now', lambda: now)
    monkeypatch.setattr(psapp_flow, 'one', Mock(side_effect=[
        {'code': 'PS5', 'physical_device_id': 'physical'}, None]))
    idle = Mock()
    monkeypatch.setattr(connection_config, '_ensure_idle', idle)
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        {'status': 'ended', 'ended_at': now - timedelta(minutes=minutes),
         'agent_cleanup_attempt_until': None}]
    if blocked:
        with pytest.raises(AppError) as error:
            psapp_flow.guard_console_change(conn, 'console')
        assert error.value.code == 'app_link_busy'
    else:
        psapp_flow.guard_console_change(conn, 'console')
    idle.assert_called_once_with(conn, 'console')
    assert all('agent_cleanup_pending=false' not in call.args[0]
               for call in conn.execute.call_args_list)
