"""Card 551: testes unitários para classificação e CLI de encerramento de incidentes agent_offline."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.services.agent_incidents import (
    STALE_CLEANUP_CONSOLE_ONLINE_NOTE,
    STALE_CLEANUP_ONLINE_NOTE,
    STALE_CLEANUP_RETIRED_NOTE,
    classify_open_agent_offline_incident,
)
from scripts import close_stale_agent_offline_incidents as cli

NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)


def _base_row(**overrides) -> dict:
    row = {
        'id': '00000000-0000-0000-0000-000000000001',
        'kind': 'agent_offline',
        'created_by': None,
        'resolved_at': None,
        'reservation_id': None,
        'console_id': '00000000-0000-0000-0000-000000000010',
        'console_exists': True,
        'console_code': 'PS5-01',
        'console_status': 'online',
        'console_deleted_at': None,
        'connection_method': 'remote_play_chiaki',
        'agent_id': '00000000-0000-0000-0000-000000000020',
        'agent_status': 'online',
        'agent_last_heartbeat_at': NOW - timedelta(seconds=15),
        'started_at': NOW - timedelta(hours=2),
    }
    row.update(overrides)
    return row


def test_classify_eligible_when_real_agent_online_and_heartbeat_after_start():
    eligible, reason, note = classify_open_agent_offline_incident(
        _base_row(), now=NOW, timeout_seconds=90,
    )
    assert eligible is True
    assert reason == 'agent_online'
    assert note == STALE_CLEANUP_ONLINE_NOTE


def test_classify_eligible_when_simulated_console_online():
    eligible, reason, note = classify_open_agent_offline_incident(
        _base_row(connection_method='simulated', agent_last_heartbeat_at=None, console_status='online'),
        now=NOW,
        timeout_seconds=90,
    )
    assert eligible is True
    assert reason == 'console_online'
    assert note == STALE_CLEANUP_CONSOLE_ONLINE_NOTE


def test_classify_skips_when_agent_still_offline_or_heartbeat_stale():
    eligible, reason, _ = classify_open_agent_offline_incident(
        _base_row(agent_status='offline', agent_last_heartbeat_at=NOW - timedelta(minutes=10)),
        now=NOW,
        timeout_seconds=90,
    )
    assert eligible is False
    assert reason == 'agent_still_offline'

    eligible_stale, reason_stale, _ = classify_open_agent_offline_incident(
        _base_row(agent_status='online', agent_last_heartbeat_at=NOW - timedelta(seconds=91)),
        now=NOW,
        timeout_seconds=90,
    )
    assert eligible_stale is False
    assert reason_stale == 'agent_still_offline'


def test_classify_skips_when_heartbeat_predates_incident_start():
    eligible, reason, _ = classify_open_agent_offline_incident(
        _base_row(
            started_at=NOW - timedelta(seconds=5),
            agent_last_heartbeat_at=NOW - timedelta(seconds=20),
        ),
        now=NOW,
        timeout_seconds=90,
    )
    assert eligible is False
    assert reason == 'heartbeat_predates_incident'


def test_classify_skips_non_agent_offline_and_reservation_linked_and_resolved():
    assert classify_open_agent_offline_incident(
        _base_row(kind='console_failure'), now=NOW, timeout_seconds=90,
    )[:2] == (False, 'not_agent_offline')

    assert classify_open_agent_offline_incident(
        _base_row(resolved_at=NOW - timedelta(minutes=1)), now=NOW, timeout_seconds=90,
    )[:2] == (False, 'already_resolved')

    assert classify_open_agent_offline_incident(
        _base_row(reservation_id='00000000-0000-0000-0000-000000000099'), now=NOW, timeout_seconds=90,
    )[:2] == (False, 'reservation_linked')

    assert classify_open_agent_offline_incident(
        _base_row(created_by='00000000-0000-0000-0000-000000000077'), now=NOW, timeout_seconds=90,
    )[:2] == (False, 'manual_incident')

    assert classify_open_agent_offline_incident(
        _base_row(console_id=None, console_exists=False), now=NOW, timeout_seconds=90,
    )[:2] == (False, 'no_console')

    assert classify_open_agent_offline_incident(
        _base_row(agent_id=None), now=NOW, timeout_seconds=90,
    )[:2] == (False, 'no_agent')


def test_classify_retired_console_requires_include_retired_flag():
    retired = _base_row(console_deleted_at=NOW - timedelta(days=3), console_status='disabled', agent_status='offline')
    assert classify_open_agent_offline_incident(
        retired, now=NOW, timeout_seconds=90, include_retired=False,
    )[:2] == (False, 'console_retired')

    eligible, reason, note = classify_open_agent_offline_incident(
        retired, now=NOW, timeout_seconds=90, include_retired=True,
    )
    assert eligible is True
    assert reason == 'console_retired'
    assert note == STALE_CLEANUP_RETIRED_NOTE


def test_classify_respects_older_than_filter():
    recent = _base_row(started_at=NOW - timedelta(minutes=10))
    assert classify_open_agent_offline_incident(
        recent, now=NOW, timeout_seconds=90, older_than=timedelta(minutes=30),
    )[:2] == (False, 'too_recent')

    old = _base_row(started_at=NOW - timedelta(minutes=45))
    assert classify_open_agent_offline_incident(
        old, now=NOW, timeout_seconds=90, older_than=timedelta(minutes=30),
    )[:2] == (True, 'agent_online')


def test_cli_missing_dsn_returns_2_and_validates_args(monkeypatch, capsys):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    assert cli.main([]) == 2
    assert 'DATABASE_URL' in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        cli.main(['--dry-run', '--apply'])
    assert exc.value.code == 2

    with pytest.raises(SystemExit) as exc_neg:
        cli.main(['--dsn', 'postgresql://postgres@127.0.0.1:55495/test', '--older-than-minutes', '-1'])
    assert exc_neg.value.code == 2


def test_cli_malformed_dsn_never_leaks_password(capsys):
    secret = 'SENHAFALSA123'
    rc = cli.main(['--dsn', f'postgres//usuario:{secret}@127.0.0.1:55495/locaplay'])
    assert rc == 1
    captured = capsys.readouterr()
    assert secret not in captured.err
    assert secret not in captured.out
    assert 'ProgrammingError' in captured.err or 'Erro' in captured.err
