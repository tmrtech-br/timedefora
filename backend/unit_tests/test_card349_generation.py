"""Geração do runtime não é a época de confirmação do navegador (#349)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.services import spectator_authority as authority
from app.services.spectators import Denied


def test_admission_denies_generation_without_agent_confirmation(monkeypatch):
    row = dict(console_id='c', media_generation=None, broadcast_allowed=True)
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: row))
    monkeypatch.setattr(authority, 'settings', lambda c: {
        'spectator_mode_enabled': True, 'spectator_requires_screen_guard': True,
        'screen_guard_enabled': True, 'spectator_console_ids': ['c']})
    with pytest.raises(Denied):
        authority.eligible(conn, 'u', 'r')


def test_confirmation_is_ordered_and_does_not_change_player_epoch():
    from app.services.spectator_authority import confirm_generation
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    row = dict(id='s', status='active', console_video_generation=1,
               agent_video_generation=None, agent_video_observed_at=None)
    calls = []
    conn = SimpleNamespace(execute=lambda sql, params: calls.append((sql, params)))
    data = dict(session_id='s', session_active=True, streaming=True,
                media_readiness_v1=True, video_generation=0)
    confirm_generation(conn, row, data, now)
    assert len(calls) == 1
    assert calls[0][1] == (0, now, 's')
    assert 'console_video_generation' not in calls[0][0]
    row.update(agent_video_generation=0, agent_video_observed_at=now)
    confirm_generation(conn, row, {**data, 'video_generation': 2}, now + timedelta(seconds=2))
    assert calls[-1][1][0] == 2
    row.update(agent_video_generation=2, agent_video_observed_at=now + timedelta(seconds=2))
    for status, stamp in [
        ({**data, 'video_generation': 3}, now),
        ({**data, 'video_generation': 3}, now + timedelta(seconds=2)),
        (data, now + timedelta(seconds=3)),
        ({**data, 'session_id': 'outra'}, now + timedelta(seconds=3)),
        ({**data, 'video_generation': True}, now + timedelta(seconds=3)),
        ({**data, 'video_generation': 2**31}, now + timedelta(seconds=3)),
        ({**data, 'video_generation': 3, 'streaming': False}, now + timedelta(seconds=3)),
        ({**data, 'video_generation': 3, 'media_readiness_v1': False}, now + timedelta(seconds=3)),
    ]:
        confirm_generation(conn, row, status, stamp)
    assert len(calls) == 2


def test_schema_before_migration_does_not_receive_new_column_writes():
    from app.services.spectator_authority import confirm_generation
    conn = SimpleNamespace(execute=lambda *a: pytest.fail('Esquema antigo não aceita a coluna'))
    confirm_generation(conn, dict(id='s', status='active'),
                       dict(session_id='s', session_active=True, streaming=True,
                            media_readiness_v1=True, video_generation=0),
                       datetime.now(timezone.utc))
