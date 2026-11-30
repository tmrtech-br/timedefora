"""A geração de vídeo pertence às reconexões da sessão, não aos jobs do agente."""
from datetime import timedelta

from app.core.db import one, tx
from app.services import sessions
from conftest import at, pay, reserve
from test_console_reconnect import active, row


def healthy(sid, n, generation):
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': True,
        'seconds_without_video': 0, 'video_generation': generation}, n)


def test_first_observation_and_agent_restart_do_not_restart_video(world, freeze):
    _, _, sid = active(world, freeze)
    healthy(sid, freeze(at(2, 8, 0) + timedelta(seconds=15)), 17)
    assert row(sid)['console_video_generation'] == 0
    healthy(sid, freeze(at(2, 8, 1)), 0)
    assert row(sid)['console_video_generation'] == 0


def test_real_reconnect_restarts_video_once_even_if_agent_counter_resets(world, freeze):
    _, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 1))
    healthy(sid, n, 17)
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': False,
        'seconds_without_video': 10, 'video_generation': 17}, freeze(n + timedelta(seconds=20)))
    healthy(sid, freeze(n + timedelta(seconds=30)), 0)
    assert row(sid)['console_video_generation'] == 1
    healthy(sid, freeze(n + timedelta(seconds=31)), 0)
    assert row(sid)['console_video_generation'] == 1


def test_continued_session_first_observation_keeps_generation_zero(world, freeze):
    api, _, sid = active(world, freeze)
    next_r = reserve(api, world, 10, mode='scheduled', start_at=at(2, 8, 30)).json()
    assert pay(api, next_r['id']).status_code == 200
    freeze(at(2, 8, 30))
    with tx() as conn:
        sessions.end_session(conn, row(sid), 'time_up')
        successor = one(conn, 'select * from game_sessions where reservation_id=%s', (next_r['id'],))
        conn.execute("update game_sessions set adapter_method='remote_play_native', status='active', first_connected_at=%s where id=%s",
                     (at(2, 8, 30), successor['id']))
    healthy(successor['id'], freeze(at(2, 8, 30) + timedelta(seconds=15)), 18)
    assert row(successor['id'])['console_video_generation'] == 0
