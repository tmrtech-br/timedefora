import logging
from contextlib import nullcontext
from uuid import UUID

import pytest
from pydantic import ValidationError


def test_reconnect_event_requires_token_and_logs_only_bounded_fields(monkeypatch, caplog):
    from app.routers import play
    calls = []
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play.sessions, '_token_session', lambda conn, sid, token, recovery: calls.append((sid, token, recovery)))
    monkeypatch.setattr(play.security, 'rate_limit', lambda key, limit, window: calls.append((limit, window)))
    sid = UUID('00000000-0000-0000-0000-000000000456')
    body = play.ReconnectEventIn(event='falha', cause='controle_caiu', attempt=2, duration_ms=13000)
    with caplog.at_level(logging.INFO, logger='locaplay.reconnect'):
        assert play.session_reconnect_event(sid, body, 'token-secreto') == {'ok': True}
    assert calls == [(sid, 'token-secreto', True), (60, 60)]
    assert 'causa=controle_caiu' in caplog.text and 'duracao_ms=13000' in caplog.text
    assert str(sid) not in caplog.text and 'token-secreto' not in caplog.text
    with pytest.raises(ValidationError):
        play.ReconnectEventIn(event='falha', cause='dado-privado')
    with pytest.raises(ValidationError):
        play.ReconnectEventIn(event='falha', cause='controle_caiu', extra='privado')


def test_reconnect_event_stops_before_log_on_invalid_token(monkeypatch, caplog):
    from app.routers import play
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    def reject(*args, **kwargs):
        raise PermissionError('recusado')
    monkeypatch.setattr(play.sessions, '_token_session', reject)
    with caplog.at_level(logging.INFO, logger='locaplay.reconnect'), pytest.raises(PermissionError):
        play.session_reconnect_event(UUID(int=1), play.ReconnectEventIn(event='peer', cause='inicial'), 'invalido')
    assert not caplog.records
