from datetime import timedelta

from app.services import console_reconnect as reconnect
from test_console_reconnect import active, confirm_video, row
from conftest import at


def test_reopening_is_down_time_and_visible_until_ready(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    status = {'session_active': True, 'streaming': False, 'seconds_without_video': 10, 'reopening_game': True}
    reconnect.apply_console_status(sid, status, n)
    reconnect.apply_console_status(sid, status, n + timedelta(seconds=1))
    state = api.get(f'/sessions/{sid}').json()
    assert state['console_connection']['reopening_game']
    assert state['console_connection']['state'] == 'reconnecting'
    assert row(sid)['contract_ends_at'] == at(2, 8, 30)
    reconnect.apply_console_status(sid, {**status, 'streaming': True, 'reopening_game': False}, freeze(n + timedelta(seconds=5)))
    assert api.get(f'/sessions/{sid}').json()['console_connection']['state'] == 'player_connecting'
    confirm_video(api, sid)
    state = api.get(f'/sessions/{sid}').json()
    assert not state['console_connection']['reopening_game']
    assert state['console_connection']['state'] == 'connected'
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=15)
