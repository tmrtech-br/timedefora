from contextlib import nullcontext
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.routers import admin, play
from app.services import ps5_screen_ai, settings_store


def test_ps5_screen_defaults():
    assert settings_store.DEFAULTS['ps5_screen_limit_per_outage'] == 4
    assert settings_store.DEFAULTS['ps5_screen_limit_per_day'] == 60


@pytest.mark.parametrize('key,value', [
    ('ps5_screen_limit_per_outage', 0), ('ps5_screen_limit_per_outage', 11),
    ('ps5_screen_limit_per_day', 0), ('ps5_screen_limit_per_day', 1001),
    ('ps5_screen_limit_per_day', True), ('ps5_screen_limit_per_day', 1.5),
])
def test_ps5_screen_invalid_settings(key, value):
    with pytest.raises(Exception) as exc:
        admin.put_setting(key, admin.SettingIn(value=value), Mock())
    assert exc.value.status == 422


def test_route_uses_configured_limits(monkeypatch):
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    results = iter([{'id': uuid4()}, {'id': 'outage'}, {}])
    monkeypatch.setattr(play, 'one', lambda *args: next(results))
    monkeypatch.setattr(play, 'get_settings', lambda conn: {
        'ps5_disconnect_ai_enabled': True,
        'ps5_screen_limit_per_outage': 7, 'ps5_screen_limit_per_day': 123,
    })
    calls = []
    monkeypatch.setattr(play.security, 'rate_limit', lambda *args: calls.append(args))
    monkeypatch.setattr(ps5_screen_ai, 'prepare', lambda *args: 'image')
    monkeypatch.setattr(ps5_screen_ai, 'classify_prepared', lambda *args: {'ok': True})
    body = play.Ps5DisconnectScreenIn(session_id=uuid4(), agent_sequence=1, image_base64='x')
    assert play.agent_ps5_disconnect_screen(body, authorization='Bearer test') == {'ok': True}
    assert calls[0] == ('ps5-screen-event:outage', 7, 86400)
    assert calls[1][0].startswith('ps5-screen-day:')
    assert calls[1][1:] == (123, 86400)



@pytest.mark.parametrize('stored,expected', [
    ({}, (4, 60)),
    ({'ps5_screen_limit_per_outage': None, 'ps5_screen_limit_per_day': '60'}, (4, 60)),
    ({'ps5_screen_limit_per_outage': 0, 'ps5_screen_limit_per_day': -1}, (4, 60)),
    ({'ps5_screen_limit_per_outage': 11, 'ps5_screen_limit_per_day': 1000000000}, (4, 60)),
    ({'ps5_screen_limit_per_outage': True, 'ps5_screen_limit_per_day': 1.5}, (4, 60)),
    ({'ps5_screen_limit_per_outage': 10, 'ps5_screen_limit_per_day': 1000}, (10, 1000)),
    ({'ps5_screen_limit_per_outage': 1, 'ps5_screen_limit_per_day': 1}, (1, 1)),
])
def test_route_falls_back_to_default_limits(monkeypatch, stored, expected):
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    results = iter([{'id': uuid4()}, {'id': 'outage'}, {}])
    monkeypatch.setattr(play, 'one', lambda *args: next(results))
    monkeypatch.setattr(play, 'get_settings', lambda conn: {'ps5_disconnect_ai_enabled': True, **stored})
    calls = []
    monkeypatch.setattr(play.security, 'rate_limit', lambda *args: calls.append(args))
    monkeypatch.setattr(ps5_screen_ai, 'prepare', lambda *args: 'image')
    monkeypatch.setattr(ps5_screen_ai, 'classify_prepared', lambda *args: {'ok': True})
    body = play.Ps5DisconnectScreenIn(session_id=uuid4(), agent_sequence=1, image_base64='x')
    play.agent_ps5_disconnect_screen(body, authorization='Bearer test')
    assert (calls[0][1], calls[1][1]) == expected
