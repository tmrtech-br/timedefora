from types import SimpleNamespace

from app.services.sessions import _screen_recovery_status


def test_only_fixed_agent_states_are_exposed():
    ref = SimpleNamespace(settings={'_ps5_screen_recovery': 'failed'})
    assert _screen_recovery_status(ref, True) == 'failed'
    ref.settings['_ps5_screen_recovery'] = 'released'
    assert _screen_recovery_status(ref, True) == 'released'
    ref.settings['_ps5_screen_recovery'] = 'unknown'
    assert _screen_recovery_status(ref, True) is None


def test_unavailable_metrics_fails_closed_when_enabled():
    ref = SimpleNamespace(settings={})
    assert _screen_recovery_status(ref, False) is None


def test_agent_metrics_carry_only_recognized_state(monkeypatch):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    from app.gamebridge import ConsoleRef
    adapter = AgentDelegatingAdapter()
    ref = ConsoleRef(console_id='c', platform_code='PS5', method='test', settings={})
    monkeypatch.setattr(adapter, '_call', lambda *args: {'metrics': {}, 'ps5_screen_recovery': 'failed'})
    adapter.get_metrics(ref, 'session')
    assert ref.settings['_ps5_screen_recovery'] == 'failed'
    monkeypatch.setattr(adapter, '_call', lambda *args: {'metrics': {}, 'ps5_screen_recovery': 'unexpected'})
    adapter.get_metrics(ref, 'session')
    assert ref.settings['_ps5_screen_recovery'] is None


def test_wrong_game_keeps_video_covered_until_the_session_ends(monkeypatch):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    from app.gamebridge import ConsoleRef
    adapter = AgentDelegatingAdapter()
    ref = ConsoleRef(console_id='c', platform_code='PS5', method='test', settings={})
    monkeypatch.setattr(adapter, '_call', lambda *args: {'metrics': {}, 'ps5_screen_recovery': 'wrong_game'})
    adapter.get_metrics(ref, 'session')
    assert ref.settings['_ps5_screen_recovery'] == 'reopening'
