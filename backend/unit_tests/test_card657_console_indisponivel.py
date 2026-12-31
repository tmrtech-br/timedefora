from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from app.services import sessions


@pytest.mark.parametrize('offline', [True, False, None])
def test_console_offline_antes_da_entrada_encerra_com_falha_e_solicita_estorno(monkeypatch, offline):
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    s = {'id': 'sessao', 'status': 'ready', 'reservation_id': 'reserva', 'console_id': 'console',
         'user_id': 'jogador', 'contract_starts_at': now, 'contract_ends_at': now, 'first_connected_at': None,
         'uncredited_seconds': 0, 'direct_only_sale': False}
    conn = Mock()
    def execute(sql, params):
        row = Mock()
        if 'service_incidents' in sql:
            assert 'i.reservation_id=%s' in sql
            assert 'p.ready_at > i.started_at' in sql
            assert 'console_connection_configs' not in sql
            row.fetchone.return_value = None if offline is False else {'blocked_entire': offline is True}
        elif sql.startswith('update game_sessions set status'):
            row.rowcount = 1
        elif sql.startswith('select * from reservations'):
            row.fetchone.return_value = {'id': 'reserva', 'player_count': 1}
        elif sql.startswith('select r.code'):
            row.fetchone.return_value = {'code': 'R', 'title': 'Jogo'}
        return row
    conn.execute.side_effect = execute
    monkeypatch.setattr(sessions.timeutil, 'now', lambda: now)
    monkeypatch.setattr(sessions, 'lock_session', lambda *_: s)
    monkeypatch.setattr(sessions, 'get_settings', lambda *_: {'agent_heartbeat_timeout_seconds': 90})
    monkeypatch.setattr(sessions, 'close_on_end', lambda _, session, *__: session)
    monkeypatch.setattr(sessions.capacity_compensation, 'close_on_end', lambda _, session, *__: session)
    monkeypatch.setattr(sessions, 'used_seconds', lambda *_: 0)
    monkeypatch.setattr(sessions, '_event', Mock())
    monkeypatch.setattr(sessions, 'incident', Mock())
    monkeypatch.setattr(sessions, '_pre_entry_console_incident', Mock())
    monkeypatch.setattr(sessions.owner_settlements, 'refresh', Mock())
    monkeypatch.setattr(sessions.scheduling, 'recompute_queue', Mock())
    monkeypatch.setattr(sessions.scheduling, 'compact_queue', Mock())
    monkeypatch.setattr(sessions.notifications, 'notify', Mock())
    refund = Mock()
    monkeypatch.setattr(sessions.direct_test, 'refund_failed_sale', refund)
    sessions.end_session(conn, s, 'no_show')
    update = next(call for call in conn.execute.call_args_list if call.args[0].startswith('update game_sessions set status'))
    assert update.args[1][2] == ('failure' if offline is True else 'no_show')
    assert refund.call_count == int(offline is True)
    assert sessions._pre_entry_console_incident.call_count == int(offline is not False)
    assert sessions.incident.call_count == 0
    event_names = [call.args[2] for call in sessions._event.call_args_list]
    assert ('absence_policy_657' in event_names) is (offline is not True)
