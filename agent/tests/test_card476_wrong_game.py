"""Card 476: só libera com tela de jogo e presença PSN igual ao código da reserva. Presença e IA simuladas."""
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from consoleagent import ps5_recovery, presence_app
from consoleagent.presence import Presence
from consoleagent.ps5_recovery import verify_recovery
from consoleagent.runtime import ConsoleRuntime

GAME, OTHER = ('game', 'high'), ('other', 'high')
CODE, WRONG = 'PPSA00001', 'PPSA99999'


def run(readings, titles, reopen=True, before='before'):
    readings, titles, calls = iter(readings), iter(titles), []
    result = verify_recovery(before, lambda: 'frame', lambda _: next(readings),
                             lambda: calls.append('reopen') or reopen, lambda: True, lambda: True,
                             check_title=lambda: next(titles))
    return result, calls


def test_right_game_confirms_without_reopening():
    assert run([GAME, GAME], ['same']) == ('confirmed', [])


def test_wrong_game_reopens_the_booked_one_without_extra_ai_call():
    assert run([GAME, GAME], ['different', 'same', 'same']) == ('confirmed', ['reopen'])


@pytest.mark.parametrize('reopen', [True, False])
def test_wrong_game_that_cannot_be_corrected(reopen):
    assert run([GAME], ['different', 'different'], reopen) == ('wrong_game', ['reopen'])


@pytest.mark.parametrize('first,before', [(None, 'before'), (('uncertain', 'low'), 'before'), (None, None)])
def test_ai_failure_or_missing_frame_still_checks_the_title(first, before):
    result, calls = run([first] if before else [], ['different', 'different'], before=before)
    assert result == 'wrong_game' and calls == ['reopen']


def test_ai_error_on_the_right_game_keeps_current_behaviour():
    assert run([None], ['same']) == ('failed', [])


def test_wrong_game_seen_after_reopening_from_a_menu():
    assert run([GAME, OTHER, OTHER, None], ['same', 'different']) == ('wrong_game', ['reopen'])


def test_unknown_presence_keeps_current_behaviour():
    assert run([GAME, GAME], ['unknown']) == ('confirmed', [])
    assert run([GAME, OTHER, OTHER, GAME], ['same', 'unknown']) == ('confirmed', ['reopen'])
    assert run([GAME, GAME], ['different', 'unknown', 'unknown']) == ('confirmed', ['reopen'])


def test_proven_wrong_game_and_refused_reopen_is_not_released():
    assert run([GAME], ['different', 'unknown'], reopen=False) == ('wrong_game', ['reopen'])


def worker(monkeypatch, presences, *, reopen=True, setup=None):
    """Roteiro completo do agente com presença simulada: nunca chama a Sony nem o console."""
    class Link:
        running = True
        counter = 0
        @property
        def last_video_at(self):
            self.counter += 1
            return self.counter
        def frame(self):
            return SimpleNamespace(ok=True, image=Image.new('RGB', (8, 8), 'blue'))
    queue = list(presences)
    class App:
        def __init__(self, account): pass
        def read(self):
            item = queue.pop(0) if len(queue) > 1 else queue[0]
            if item == 'offline':
                return Presence(False, '', '', 'psn_app')
            return None if item is None else Presence(True, item, 'Jogo', 'psn_app')
    monkeypatch.setattr(presence_app, 'AppPresence', App)
    monkeypatch.setattr(ps5_recovery, 'classify_frame', lambda *a: GAME)
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock = threading.RLock()
    rt.d = SimpleNamespace(link=Link())
    rt.cfg = SimpleNamespace(ps5_app_presence_enabled=True, ps5_cloud_launch_enabled=True)
    rt.session_id, rt._retired_sessions, rt.job = 's', {}, None
    rt._reopen_attempts, rt._reopen_last_at = 0, 0.0
    events = []
    rt._job_event = lambda action, **kw: events.append(action)
    target = SimpleNamespace(platform='PS5', psn_account_id='123')
    guard = {'session': 's', 'sequence': 1, 'state': 'checking', 'stop': threading.Event(),
             'connected': threading.Event(), 'target': target, 'title': CODE,
             'deadline': time.monotonic() + 120}
    guard['connected'].set()
    monkeypatch.setattr(guard['stop'], 'wait', lambda seconds: guard['stop'].is_set())
    rt._screen_recovery = guard
    calls = []
    rt._reopen_ps5_on_request = lambda *a, **kw: calls.append(1) or reopen
    if setup:
        setup(rt, guard)
    rt._run_screen_recovery(guard, Image.new('RGB', (8, 8), 'red'))
    if guard.get('timer'):
        guard['timer'].cancel()
    return rt, guard, calls, events


def test_worker_two_readings_prove_wrong_game_and_keep_it_blocked(monkeypatch):
    rt, guard, calls, _ = worker(monkeypatch, [WRONG], reopen=False)
    assert guard['state'] == 'wrong_game' and calls == [1]
    assert rt._title_report() == {'ps5_wrong_game': 's'}
    rt._release_screen_recovery(guard)
    assert guard['state'] == 'wrong_game'   # prazo ou nova chamada não solta


def test_worker_single_different_reading_is_not_proof(monkeypatch):
    rt, guard, calls, _ = worker(monkeypatch, [WRONG, CODE])
    assert guard['state'] == 'confirmed' and calls == [] and rt._title_report() == {}


@pytest.mark.parametrize('answer', [None, 'offline'])
def test_worker_three_tries_without_answer_release_and_warn_support(monkeypatch, answer):
    rt, guard, calls, events = worker(monkeypatch, [answer, answer, answer, WRONG])
    assert guard['state'] == 'confirmed' and calls == []
    assert rt._title_report() == {'ps5_title_unverified': True}
    assert 'ps5_screen_recovery.title_unverified' in events


def test_worker_answer_on_the_third_try_still_confirms(monkeypatch):
    rt, guard, _, _ = worker(monkeypatch, [None, None, CODE])
    assert guard['state'] == 'confirmed' and rt._title_report() == {}


def test_reservation_without_title_keeps_current_behaviour(monkeypatch):
    rt, guard, _, _ = worker(monkeypatch, [WRONG])
    guard['title'] = ''
    assert rt._title_check(guard, lambda: True) is None


def expired_guard(monkeypatch, **extra):
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.session_id, rt.job, link._on = 's', None, True
    rt._screen_recovery = {'session': 's', 'state': 'reopening', **extra, 'deadline': time.monotonic() - 1,
                           'stop': threading.Event(), 'connected': threading.Event()}
    calls = []
    monkeypatch.setattr(rt, 'ensure_pad', lambda: SimpleNamespace(apply=lambda command: calls.append(command)))
    rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})
    return rt, calls


def test_timeout_with_proven_wrong_game_does_not_release_the_pad(monkeypatch):
    rt, calls = expired_guard(monkeypatch, wrong_title=True)
    assert rt._screen_recovery['state'] == 'wrong_game' and calls == []


def test_timeout_before_the_title_check_releases_and_warns_support(monkeypatch):
    rt, calls = expired_guard(monkeypatch, title_required=True, video_back=True)
    assert rt._screen_recovery['state'] == 'released' and len(calls) == 1
    assert rt._title_report() == {'ps5_title_unverified': True}


def test_leaving_in_the_middle_of_the_check_restarts_it(monkeypatch):
    rt, guard, _, _ = worker(monkeypatch, [CODE])
    guard.update(state='checking', title_required=True, title_ok=False)
    guard['stop'].set()   # revoke: o jogador saiu
    started = []
    monkeypatch.setattr(threading.Thread, 'start', lambda self: started.append(self.name))
    monkeypatch.setattr(threading.Timer, 'start', lambda self: None)
    rt._resume_title_check(guard)
    assert started == ['ps5-screen-recovery']
    assert rt._screen_recovery is not guard and not rt._screen_recovery['stop'].is_set()


def test_deadline_while_the_player_is_away_does_not_skip_the_check(monkeypatch):
    rt, guard, _, _ = worker(monkeypatch, [CODE])
    guard.update(state='checking', title_required=True, title_ok=False)
    guard['stop'].set()
    rt._screen_recovery_timeout(guard)
    assert guard['state'] == 'checking'


def test_player_leaving_during_the_correction_does_not_end_the_session(monkeypatch):
    rt, guard, _, _ = worker(monkeypatch, [CODE])
    guard.update(state='reopening', title_required=True, title_ok=False, wrong_title=True)
    guard['stop'].set()   # revoke: saiu ou recarregou a página no meio da reabertura
    rt._screen_recovery_timeout(guard)
    assert guard['state'] == 'reopening' and rt._title_report() == {}
    started = []
    monkeypatch.setattr(threading.Thread, 'start', lambda self: started.append(self.name))
    monkeypatch.setattr(threading.Timer, 'start', lambda self: None)
    rt._resume_title_check(guard)
    assert started == ['ps5-screen-recovery'] and rt._screen_recovery['wrong_title'] is True


def test_quick_return_waits_for_the_aborted_reopen_before_trying_again(monkeypatch):
    seen = []

    def setup(rt, guard):
        rt._exit_reopening = True
        def wait(seconds):
            if seconds == 1:
                rt._exit_reopening = False
            return False
        guard['stop'].wait = wait
        rt._reopen_ps5_on_request = lambda *a, **kw: seen.append(rt._exit_reopening) or False

    worker(monkeypatch, [WRONG], setup=setup)
    assert seen == [False]


def test_agent_metrics_endpoint_reports_wrong_game(monkeypatch):
    from fastapi.testclient import TestClient
    from consoleagent import server
    from test_agent import H, cfg

    class Stub(server.ConsoleRuntime):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.session_id = 's'
            self._screen_recovery = {'session': 's', 'state': 'wrong_game'}

    monkeypatch.setattr(server, 'ConsoleRuntime', Stub)
    client = TestClient(server.create_app(cfg(ps5_recovery_ai_enabled=True, ps5_disconnect_events_enabled=True)))
    response = client.post('/v1/consoles/x/metrics', json={'session_id': 's'}, headers=H)
    assert response.status_code == 200 and response.json()['ps5_screen_recovery'] == 'wrong_game'
