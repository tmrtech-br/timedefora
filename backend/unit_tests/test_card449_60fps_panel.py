"""Card 449: 60 FPS é parâmetro do painel, desligado por padrão, levado ao agente."""
import pytest

from app.gamebridge.agent_client import AgentDelegatingAdapter as AgentAdapter
from app.gamebridge.contract import ConsoleRef
from app.services import settings_store


def test_panel_parameter_is_off_by_default():
    assert settings_store.DEFAULTS['player_video_60fps_enabled'] is False


@pytest.mark.parametrize('value', [True, False])
def test_status_and_offer_carry_the_panel_value(monkeypatch, value):
    sent = []
    adapter = AgentAdapter.__new__(AgentAdapter)
    monkeypatch.setattr(adapter, '_call', lambda ref, action, payload=None, timeout=None: sent.append(payload) or {})
    monkeypatch.setattr(adapter, '_res', lambda payload: payload)
    from app.services import profile_guard
    monkeypatch.setattr(profile_guard, 'require_live', lambda *args: None)
    ref = ConsoleRef.__new__(ConsoleRef)
    object.__setattr__(ref, 'settings', {'video_60fps': value})
    adapter.get_stream_status(ref, 's')
    adapter.webrtc_offer(ref, 's', {'type': 'offer'}, 4000)
    assert [p['video_60fps'] for p in sent] == [value, value]


def test_status_without_the_value_keeps_the_old_contract(monkeypatch):
    sent = []
    adapter = AgentAdapter.__new__(AgentAdapter)
    monkeypatch.setattr(adapter, '_call', lambda ref, action, payload=None, timeout=None: sent.append(payload) or {})
    monkeypatch.setattr(adapter, '_res', lambda payload: payload)
    ref = ConsoleRef.__new__(ConsoleRef)
    object.__setattr__(ref, 'settings', {})
    adapter.get_stream_status(ref, 's')
    assert sent == [{'session_id': 's'}]
