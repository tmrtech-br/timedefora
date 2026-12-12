"""Testes unitários de GET /agents/active-players (sem banco)."""
from contextlib import contextmanager
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.errors import AppError  # noqa: E402
from app.routers import play  # noqa: E402


def test_agent_active_players_requires_valid_agent_token(monkeypatch):
    with pytest.raises(AppError) as missing:
        play.agent_active_players('')
    assert missing.value.status == 401

    @contextmanager
    def fake_tx():
        yield object()

    monkeypatch.setattr(play, 'tx', fake_tx)
    monkeypatch.setattr(play, 'one', lambda conn, sql, params: None)
    with pytest.raises(AppError) as invalid:
        play.agent_active_players('Bearer errado')
    assert invalid.value.status == 401


def test_agent_active_players_returns_only_public_username_by_console(monkeypatch):
    @contextmanager
    def fake_tx():
        yield object()

    monkeypatch.setattr(play, 'tx', fake_tx)
    monkeypatch.setattr(play, 'one', lambda conn, sql, params: {'id': 'agent-1'})
    monkeypatch.setattr(
        play,
        'all_',
        lambda conn, sql, params: [
            {'console_id': 'c1', 'username': 'PlayerAlpha'},
            {'console_id': 'c2', 'username': 'JogadorLongo_1234567890'},
        ],
    )
    out = play.agent_active_players('Bearer tok-ok')
    assert out == {
        'players': {
            'c1': 'PlayerAlpha',
            'c2': 'JogadorLongo_1234567890',
        }
    }
