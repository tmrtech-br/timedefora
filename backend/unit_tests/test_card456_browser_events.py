import logging
import io
import re
import subprocess
import sys
from contextlib import nullcontext
from uuid import UUID

import pytest
from pydantic import ValidationError


def test_reconnect_event_is_logged_with_uvicorn_default_configuration():
    code = '''
import logging.config
from contextlib import nullcontext
from uuid import UUID
from uvicorn.config import LOGGING_CONFIG
logging.config.dictConfig(LOGGING_CONFIG)
from app.routers import play
play._reconnect_logger()
play.tx = lambda: nullcontext(object())
play.sessions._token_session = lambda *args, **kwargs: None
play.security.rate_limit = lambda *args: None
play.session_reconnect_event(UUID(int=1), play.ReconnectEventIn(event='falha', cause='controle_caiu'), 'token-secreto')
'''
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
    output = result.stdout + result.stderr
    assert 'event=browser.reconnect' in output
    assert output.count('event=browser.reconnect') == 1
    assert 'causa=controle_caiu' in output
    assert re.search(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d INFO event=browser\.reconnect', output)
    assert 'token-secreto' not in output


def test_reconnect_event_requires_token_and_logs_only_bounded_fields(monkeypatch):
    from app.routers import play
    calls = []
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play.sessions, '_token_session', lambda conn, sid, token, recovery: calls.append((sid, token, recovery)))
    monkeypatch.setattr(play.security, 'rate_limit', lambda key, limit, window: calls.append((limit, window)))
    sid = UUID('00000000-0000-0000-0000-000000000456')
    body = play.ReconnectEventIn(event='falha', cause='controle_caiu', attempt=2, duration_ms=13000)
    output = io.StringIO()
    monkeypatch.setattr(play.reconnect_log, 'handlers', [logging.StreamHandler(output)])
    assert play.session_reconnect_event(sid, body, 'token-secreto') == {'ok': True}
    assert calls == [(sid, 'token-secreto', True), (60, 60)]
    assert 'causa=controle_caiu' in output.getvalue() and 'duracao_ms=13000' in output.getvalue()
    assert str(sid) not in output.getvalue() and 'token-secreto' not in output.getvalue()
    with pytest.raises(ValidationError):
        play.ReconnectEventIn(event='falha', cause='dado-privado')
    with pytest.raises(ValidationError):
        play.ReconnectEventIn(event='falha', cause='controle_caiu', extra='privado')


def test_reconnect_event_stops_before_log_on_invalid_token(monkeypatch):
    from app.routers import play
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    def reject(*args, **kwargs):
        raise PermissionError('recusado')
    monkeypatch.setattr(play.sessions, '_token_session', reject)
    output = io.StringIO()
    monkeypatch.setattr(play.reconnect_log, 'handlers', [logging.StreamHandler(output)])
    with pytest.raises(PermissionError):
        play.session_reconnect_event(UUID(int=1), play.ReconnectEventIn(event='peer', cause='inicial'), 'invalido')
    assert output.getvalue() == ''
