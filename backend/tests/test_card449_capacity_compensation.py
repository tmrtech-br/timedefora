"""Card 449: compensação da falta de vídeo por lotação (banco exclusivo de testes)."""
from datetime import timedelta

from app.core import timeutil
from app.core.db import one, tx
from app.services import sessions
from conftest import at
from test_console_reconnect import active, confirm_video, observe, row


def capacity(sid, n, *episodes, streaming=True):
    """Resposta autenticada de status com os episódios do agente: (id, há quanto começou, há quanto acabou)."""
    sessions.apply_console_status(sid, {'session_active': True, 'session_id': str(sid), 'streaming': streaming,
        'seconds_without_video': 0 if streaming else 1,
        'capacity_outages': [{'episode': e, 'started_seconds_ago': start, 'ended_seconds_ago': end}
                             for e, start, end in episodes]}, n)


def outages(sid):
    with tx() as conn:
        return conn.execute('''select extract(epoch from ended_at-started_at) seconds, credited_seconds
            from session_console_outages where session_id=%s order by started_at''', (sid,)).fetchall()


def extension(sid):
    return (row(sid)['contract_ends_at'] - at(2, 8, 30)).total_seconds()


def test_35_seconds_without_video_return_35_seconds_only_once(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    capacity(sid, n, ('episodio-um', 10, None))
    assert extension(sid) == 0 and not outages(sid)  # aberto: ainda nada a creditar
    n = freeze(n + timedelta(seconds=25))
    capacity(sid, n, ('episodio-um', 35, 0))
    capacity(sid, n, ('episodio-um', 35, 0))  # repetição e reinício da API não duplicam
    assert extension(sid) == 35
    assert [(float(o['seconds']), o['credited_seconds']) for o in outages(sid)] == [(35, 35)]
    assert row(sid)['uncredited_seconds'] == 0 and row(sid)['console_down_since'] is None
    assert row(sid)['console_video_generation'] == 0  # não força o navegador a reconectar


def test_rounding_happens_on_the_whole_duration_without_tolerance_discount(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    capacity(sid, n, ('episodio-curto', 19.2, 0))
    assert extension(sid) == 20


def test_active_video_is_never_compensated(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    capacity(sid, n)  # aviso de lotação com vídeo direto preservado não gera episódio
    assert extension(sid) == 0 and not outages(sid)


def test_simultaneous_console_drop_is_not_paid_twice(world, freeze):
    api, rid, sid = active(world, freeze)
    start = freeze(at(2, 8, 5))
    observe(sid, start, seconds=0)                     # console cai em 0 s
    n = freeze(start + timedelta(seconds=20))
    capacity(sid, n, ('episodio-junto', 10, 0), streaming=False)   # lotação de 10 s a 20 s, console ainda caído
    assert extension(sid) == 0
    n = freeze(start + timedelta(seconds=30))
    observe(sid, n, streaming=True)
    confirm_video(api, sid)                            # queda do console: 30 s
    n = freeze(start + timedelta(seconds=45))
    capacity(sid, n, ('episodio-junto', 35, 0))        # o agente fecha a lotação em 45 s (10 s a 45 s)
    assert extension(sid) == 30                        # episódio já fechado em 20 s não se estende
    capacity(sid, n, ('episodio-depois', 25, 0))       # 20 s a 45 s: 10 s já pagos pela queda
    assert extension(sid) == 45
    assert sum(float(o['seconds']) for o in outages(sid)) == 45


def test_open_episode_survives_restart_and_counts_when_session_ends(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    capacity(sid, n, ('episodio-aberto', 30, None))
    with tx() as conn:  # o agente reiniciou: nenhum fim chega; a sessão termina 1 min depois
        s = one(conn, 'select * from game_sessions where id=%s', (sid,))
        freeze(n + timedelta(seconds=60))
        sessions.end_session(conn, s, 'user_ended')
    s = row(sid)
    assert s['uncredited_seconds'] == 30  # só o que o agente comprovou
    assert s['seconds_used'] == 6 * 60 - 30  # tempo sem vídeo não conta como jogado
    assert [float(o['seconds']) for o in outages(sid)] == [30]


def test_invalid_events_are_ignored(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    capacity(sid, n, ('x', 30, 0), ('episodio-ruim', -1, 0), ('episodio-ruim2', 10, 20),
             ('episodio-ruim3', float('nan'), 0), (123456789, 10, 0))
    assert extension(sid) == 0 and not outages(sid)


def test_quitting_after_refusal_on_first_entry_keeps_the_time(world, freeze, monkeypatch):
    real = sessions.get_adapter

    class RealConsole:  # join grava o estado de console real; o fluxo de vídeo segue no simulado
        simulated = False

        def __init__(self, method):
            self._adapter = real(method)

        def start_stream(self, ref, session_id):
            stream = self._adapter.start_stream(ref, session_id)
            stream.simulated = False
            return stream

        def __getattr__(self, name):
            return getattr(self._adapter, name)

    monkeypatch.setattr(sessions, 'get_adapter', RealConsole)
    api, rid, sid = active(world, freeze)
    first = row(sid)
    assert first['console_down_since'] == first['console_agent_video_at'] == first['first_connected_at']
    n = freeze(at(2, 8, 0) + timedelta(seconds=60))
    capacity(sid, n, ('episodio-entrada', 60, None))
    with tx() as conn:
        sessions.end_session(conn, one(conn, 'select * from game_sessions where id=%s', (sid,)), 'user_ended')
    ended = row(sid)
    assert (ended['uncredited_seconds'], ended['seconds_used']) == (60, 0)


def capacity_notes(sid):
    with tx() as conn:
        return conn.execute("""select details from session_events
            where session_id=%s and event_type='console_reconnected'""", (sid,)).fetchall()


def test_episode_entirely_before_first_video_creates_no_zero_credit(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    capacity(sid, n, ('episodio-antigo', 900, 800))
    assert extension(sid) == 0 and not outages(sid) and not capacity_notes(sid)


def record_notices(monkeypatch):
    from app.services import notifications
    sent = []
    monkeypatch.setattr(notifications, 'notify',
                        lambda conn, user, event, variables, **kw: sent.append((event, variables)))
    return sent


def test_flapping_under_one_second_is_ignored(world, freeze, monkeypatch):
    api, rid, sid = active(world, freeze)
    sent = record_notices(monkeypatch)
    n = freeze(at(2, 8, 5))
    flaps = [(f'episodio-flap{i}', 100 - i * 10, 100 - i * 10 - 0.2) for i in range(5)]
    capacity(sid, n, *flaps)
    capacity(sid, n, *flaps)
    assert extension(sid) == 0 and not outages(sid)
    assert not capacity_notes(sid) and not sent


def test_several_episodes_in_one_report_send_a_single_notice(world, freeze, monkeypatch):
    api, rid, sid = active(world, freeze)
    sent = record_notices(monkeypatch)
    n = freeze(at(2, 8, 5))
    capacity(sid, n, ('episodio-dez', 100, 90), ('episodio-cinco', 50, 45))
    assert extension(sid) == 15
    assert sent == [('console_reconnected', {'segundos': 15, 'perdidos': 0})]
