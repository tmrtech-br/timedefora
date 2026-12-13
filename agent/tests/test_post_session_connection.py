import pytest
from fastapi.testclient import TestClient
from consoleagent.runtime import Deps
from consoleagent.server import create_app
from test_psn_revisao import FlakyPsnLink, cfg
from test_job_isolation import runtime, target


def client_for(link):
    app = create_app(cfg(), deps=Deps(link=link))
    client = TestClient(app)
    def call(action, **body):
        return client.post('/v1/consoles/c1/' + action, headers={'Authorization': 'Bearer t'}, json=body).json()
    return app, call


@pytest.mark.parametrize('keep', [False, True])
def test_session_end_releases_remote_even_when_console_stays_awake(keep):
    link = FlakyPsnLink(0)
    link._on = True
    app, call = client_for(link)
    assert call('stream/start', session_id='s1')['ok']
    assert call('stream/stop', session_id='s1', keep_connected=keep)['ok']
    assert not link.running
    assert call('stream/status')['data']['remote_connected'] is False


def test_continuation_revoke_keeps_connection_and_accepts_successor():
    """BUG-0085: só revogar a sessão anterior deixa o console conectado para a sucessora."""
    link = FlakyPsnLink(0)
    link._on = True
    app, call = client_for(link)
    assert call('stream/start', session_id='s1')['ok']
    assert call('input/revoke', session_id='s1')['ok']
    assert link.running
    assert call('stream/start', session_id='s2')['ok']
    assert link.running


def test_panel_controls_schedules_release_even_when_test_fails():
    link = FlakyPsnLink(0)
    link._on = True
    app, call = client_for(link)
    assert not call('test/controls')['ok']
    rt = app.state.runtimes['c1']
    assert link.running and rt._idle_release_timer is not None
    rt.release_unowned_connection(rt.job)
    assert not link.running


@pytest.mark.parametrize('failure', ['unconfirmed', 'exception'])
def test_failed_stop_is_reported_and_status_remains_connected(monkeypatch, failure):
    link = FlakyPsnLink(0)
    link._on = True
    app, call = client_for(link)
    assert call('stream/start', session_id='s1')['ok']
    def fail_stop():
        if failure == 'exception':
            raise RuntimeError('falha de transporte simulada')
    monkeypatch.setattr(link, 'stop', fail_stop)
    assert not call('stream/stop', session_id='s1')['ok']
    assert call('stream/status')['data']['remote_connected'] is True


def test_idle_timeout_preserves_new_paid_preparation_and_active_session(monkeypatch):
    rt, link = runtime(monkeypatch)
    old = rt.start_job(target(), 'connect')
    paid = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    rt.release_unowned_connection(old)
    assert rt.job is paid and link.running
    rt.release_unowned_connection(paid)
    assert link.running
    assert rt.start_session('s1')[0]
    rt.release_unowned_connection(paid)
    assert link.running and rt.session_id == 's1'


def test_panel_timeout_and_agent_restart_have_no_stale_remote_state(monkeypatch):
    rt, link = runtime(monkeypatch)
    job = rt.start_job(target(), 'connect')
    rt.release_unowned_connection(job)
    assert not link.running
    app, call = client_for(FlakyPsnLink(0))
    assert call('stream/status')['data']['remote_connected'] is False
    assert call('stream/stop', session_id='old-session')['ok']

@pytest.mark.parametrize('next_reservation', [False, True])
@pytest.mark.parametrize('stop_ok', [False, True, 'paid', 'session'])
def test_api_cleanup_requests_release_and_retries_unconfirmed_stop(monkeypatch, next_reservation, stop_ok):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from app.gamebridge.contract import ConsoleRef
    from app.services import sessions

    session = dict(id='s1', console_id='c1', reservation_id='r1', agent_cleanup_attempt_until='lease')
    finished = []
    class Connection:
        def execute(self, sql, args=()):
            if sql.startswith('select console_id'):
                row = session
            elif 'returning *' in sql:
                row = session
            else:
                row = None
            if 'set agent_cleanup_pending=false' in sql:
                finished.append(True)
            return SimpleNamespace(fetchone=lambda: row)
    @contextmanager
    def transaction():
        yield Connection()
    calls = []
    audit = []
    if isinstance(stop_ok, str):
        _, _, stop_call = successor_during_stop(monkeypatch, stop_ok)
    def stop_stream(*args, **kwargs):
        calls.append(kwargs)
        if isinstance(stop_ok, str):
            return SimpleNamespace(**stop_call('stream/stop', session_id='s1', **kwargs))
        return SimpleNamespace(ok=stop_ok)
    adapter = SimpleNamespace(revoke_input=lambda *a: None, stop_stream=stop_stream)
    monkeypatch.setattr(sessions, 'tx', transaction)
    monkeypatch.setattr(sessions, 'console_ref', lambda *a: ConsoleRef(
        console_id='c1', platform_code='PS5', method='remote_play_native'))
    monkeypatch.setattr(sessions, 'get_adapter', lambda *a: adapter)
    monkeypatch.setattr(sessions.agent_audit, 'record', lambda conn, action, *a, **kw: audit.append(action))
    monkeypatch.setattr(sessions.console_power, '_busy', lambda *a: False)
    monkeypatch.setattr(sessions, 'should_standby', lambda *a: not next_reservation)
    monkeypatch.setattr(sessions.console_power, 'keep_connected_for_next', lambda *a: next_reservation)
    sessions._cleanup_agent('s1')
    assert calls == [dict(standby=not next_reservation, keep_connected=False)]
    expected_ok = stop_ok is not False
    assert bool(finished) is expected_ok
    assert ('agent.stop.failed' in audit) is not expected_ok
    assert ('agent.stop.finished' in audit) is expected_ok


def test_panel_timeout_is_scheduled_and_failed_close_retries(monkeypatch):
    import consoleagent.runtime as module
    timers = []
    class Timer:
        def __init__(self, seconds, callback, args):
            self.seconds, self.callback, self.args = seconds, callback, args
            timers.append(self)
        def start(self):
            pass
    monkeypatch.setattr(module.threading, 'Timer', Timer)
    rt, link = runtime(monkeypatch)
    job = rt.start_job(target(), 'connect')
    assert timers[0].seconds == 120
    original = link.stop
    monkeypatch.setattr(link, 'stop', lambda: None)
    assert timers[0].callback(*timers[0].args) is False
    assert link.running and len(timers) == 2
    monkeypatch.setattr(link, 'stop', original)
    assert timers[1].callback(*timers[1].args)
    assert not link.running

@pytest.mark.parametrize('action', ['disconnect', 'test/controls', 'stream/stop'])
def test_panel_and_old_cleanup_do_not_interrupt_paid_preparation(monkeypatch, action):
    link = FlakyPsnLink(0)
    app, call = client_for(link)
    call('health')
    rt = app.state.runtimes['c1']
    monkeypatch.setattr(rt, '_open_game', lambda t, j, g: 'aberto')
    job = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    response = call(action, session_id='old-session')
    if action == 'stream/stop':
        assert response['ok']
    assert link.running and rt.job is job and job.is_protected()


def test_restarted_agent_reconnects_active_session_and_ignores_old_stop(monkeypatch):
    rt, link = runtime(monkeypatch)
    # Runtime novo, sem job nem conexão herdados; a API reenvia a sessão vigente.
    assert rt.job is None and not link.running
    assert not rt.start_stream(target(), 'current')[0]  # inicia a conexão
    rt.job.thread.join(3)
    assert rt.start_stream(target(), 'current')[0]     # API repete após conectar
    assert link.running and rt.session_id == 'current'
    rt.revoke('old-session')
    rt.release_unowned_connection(rt.job)
    assert link.running and rt.session_id == 'current'
    rt.revoke('current')
    rt.disconnect_if_idle()


def successor_during_stop(monkeypatch, successor):
    """Sucessor assume ap?s as verifica??es iniciais, antes da tentativa de desconex?o."""
    link = FlakyPsnLink(0)
    link._on = True
    app, call = client_for(link)
    assert call('stream/start', session_id='s1')['ok']
    rt = app.state.runtimes['c1']
    original = rt.disconnect_if_idle
    monkeypatch.setattr(rt, '_open_game', lambda t, j, g: 'aberto')
    def disconnect():
        if successor == 'paid':
            assert rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'}).is_protected()
        else:
            assert rt.start_session('s2')[0]
        return original()
    monkeypatch.setattr(rt, 'disconnect_if_idle', disconnect)
    return rt, link, call


@pytest.mark.parametrize('successor', ['paid', 'session'])
def test_stop_acknowledges_successor_that_assumes_during_cleanup(monkeypatch, successor):
    rt, link, call = successor_during_stop(monkeypatch, successor)
    response = call('stream/stop', session_id='s1')
    assert response['ok']
    assert response['state'] == 'streaming'
    assert 'Outro trabalho' in response['message']
    assert link.running and link.stops == 0
    assert rt.job.is_protected() if successor == 'paid' else rt.session_id == 's2'
