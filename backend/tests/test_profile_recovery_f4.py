"""F4: indisponibilidade única, nova prova e agenda física (banco descartável)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from app.core import timeutil
from app.core.db import one, tx
from app.services import console_reconnect as reconnect, recovery, sessions
from test_profile_guard_f3b import guarded, check, finish  # noqa: F401
from test_console_profiles import owned  # noqa: F401


@pytest.fixture
def playing(guarded):
    assert finish(guarded, check(guarded)) == 'ready'
    with tx() as conn:
        s = sessions.prepare_session(conn, guarded['reservation'])
        conn.execute("update game_sessions set status='active', adapter_method='remote_play_native', first_connected_at=%s where id=%s",
                     (timeutil.now(), s['id']))
        # O cenário de oito minutos usa o mesmo prazo configurado, ampliado somente neste teste.
        conn.execute("insert into global_settings(key,value) values ('console_reconnect_timeout_seconds','900')")
    return {**guarded, 'session': s}


def state(w):
    with tx() as conn:
        return one(conn, 'select * from game_sessions where id=%s', (w['session']['id'],))


def confirm_video(w):
    with tx() as conn:
        s = reconnect.lock_session(conn, w['session']['id'])
        assert s['console_down_since'] is not None
        assert s['profile_interrupted_at'] is None
        assert reconnect.finish_player_recovery(conn, s, timeutil.now(), confirmed=True)


def status(w, n, *, confirmed=False, generation=None, streaming=None, seconds=0, **extra):
    generation = generation if generation is not None else (9 if confirmed else 8)
    data = dict(session_id=str(w['session']['id']), session_active=True,
                screen_state='confirmada' if confirmed else 'interrompida',
                video_generation=generation, profile_check=check(w, generation=generation,
                status='confirmado' if confirmed else 'divergente', at=n.isoformat()))
    if streaming is not None:
        data.update(streaming=streaming, seconds_without_video=seconds)
    reconnect.apply_console_status(w['session']['id'], {**data, **extra}, n)


def test_profile_wait_is_measured_then_credited_once(playing, freeze):
    w = playing
    start = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, start)
    assert state(w)['console_down_since'] == start
    end = freeze(start + timedelta(minutes=8))
    status(w, end, confirmed=True, streaming=True)
    status(w, end, confirmed=True, streaming=True)
    confirm_video(w)
    s = state(w)
    assert s['contract_ends_at'] == w['session']['contract_ends_at'] + timedelta(minutes=8)
    assert s['profile_interrupted_at'] is None
    assert s['profile_generation'] == 9
    with tx() as conn:
        outages = conn.execute('select * from session_console_outages where session_id=%s', (s['id'],)).fetchall()
        assert len(outages) == 1
        assert outages[0]['credited_seconds'] == 480
        assert (outages[0]['ended_at'] - outages[0]['started_at']).total_seconds() == 480
        assert one(conn, "select count(*) n from notification_deliveries where event_code='owner_profile_interrupted'")['n'] == 1
        assert one(conn, "select count(*) n from notifications where event_code='owner_profile_interrupted'")['n'] == 1


def test_video_overlap_is_one_union_and_profile_alone_cannot_restore(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    # Vídeo caiu 10 segundos antes de o perfil divergir.
    status(w, n, confirmed=True, generation=7, streaming=False, seconds=10,
           profile_check={**check(w), 'at': w['session']['profile_proof_at'].isoformat()})
    status(w, freeze(n + timedelta(seconds=5)))
    status(w, freeze(n + timedelta(seconds=15)), streaming=True)
    assert state(w)['console_down_since'] == n - timedelta(seconds=10)
    status(w, freeze(n + timedelta(seconds=20)), confirmed=True, streaming=False, seconds=30)
    assert state(w)['console_down_since'] is not None
    status(w, freeze(n + timedelta(seconds=30)), confirmed=True, streaming=True)
    confirm_video(w)
    assert state(w)['contract_ends_at'] == w['session']['contract_ends_at'] + timedelta(seconds=40)


def test_deadline_survives_workers_and_no_return_has_recovery(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n)
    deadline = state(w)['console_reconnect_deadline']
    # Estado em memória dos workers não participa do prazo persistido.
    freeze(deadline + timedelta(seconds=8))
    barrier = Barrier(2)
    def worker():
        barrier.wait(5)
        reconnect.resolve_console_outages(timeutil.now())
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: worker(), range(2)))
    s = state(w)
    assert s['status'] == 'ended' and s['end_reason'] == 'failure'
    assert s['uncredited_seconds'] > 0
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (s['reservation_id'],))
        assert recovery.eligibility(conn, r)['minutes'] > 0
        assert one(conn, 'select count(*) n from refunds')['n'] == 0


@pytest.mark.parametrize('gap,tail,credit', [(300, 0, 300), (300, 120, 180), (0, 0, 0)])
def test_next_physical_reservation_caps_credit(playing, freeze, gap, tail, credit):
    w = playing
    s = w['session']
    with tx() as conn:
        conn.execute('update reservations set blocked_until=ends_at+%s where id=%s',
                     (timedelta(seconds=tail), s['reservation_id']))
        # Uma reserva real ocupa a agenda do mesmo aparelho, incluindo o preparo.
        r = one(conn, 'select * from reservations where id=%s', (s['reservation_id'],))
        conn.execute('''insert into reservations(code,user_id,console_id,game_id,assignment_id,mode,starts_at,ends_at,blocked_until,
                        minutes,price_cents,total_cents,status) values ('F4-NEXT',%s,%s,%s,%s,'scheduled',%s,%s,%s,10,0,0,'confirmed')''',
                     (r['user_id'], r['console_id'], r['game_id'], r['assignment_id'], r['ends_at'] + timedelta(seconds=gap),
                      r['ends_at'] + timedelta(seconds=gap+600), r['ends_at'] + timedelta(seconds=gap+600)))
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n)
    status(w, freeze(n + timedelta(minutes=8)), confirmed=True, streaming=True)
    confirm_video(w)
    result = state(w)
    assert (result['contract_ends_at'] - s['contract_ends_at']).total_seconds() == credit
    assert result['uncredited_seconds'] == 480-credit


def test_delayed_status_and_reused_proof_never_restore(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n)
    status(w, n - timedelta(seconds=1), confirmed=True, streaming=True)
    status(w, freeze(n + timedelta(seconds=5)), confirmed=True, generation=7, streaming=True)
    assert state(w)['profile_interrupted_at'] == n
    assert state(w)['contract_ends_at'] == w['session']['contract_ends_at']


def test_disabled_preserves_console_outage_path(playing, freeze):
    w = playing
    with tx() as conn:
        conn.execute('update game_sessions set profile_guard_enabled=false where id=%s', (w['session']['id'],))
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n, streaming=True)
    assert state(w)['profile_interrupted_at'] is None
    assert state(w)['console_down_since'] is None


def test_recovered_history_survives_api_restart_without_double_credit(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    history = [{'sequence': 123, 'started_seconds_ago': 40, 'ended_seconds_ago': 10}]
    proof = check(w, generation=9, at=(n-timedelta(seconds=10)).isoformat())
    status(w, n, confirmed=True, streaming=True, outages=history, profile_check=proof)
    status(w, freeze(n + timedelta(seconds=2)), confirmed=True, streaming=True,
           outages=[{**history[0], 'started_seconds_ago': 42, 'ended_seconds_ago': 12}], profile_check=proof)
    assert state(w)['contract_ends_at'] == w['session']['contract_ends_at'] + timedelta(seconds=30)


def test_two_workers_credit_one_return(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n)
    n = freeze(n + timedelta(seconds=30))
    barrier = Barrier(2)
    def recovered():
        barrier.wait(5)
        status(w, n, confirmed=True, streaming=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: recovered(), range(2)))
    confirm_video(w)
    assert state(w)['contract_ends_at'] == w['session']['contract_ends_at'] + timedelta(seconds=30)


def test_missing_proof_after_agent_restart_requires_new_generation(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n, profile_check=None, screen_state='inconclusiva', streaming=False)
    assert state(w)['profile_interrupted_at'] == n
    status(w, freeze(n + timedelta(seconds=10)), confirmed=True, generation=1, streaming=True)
    assert state(w)['console_down_since'] == n
    status(w, freeze(n + timedelta(seconds=20)), confirmed=True, generation=9, streaming=True)
    confirm_video(w)
    assert state(w)['console_down_since'] is None


def test_old_video_outage_and_current_profile_wait_are_both_recovered(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n)
    n = freeze(n + timedelta(seconds=20))
    history = [{'sequence': 101, 'started_seconds_ago': 60, 'ended_seconds_ago': 50},
               {'sequence': 102, 'started_seconds_ago': 20, 'ended_seconds_ago': 0}]
    status(w, n, confirmed=True, streaming=True, outages=history)
    confirm_video(w)
    assert state(w)['contract_ends_at'] == w['session']['contract_ends_at'] + timedelta(seconds=30)


def test_pending_reconfirmation_can_finish_in_its_own_new_generation(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n)
    n = freeze(n + timedelta(seconds=5))
    status(w, n, generation=9, screen_state='inconclusiva',
           profile_check=check(w, generation=9, status='inconclusivo'))
    status(w, freeze(n + timedelta(seconds=5)), confirmed=True, generation=9, streaming=True)
    confirm_video(w)
    assert state(w)['console_down_since'] is None
    assert state(w)['profile_generation'] == 9


def test_touching_history_is_one_union_even_when_sequences_repeat(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    history = [{'sequence': 201, 'started_seconds_ago': 40, 'ended_seconds_ago': 20},
               {'sequence': 202, 'started_seconds_ago': 20, 'ended_seconds_ago': 10}]
    proof = check(w, generation=9, at=(n-timedelta(seconds=10)).isoformat())
    status(w, n, confirmed=True, streaming=True, outages=history, profile_check=proof)
    status(w, freeze(n + timedelta(seconds=1)), confirmed=True, streaming=True,
           outages=[{**e, 'started_seconds_ago': e['started_seconds_ago']+1,
                     'ended_seconds_ago': e['ended_seconds_ago']+1} for e in history], profile_check=proof)
    assert state(w)['contract_ends_at'] == w['session']['contract_ends_at'] + timedelta(seconds=30)
    with tx() as conn:
        assert one(conn, 'select count(*) n from session_console_outages where session_id=%s', (w['session']['id'],))['n'] == 1


def test_same_valid_profile_proof_keeps_browser_grace_and_generation(playing, freeze):
    w = playing
    n = freeze(timeutil.now() + timedelta(minutes=5))
    status(w, n)
    end = freeze(n + timedelta(seconds=10))
    proof = check(w, generation=9, at=end.isoformat())
    status(w, end, confirmed=True, streaming=True, profile_check=proof)
    generation = state(w)['console_video_generation']
    status(w, freeze(end + timedelta(seconds=19)), confirmed=True, streaming=True, profile_check=proof)
    assert state(w)['console_agent_video_at'] == end
    assert state(w)['console_video_generation'] == generation
    assert state(w)['console_down_since'] is not None
    status(w, freeze(end + timedelta(seconds=20)), confirmed=True, streaming=True, profile_check=proof)
    # BUG-0040: sem video-ready não há crédito automático; o relógio segue parado.
    assert state(w)['console_down_since'] is not None
    assert state(w)['console_video_generation'] == generation
    assert state(w)['contract_ends_at'] == w['session']['contract_ends_at']
