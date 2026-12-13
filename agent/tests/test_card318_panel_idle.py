"""O relógio e os transportes são locais: nenhum console ou rede real."""
import threading

import pytest

from test_post_session_connection import client_for
from test_psn_revisao import FlakyPsnLink
from test_job_isolation import target


@pytest.fixture
def panel(monkeypatch):
    import consoleagent.runtime as runtime
    timers = []

    class Timer:
        def __init__(self, seconds, callback, args):
            self.seconds, self.callback, self.args = seconds, callback, args
            self.at = clock[0] + seconds
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass  # callback já despachado continua podendo executar

    clock = [0]
    monkeypatch.setattr(runtime.threading, 'Timer', Timer)
    link = FlakyPsnLink(0)
    app, call = client_for(link)
    call('health')
    rt = app.state.runtimes['c1']
    job = rt.start_job(target(), 'connect')
    job.thread.join(2)
    assert job.state == 'ok' and link.running
    return rt, link, call, timers, clock


def test_sequential_tests_renew_idle_window_and_ignore_dispatched_callback(panel, monkeypatch):
    from consoleagent import server
    rt, link, call, timers, clock = panel
    assert timers[-1].seconds == 120
    old = timers[-1]
    clock[0] = 20
    assert clock[0] < old.at

    def test(*args):
        # Callback de outra thread deve aguardar e revalidar sua posse.
        thread = threading.Thread(target=lambda: old.callback(*old.args))
        thread.start()
        threads.append(thread)
        assert rt._idle_release_timer is None
        assert link.running
        return {'ok': True}

    threads = []
    monkeypatch.setattr(server, '_test_video_audio', test)
    monkeypatch.setattr(server, '_test_controls', test)
    assert call('test/video-audio')['ok']
    clock[0] += 20
    assert call('test/controls')['ok']
    for thread in threads:
        thread.join(2)
        assert not thread.is_alive()
    assert link.running
    assert timers[-1].at == 160
    clock[0] = timers[-1].at
    assert timers[-1].callback(*timers[-1].args)
    assert not link.running
    assert 'expirou por inatividade' in call('test/controls')['message']
    job = rt.start_job(target(), 'connect')
    job.thread.join(2)
    assert link.running and not rt.panel_connection_expired


@pytest.mark.parametrize('action', ['test/video-audio', 'test/controls'])
def test_exception_rearms_timer(panel, monkeypatch, action):
    from consoleagent import server
    rt, link, call, timers, clock = panel
    def fail(*args):
        raise RuntimeError('simulado')
    monkeypatch.setattr(server, '_test_video_audio' if action.endswith('video-audio') else '_test_controls', fail)
    before = timers[-1]
    with pytest.raises(RuntimeError, match='simulado'):
        call(action)
    assert timers[-1] is not before
    assert link.running


@pytest.mark.parametrize('action', ['test/video-audio', 'test/controls'])
def test_player_blocks_tests_and_old_timer(panel, action):
    rt, link, call, timers, clock = panel
    rt.session_id = 'player'
    assert not call(action)['ok']
    timers[-1].callback(*timers[-1].args)
    assert link.running and rt.session_id == 'player'


@pytest.mark.parametrize('action', ['test/video-audio', 'test/controls'])
def test_paid_preparation_blocks_tests_and_stale_timer(panel, action):
    rt, link, call, timers, clock = panel
    old = timers[-1]
    rt.job.protected = True
    assert not call(action)['ok']
    assert not old.callback(*old.args)
    assert link.running and rt.job.is_protected()
