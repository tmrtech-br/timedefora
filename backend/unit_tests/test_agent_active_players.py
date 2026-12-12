"""Testes unitários de GET /agents/active-players (sem banco)."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.errors import AppError, too_many  # noqa: E402
from app.routers import play  # noqa: E402


def _req(ip='127.0.0.1'):
    return SimpleNamespace(headers={}, client=SimpleNamespace(host=ip))


def test_agent_active_players_requires_valid_agent_token(monkeypatch):
    monkeypatch.setattr(play.security, 'rate_limit', lambda *a, **kw: None)
    with pytest.raises(AppError) as missing:
        play.agent_active_players(_req(), '')
    assert missing.value.status == 401

    @contextmanager
    def fake_tx():
        yield object()

    monkeypatch.setattr(play, 'tx', fake_tx)
    monkeypatch.setattr(play, 'one', lambda conn, sql, params: None)
    with pytest.raises(AppError) as invalid:
        play.agent_active_players(_req(), 'Bearer errado')
    assert invalid.value.status == 401


def test_agent_active_players_applies_rate_limit_and_returns_only_public_username(monkeypatch):
    limits = []
    monkeypatch.setattr(play.security, 'rate_limit', lambda key, limit, win: limits.append((key, limit, win)))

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
    out = play.agent_active_players(_req('10.0.0.5'), 'Bearer tok-ok')
    assert out == {
        'players': {
            'c1': 'PlayerAlpha',
            'c2': 'JogadorLongo_1234567890',
        }
    }
    assert limits == [
        ('agent-players-ip:10.0.0.5', 120, 60),
        ('agent-players:agent-1', 60, 60),
    ]


def test_agent_active_players_propagates_rate_limit_429(monkeypatch):
    @contextmanager
    def fake_tx():
        yield object()

    monkeypatch.setattr(play, 'tx', fake_tx)
    monkeypatch.setattr(play, 'one', lambda conn, sql, params: {'id': 'agent-1'})

    def fake_limit(key, limit, win):
        if key == 'agent-players:agent-1':
            raise too_many(retry_after=15)

    monkeypatch.setattr(play.security, 'rate_limit', fake_limit)
    with pytest.raises(AppError) as exc:
        play.agent_active_players(_req(), 'Bearer tok-ok')
    assert exc.value.status == 429
    assert exc.value.code == 'rate_limited'
