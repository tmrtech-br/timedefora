import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.gamebridge import AdapterError
from app.services import sessions


@pytest.mark.parametrize('error,expected', [
    (AdapterError('agent_unreachable', 'secret'), 'agent_unreachable'),
    (AdapterError('other', 'secret'), 'adapter_error'),
])
def test_offer_failure_logs_timing_and_safe_origin(monkeypatch, caplog, error, expected):
    class Conn:
        def execute(self, *args):
            return SimpleNamespace(fetchone=lambda: {})

    @contextmanager
    def fake_tx():
        yield Conn()

    ref = SimpleNamespace(method='test', settings={})
    def fail(*args):
        raise error

    monkeypatch.setattr(sessions, 'tx', fake_tx)
    monkeypatch.setattr(sessions.security, 'rate_limit', lambda *args: None)
    monkeypatch.setattr(sessions, '_token_session', lambda *args, **kwargs: {'console_id': 'c'})
    monkeypatch.setattr(sessions, 'console_ref', lambda *args: ref)
    monkeypatch.setattr(sessions.profile_guard, 'bind_session', lambda ref, session: ref)
    monkeypatch.setattr(sessions, 'get_settings', lambda conn: {})
    monkeypatch.setattr(sessions, 'get_adapter', lambda method: SimpleNamespace(webrtc_offer=fail))
    monkeypatch.setattr(sessions.turn, 'offer_servers', lambda *args: None)
    caplog.set_level(logging.INFO, logger='locaplay.sessions')
    with pytest.raises(AppError) as caught:
        sessions.webrtc_offer('12345678-foo', 'secret-token', {'type': 'offer', 'sdp': 'secret-sdp'})
    assert caught.value.status == 503
    assert f'result={expected}' in caplog.text and 'duration_ms=' in caplog.text
    assert 'secret' not in caplog.text


def test_capacity_refusal_has_specific_safe_code(monkeypatch):
    class Conn:
        def execute(self, *args): return SimpleNamespace(fetchone=lambda: {})
    @contextmanager
    def fake_tx(): yield Conn()
    ref = SimpleNamespace(method='test', settings={})
    result = SimpleNamespace(ok=False, state='degraded', data={'code': 'n12_capacidade_host'}, message='cheio')
    monkeypatch.setattr(sessions, 'tx', fake_tx)
    monkeypatch.setattr(sessions.security, 'rate_limit', lambda *args: None)
    monkeypatch.setattr(sessions, '_token_session', lambda *args, **kwargs: {'console_id': 'c'})
    monkeypatch.setattr(sessions, 'console_ref', lambda *args: ref)
    monkeypatch.setattr(sessions.profile_guard, 'bind_session', lambda ref, session: ref)
    monkeypatch.setattr(sessions, 'get_settings', lambda conn: {})
    monkeypatch.setattr(sessions, 'get_adapter', lambda method: SimpleNamespace(webrtc_offer=lambda *args: result))
    monkeypatch.setattr(sessions.turn, 'offer_servers', lambda *args: None)
    with pytest.raises(AppError) as caught:
        sessions.webrtc_offer('session', 'token', {'type': 'offer', 'sdp': 'v=0'})
    assert caught.value.status == 503 and caught.value.code == 'n12_capacidade_host'
