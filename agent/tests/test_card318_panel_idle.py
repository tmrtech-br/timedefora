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
    assert not link.running
    assert rt._idle_release_timer is None
    assert not rt.panel_connection_expired
    assert 'encerrada após o teste de controles' in call('test/controls')['message']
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
    if action == 'test/controls':
        assert not link.running and rt._idle_release_timer is None
        assert rt.panel_controls_completed and not rt.panel_connection_expired
    else:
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


def test_video_audio_renews_window_then_idle_expires(panel, monkeypatch):
    from consoleagent import server
    rt, link, call, timers, clock = panel
    monkeypatch.setattr(server, '_test_video_audio', lambda *args: {'ok': True})
    clock[0] = 20
    assert call('test/video-audio')['ok']
    assert link.running and timers[-1].at == 140
    clock[0] = timers[-1].at
    assert timers[-1].callback(*timers[-1].args)
    assert not link.running
    assert 'expirou por inatividade' in call('test/controls')['message']


@pytest.mark.parametrize('already_connected', [False, True])
def test_direct_bringup_resets_panel_close_reason(panel, already_connected):
    from consoleagent.runtime import Job
    rt, link, call, timers, clock = panel
    rt._cancel_idle_release()
    link._on = already_connected
    rt.panel_connection_expired = rt.panel_controls_completed = True
    rt._bringup(target(), Job('connect', None))
    assert link.running
    assert not rt.panel_connection_expired and not rt.panel_controls_completed
    link._on = False  # queda posterior não deve ser confundida com ociosidade
    message = call('test/video-audio')['message']
    assert 'expirou' not in message and 'encerrada após' not in message


@pytest.mark.parametrize('ok', [False, True])
def test_controls_releases_immediately_for_every_result(panel, monkeypatch, ok):
    from consoleagent import server
    rt, link, call, timers, clock = panel
    monkeypatch.setattr(server, '_test_controls', lambda *args: {'ok': ok})
    assert call('test/controls')['ok'] is ok
    assert not link.running and rt._idle_release_timer is None
    assert rt.panel_controls_completed and not rt.panel_connection_expired
    assert 'encerrada após o teste de controles' in call('test/video-audio')['message']


def test_controls_failed_close_warns_and_retries(panel, monkeypatch):
    from consoleagent import server
    rt, link, call, timers, clock = panel
    monkeypatch.setattr(server, '_test_controls', lambda *args: {'ok': True})
    monkeypatch.setattr(rt.d, 'sleep', lambda seconds: None)
    stop = link.stop
    monkeypatch.setattr(link, 'stop', lambda: None)
    # Regra do dono: controle aprovado continua aprovado; o encerramento vira aviso.
    response = call('test/controls')
    assert response['ok'] and response['data']['close_warning'] is True
    assert response['message'] == 'A conexão não encerrou a tempo.'
    assert link.running and rt._idle_release_timer is timers[-1]
    assert not rt.panel_controls_completed and not rt.panel_connection_expired
    monkeypatch.setattr(link, 'stop', stop)
    assert timers[-1].callback(*timers[-1].args)
    assert not link.running
