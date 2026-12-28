"""Concessões centrais simuladas: nenhum console, PSN ou credencial real."""
import time
from uuid import uuid4

import pytest

from consoleagent.operational_lease import LeaseGuard, LeaseRejected


def grant(generation=1, **changes):
    return dict(generation=generation, console_id='console', agent_id='agent', version=1,
                binding='b'*64,
                resources=['physical:' + str(uuid4()), 'sony:' + 'a'*64],
                expires_at=time.time()+60, **changes)


def test_local_process_lock_and_generation_fencing(tmp_path):
    first, second = LeaseGuard(tmp_path), LeaseGuard(tmp_path)
    old = grant()
    first.accept(old)
    old_validator = first.validator('console')
    assert old_validator()
    with pytest.raises(LeaseRejected):
        second.accept({**old, 'generation': 2})
    first.finish(old, confirmed=True)
    assert not old_validator()
    new = {**old, 'generation': 2}
    second.accept(new)
    assert not old_validator()
    with pytest.raises(LeaseRejected):
        second.accept(old, cleanup=True)
    assert not second.finish(old, confirmed=True)
    second.finish(new, confirmed=True)
    # Reinício do agente preserva o fence em disco.
    with pytest.raises(LeaseRejected):
        LeaseGuard(tmp_path).accept(old)


def test_expired_requires_cleanup_and_never_releases_on_failure(tmp_path):
    guard = LeaseGuard(tmp_path)
    old = grant()
    guard.accept(old)
    expired = {**old, 'expires_at': time.time()-1}
    with pytest.raises(LeaseRejected):
        guard.accept(expired)
    guard.accept(expired, cleanup=True)
    assert not guard.finish(expired, confirmed=False)
    with pytest.raises(LeaseRejected):
        guard.accept({**old, 'generation': 2})
    assert guard.finish(expired, confirmed=True)


def test_cleanup_receipt_survives_lost_response_and_restart(tmp_path):
    guard = LeaseGuard(tmp_path)
    old = grant()
    guard.accept(old)
    assert guard.finish(old, confirmed=True)
    restarted = LeaseGuard(tmp_path)
    assert restarted.completed(old)
    assert not restarted.completed({**old, 'binding': 'c'*64})
    restarted.accept({**old, 'generation': 2})
    assert not restarted.completed(old)
    restarted.finish({**old, 'generation': 2}, confirmed=True)


def test_scoped_preparation_receipt_survives_restart_and_rejects_other_scope(tmp_path):
    guard = LeaseGuard(tmp_path)
    old = grant()
    scope = {'reservation_id': 'reservation', 'attempt': 3}
    guard.accept(old)
    assert guard.finish(old, confirmed=True, preparation=scope)
    restarted = LeaseGuard(tmp_path)
    assert restarted.completed(old, preparation=scope)
    assert not restarted.completed(old, preparation={'reservation_id': 'other', 'attempt': 3})
    assert not restarted.completed(old, preparation={'reservation_id': 'reservation', 'attempt': 4})
    assert not restarted.completed({**old, 'generation': 2}, preparation=scope)


def test_unscoped_completed_fence_can_bind_exact_cleanup_once(tmp_path):
    guard = LeaseGuard(tmp_path)
    old = grant()
    scope = {'reservation_id': 'reservation', 'attempt': 3}
    guard.accept(old)
    assert guard.finish(old, confirmed=True)
    assert guard.confirm_preparation_after_unscoped_cleanup(old, scope)
    assert LeaseGuard(tmp_path).completed(old, preparation=scope)
    assert not guard.confirm_preparation_after_unscoped_cleanup(old, {**scope, 'attempt': 4})


def test_restart_cannot_replace_binding_of_same_generation(tmp_path):
    guard = LeaseGuard(tmp_path)
    old = grant()
    guard.accept(old)
    guard.slots['console']['stack'].close()  # queda do processo: SO soltou os handles
    restarted = LeaseGuard(tmp_path)
    with pytest.raises(LeaseRejected):
        restarted.accept({**old, 'binding': 'c'*64}, cleanup=True)
    restarted.accept(old, cleanup=True)
    assert restarted.finish(old, confirmed=True)


@pytest.fixture
def agent(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from consoleagent import server
    from consoleagent.runtime import Deps
    from test_psn_revisao import FlakyPsnLink, cfg
    guard = LeaseGuard(tmp_path)
    monkeypatch.setattr(server, 'LeaseGuard', lambda: guard)
    link = FlakyPsnLink(0)
    app = server.create_app(cfg(), deps=Deps(link=link))
    current = grant()
    physical = next(k.removeprefix('physical:') for k in current['resources'] if k.startswith('physical:'))
    body = {'method': 'remote_play_native', 'target': {'platform_code': 'PS5', 'route': 'lan',
            'physical_device_id': physical}, 'operational_lease': current}
    with TestClient(app) as client:
        def command(action, payload=None, console='console', token='t'):
            return client.post(f'/v1/consoles/{console}/{action}', json=payload or body,
                               headers={'Authorization': 'Bearer ' + token})
        yield app, guard, link, current, body, command
        # Ambiente isolado: somente após parar o dublê de transporte.
        for slot in list(guard.slots.values()):
            link.stop()
            guard.finish(slot['grant'], confirmed=True)


def test_http_generations_cleanup_failure_retry_and_late_stop(agent):
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    r = app.state.runtimes['console']
    r.session_id, link._on = 'player', True
    failed = command('disconnect')
    assert not failed.json()['ok'] and 'operational_cleanup' not in failed.json()['data']
    assert guard.live('console')
    guard.slots['console']['deadline'] = time.monotonic()-1
    with pytest.raises(PermissionError):
        r.input('player', {})
    assert not r.media_allowed('player', 0)
    cleaned = command('disconnect')
    assert cleaned.json()['data']['operational_cleanup']['generation'] == old['generation']
    assert not link.running and r.session_id is None
    stops = link.stops
    assert command('disconnect').json() == cleaned.json() | {'message': 'Limpeza já confirmada.'}
    assert link.stops == stops
    new_body = {**body, 'operational_lease': {**old, 'generation': 2}}
    assert command('stream/status', new_body).status_code == 200
    r.session_id, link._on = 'successor', True
    assert command('disconnect').status_code == 409
    assert link.stops == stops and r.session_id == 'successor'


def test_unleased_scoped_receipt_auth_retry_and_replay(agent):
    app, guard, link, old, body, command = agent
    unleased = {k: v for k, v in body.items() if k != 'operational_lease'}
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    prepare = {**unleased, 'preparation_receipt_scope': scope,
               'game': {'slug': 'example', 'reservation_id': 'reservation'}}
    assert command('console/prepare', prepare, token='wrong').status_code == 401
    assert command('console/prepare', prepare).status_code == 200
    cleanup = {**unleased, 'preparation_receipt_scope': scope, 'preparation_only': True,
               'reservation_id': 'reservation', 'session_id': '', 'standby': False}
    wrong = {**cleanup, 'preparation_receipt_scope': {**scope, 'attempt': 2}}
    assert command('stream/stop', wrong).status_code == 409
    response = command('stream/stop', cleanup)
    assert response.status_code == 200 and response.json()['data']['preparation_cleanup'] == scope
    assert command('stream/stop', cleanup).json()['data']['preparation_cleanup'] == scope
    assert command('console/prepare', prepare).status_code == 409
    from fastapi.testclient import TestClient
    from consoleagent import server
    from consoleagent.runtime import Deps
    from test_psn_revisao import FlakyPsnLink, cfg
    restarted = server.create_app(cfg(), deps=Deps(link=FlakyPsnLink(0)))
    with TestClient(restarted) as client:
        repeated = client.post('/v1/consoles/console/stream/stop', json=cleanup,
                               headers={'Authorization': 'Bearer t'})
        assert repeated.json()['data']['preparation_cleanup'] == scope


def test_scoped_retry_after_unscoped_cleanup_requires_idle_runtime(agent):
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    assert command('disconnect').json()['data']['operational_cleanup']['generation'] == old['generation']
    scoped = {**body, 'preparation_only': True, 'reservation_id': 'reservation',
              'preparation_attempt': 3, 'session_id': '', 'standby': False}
    app.state.runtimes['console'].session_id = 'successor'
    assert command('stream/stop', scoped).status_code == 409
    app.state.runtimes['console'].session_id = None
    response = command('stream/stop', scoped)
    assert response.json()['data']['operational_cleanup']['preparation'] == {'reservation_id': 'reservation', 'attempt': 3}
    assert command('stream/stop', {**scoped, 'preparation_attempt': 4}).status_code == 409


def test_restart_without_completed_receipt_stays_blocked(agent):
    from fastapi.testclient import TestClient
    from consoleagent import server
    from consoleagent.runtime import Deps
    from test_psn_revisao import FlakyPsnLink, cfg
    app, guard, link, old, body, command = agent
    unleased = {k: v for k, v in body.items() if k != 'operational_lease'}
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    assert command('console/prepare', {**unleased, 'preparation_receipt_scope': scope,
                   'game': {'slug': 'example', 'reservation_id': 'reservation'}}).status_code == 200
    cleanup = {**unleased, 'preparation_receipt_scope': scope, 'preparation_only': True,
               'reservation_id': 'reservation', 'session_id': '', 'standby': False}
    restarted = server.create_app(cfg(), deps=Deps(link=FlakyPsnLink(0)))
    with TestClient(restarted) as client:
        result = client.post('/v1/consoles/console/stream/stop', json=cleanup,
                             headers={'Authorization': 'Bearer t'})
        assert result.status_code == 409
        successor_scope = {'console_id': 'console', 'reservation_id': 'successor', 'attempt': 1}
        successor = {**unleased, 'preparation_receipt_scope': successor_scope,
                     'game': {'slug': 'other', 'reservation_id': 'successor'}}
        blocked = client.post('/v1/consoles/console/console/prepare', json=successor,
                              headers={'Authorization': 'Bearer t'})
        assert blocked.status_code == 409
        assert blocked.json()['not_started'] is True
        assert blocked.json()['attempt_scope'] == successor_scope
        assert blocked.json()['blocking_reservation_id'] == 'reservation'
        # Simula queda do processo anterior, que libera os handles do SO.
        for held in app.state.preparation_receipts._holds.values():
            held.close()
        app.state.preparation_receipts._holds.clear()
        manual = client.post('/v1/consoles/console/stream/stop',
                             json={**cleanup, 'preparation_manual_resolution': True},
                             headers={'Authorization': 'Bearer t'})
        assert manual.json()['data']['preparation_manual_resolution'] == scope
        assert 'preparation_cleanup' not in manual.json()['data']
        late = client.post('/v1/consoles/console/console/prepare',
                           json={**unleased, 'preparation_receipt_scope': scope,
                                 'game': {'slug': 'example', 'reservation_id': 'reservation'}},
                           headers={'Authorization': 'Bearer t'})
        assert late.status_code == 409
        assert client.post('/v1/consoles/console/console/prepare', json=successor,
                           headers={'Authorization': 'Bearer t'}).status_code == 200


def test_unleased_recovery_same_reservation_preserves_fence(agent, monkeypatch):
    from consoleagent import server
    from consoleagent.runtime import Job, Target
    app, guard, link, old, body, command = agent
    unleased = {k: v for k, v in body.items() if k != 'operational_lease'}
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    prepare = {**unleased, 'preparation_receipt_scope': scope,
               'game': {'slug': 'example', 'reservation_id': 'reservation'}}
    assert command('console/prepare', prepare).status_code == 200
    runtime = app.state.runtimes['console']
    runtime.cfg.screen_guard_enabled = True
    monkeypatch.setattr(server, 'target_from', lambda *args: Target('console', 'lan', None, 'PS5', '', ''))
    runtime.session_id = 'session'
    runtime.job = None
    launches = []
    def launch(*args, **kwargs):
        launches.append(args)
        return Job('prepare', 'example', 'running')
    monkeypatch.setattr(runtime, '_launch', launch)
    recovery = {**unleased, 'game': {'slug': 'example', 'reservation_id': 'reservation',
                                    'recovery_session_id': 'session', 'profile_generation_floor': 0}}
    assert command('console/prepare', recovery, token='wrong').status_code == 401
    assert command('console/prepare', {**recovery, 'game': {**recovery['game'],
                   'reservation_id': 'other'}}).status_code == 409
    wrong_session = {**recovery, 'game': {**recovery['game'], 'recovery_session_id': 'other'}}
    rejected = command('console/prepare', wrong_session)
    assert rejected.status_code == 200, rejected.json()
    assert rejected.json()['state'] == 'error'
    assert not launches
    assert command('console/prepare', recovery).json()['data']['running'] is True
    assert len(launches) == 1
    physical = unleased['target']['physical_device_id']
    assert app.state.preparation_receipts.active(physical) == scope
    assert not app.state.preparation_receipts.completed(physical, scope)


def test_unleased_restart_retry_same_reservation_requires_real_cleanup(agent):
    from fastapi.testclient import TestClient
    from consoleagent import server
    from consoleagent.runtime import Deps
    from test_psn_revisao import FlakyPsnLink, cfg
    app, guard, link, old, body, command = agent
    unleased = {k: v for k, v in body.items() if k != 'operational_lease'}
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    prepare = {**unleased, 'preparation_receipt_scope': scope,
               'game': {'slug': 'example', 'reservation_id': 'reservation'}}
    assert command('console/prepare', prepare).status_code == 200
    for held in app.state.preparation_receipts._holds.values():
        held.close()
    app.state.preparation_receipts._holds.clear()
    restarted = server.create_app(cfg(), deps=Deps(link=FlakyPsnLink(0)))
    with TestClient(restarted) as client:
        def send(action, payload):
            return client.post('/v1/consoles/console/' + action, json=payload,
                               headers={'Authorization': 'Bearer t'})
        next_scope = {**scope, 'attempt': 2}
        assert send('console/prepare', {**prepare, 'preparation_receipt_scope': next_scope}).status_code == 200
        physical = unleased['target']['physical_device_id']
        assert not restarted.state.preparation_receipts.completed(physical, scope)
        other = {**scope, 'reservation_id': 'other', 'attempt': 3}
        assert send('console/prepare', {**prepare, 'preparation_receipt_scope': other,
                    'game': {'slug': 'other', 'reservation_id': 'other'}}).status_code == 409
        cleanup = {**unleased, 'preparation_receipt_scope': next_scope, 'preparation_only': True,
                   'reservation_id': 'reservation', 'session_id': '', 'standby': False}
        result = send('stream/stop', cleanup)
        assert result.json()['data']['preparation_cleanup'] == next_scope
        assert restarted.state.preparation_receipts.completed(physical, scope)


def test_scoped_cleanup_requires_auth_and_replays_only_exact_attempt(agent):
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    scoped = {**body, 'preparation_only': True, 'reservation_id': 'reservation',
              'preparation_attempt': 3, 'standby': False, 'session_id': ''}
    denied = command('stream/stop', scoped, token='wrong')
    assert denied.status_code == 401
    assert guard.live('console')
    result = command('stream/stop', scoped)
    assert result.json()['data']['operational_cleanup']['preparation'] == {
        'reservation_id': 'reservation', 'attempt': 3}
    assert command('stream/stop', scoped).json()['data']['operational_cleanup'] == result.json()['data']['operational_cleanup']
    assert command('stream/stop', {**scoped, 'preparation_attempt': 4}).status_code == 409
    # Uma requisição antiga que chegou depois do recibo não pode reabrir o preparo.
    assert command('console/prepare', body).status_code == 409


def test_http_alias_or_missing_grant_cannot_bypass_local_lock(agent):
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    alias = {**body, 'operational_lease': {**old, 'generation': 2, 'console_id': 'alias'}}
    assert command('stream/status', alias, console='alias').status_code == 409
    assert command('disconnect', {k: v for k, v in body.items() if k != 'operational_lease'}).status_code == 409
    assert 'alias' not in app.state.runtimes


def test_watchdog_cleans_transport_but_retains_resources_until_ack(agent):
    import threading
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    r = app.state.runtimes['console']
    r.session_id, link._on = 'player', True
    stopped = threading.Event()
    stop = link.stop
    def observed_stop():
        stop()
        stopped.set()
    link.stop = observed_stop
    guard.slots['console']['deadline'] = time.monotonic()-1
    assert stopped.wait(2), 'watchdog não limpou transporte expirado'
    assert r.session_id is None and not link.running
    assert 'console' in guard.slots
    assert command('stream/status').status_code == 409
    assert command('disconnect').json()['data']['operational_cleanup']['generation'] == old['generation']


def test_watchdog_serializes_alias_commands_on_same_physical_device(agent):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    runtime = app.state.runtimes['console']
    entered, release = threading.Event(), threading.Event()
    def slow_cleanup(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return True
    runtime.disconnect_if_idle = slow_cleanup
    guard.slots['console']['deadline'] = time.monotonic() - 1
    assert entered.wait(5)
    alias_body = {k: v for k, v in body.items() if k != 'operational_lease'}
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(command, 'connect', alias_body, 'alias')
            try:
                assert not future.done()
                time.sleep(.3)
                assert not future.done()
            finally:
                release.set()
            assert future.result(timeout=5).status_code == 409
    finally:
        release.set()


def test_unleased_input_does_not_wait_for_slow_health(agent, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from consoleagent import server
    app, guard, link, old, body, command = agent
    unleased = {k: v for k, v in body.items() if k != 'operational_lease'}
    assert command('health', unleased).status_code == 200
    runtime = app.state.runtimes['console']
    entered, release, inputs = threading.Event(), threading.Event(), []
    def slow_health(*args):
        entered.set()
        assert release.wait(5)
        return {'ok': True, 'data': {}, 'simulated': False}
    monkeypatch.setattr(server, '_health', slow_health)
    monkeypatch.setattr(runtime, 'input', lambda sid, *args, **kwargs: inputs.append(sid))
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(command, 'health', unleased)
            assert entered.wait(5)
            fast = pool.submit(command, 'input', {**unleased, 'session_id': 'player', 'command': {}})
            try:
                assert fast.result(timeout=1).status_code == 200
                assert inputs == ['player']
            finally:
                release.set()
            assert slow.result(timeout=5).status_code == 200
    finally:
        release.set()


def test_unleased_input_still_rejects_wrong_session(agent):
    app, guard, link, old, body, command = agent
    unleased = {k: v for k, v in body.items() if k != 'operational_lease'}
    assert command('health', unleased).status_code == 200
    runtime = app.state.runtimes['console']
    runtime.session_id = 'authorized'
    response = command('input', {**unleased, 'session_id': 'other', 'command': {}})
    assert response.status_code == 403
    assert response.json()['code'] == 'input_revoked'


def test_failed_transport_cleanup_never_issues_receipt(agent):
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    def fail():
        raise OSError('falha simulada')
    link.stop = fail
    response = command('disconnect')
    assert not response.json()['ok'] and 'operational_cleanup' not in response.json()['data']
    assert 'console' in guard.slots
    link.stop = lambda: None


def test_video_cleanup_deadline_retains_lease_and_allows_retry(agent, monkeypatch):
    import asyncio
    import threading
    from unittest.mock import AsyncMock, Mock

    app, guard, link, old, body, command = agent
    wait_for = asyncio.wait_for

    async def shortened(awaitable, timeout):
        return await wait_for(awaitable, .02 if timeout == 5 else timeout)

    monkeypatch.setattr(asyncio, 'wait_for', shortened)
    assert command('stream/status').status_code == 200
    released = threading.Event()

    async def stop_control():
        while not released.is_set():
            await asyncio.sleep(.001)

    control = Mock(stop=AsyncMock(side_effect=stop_control))
    pc = Mock(close=AsyncMock())
    hub = app.state.webrtc
    entry = dict(session_id='old', pc=pc, video=None, audio=None, control=control)
    hub.peers['console'] = entry
    try:
        for _ in range(2):
            response = command('disconnect').json()
            assert not response['ok'] and 'operational_cleanup' not in response['data']
            assert 'console' in guard.slots
            assert not entry['control_stop_task'].done()
            # Outra requisição obtém o lock; a geração nova continua cercada.
            successor = {**body, 'operational_lease': {**old, 'generation': 2}}
            assert command('stream/status', successor).status_code == 409
        control.stop.assert_awaited_once()
        pc.close.assert_not_called()
    finally:
        released.set()
    cleaned = command('disconnect').json()
    assert cleaned['ok'] and cleaned['data']['operational_cleanup']['generation'] == old['generation']
    assert not guard.slots and not hub.peers and not hub._closing
    assert command('stream/status', successor).status_code == 200
    control.stop.assert_awaited_once()
    pc.close.assert_awaited_once()


def test_unauthorized_wrapper_keeps_warning(agent, caplog):
    from fastapi.testclient import TestClient
    app, guard, link, old, body, command = agent
    with TestClient(app) as client:
        assert client.post('/v1/consoles/console/connect', json=body).status_code == 401
    assert 'comando recusado: credencial inválida' in caplog.text


def test_finish_detaches_runtime_validator_even_without_runtime_lookup(agent):
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    r = app.state.runtimes['console']
    assert r.operational_lease_valid()
    assert command('disconnect').json()['ok']
    assert r.operational_lease_valid is None
    # O caminho legado não passa pela construção/consulta de runtime em disconnect.
    legacy = {k: v for k, v in body.items() if k != 'operational_lease'}
    assert command('disconnect', legacy).json()['ok']
    assert r.operational_lease_valid is None


def test_watchdog_actually_requests_periodic_renewal(agent, monkeypatch):
    import threading
    from consoleagent import server
    app, guard, link, old, body, command = agent
    called = threading.Event()
    async def refresh(cfg, guard, console_id, operation):
        assert console_id == 'console'
        assert operation == {'session_id': None, 'reservation_id': None, 'job_running': False}
        called.set()
        return True
    monkeypatch.setattr(server, 'RENEW_INTERVAL_SECONDS', 0.01)
    monkeypatch.setattr(server, 'refresh_once', refresh)
    assert command('stream/status').status_code == 200
    assert called.wait(2)


@pytest.mark.parametrize('owner', ['player', 'preparation'])
def test_expired_diagnostic_cleanup_never_revokes_paid_owner(agent, owner):
    from consoleagent.runtime import Job
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    r = app.state.runtimes['console']
    if owner == 'player':
        r.session_id = 'player'
    else:
        r.job = Job('prepare', None, protected=True, reservation_id='paid')
    link._on = True
    # O envelope já expirou no backend, mas o watchdog local ainda não venceu.
    # Assim isolamos o efeito do pedido de recuperação do diagnóstico.
    expired = {**body, 'diagnostic_only': True, 'operational_lease': {**old, 'expires_at': time.time()-1}}
    stops = link.stops
    response = command('disconnect', expired).json()
    assert not response['ok'] and 'operational_cleanup' not in response['data']
    assert link.stops == stops and link.running
    assert 'console' in guard.slots
    if owner == 'player':
        assert r.session_id == 'player'
        r.session_id = None
    else:
        assert r.job.is_protected() and not r.job.cancelled.is_set()
        r.job = None


def test_preexisting_expired_diagnostic_can_get_receipt(agent):
    app, guard, link, old, body, command = agent
    # Nenhum comando anterior neste processo: simula agente reiniciado.
    expired = {**body, 'diagnostic_only': True, 'operational_lease': {**old, 'expires_at': time.time()-100}}
    response = command('disconnect', expired).json()
    assert response['ok']
    assert response['data']['operational_cleanup'] == {'generation': old['generation'], 'binding': old['binding']}
    assert not guard.slots
    assert command('stream/status', {**body, 'operational_lease': {**old, 'generation': 2}}).status_code == 200


@pytest.mark.parametrize('owner', ['running', 'protected', 'thread', 'session'])
def test_idle_cleanup_never_cancels_running_panel_job(agent, owner):
    from consoleagent.runtime import Job
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    r = app.state.runtimes['console']
    job = r.job = Job('prepare', 'detect', panel_test=True)
    if owner == 'protected':
        job.state, job.protected = 'ok', True
    elif owner == 'thread':
        from types import SimpleNamespace
        job.state, job.thread = 'failed', SimpleNamespace(is_alive=lambda: True)
    elif owner == 'session':
        job.state, r.session_id = 'failed', 'player'
    link._on = True
    stops = link.stops
    response = command('disconnect', {**body, 'idle_only': True,
        'operational_lease': {**old, 'expires_at': time.time()-1}}).json()
    assert response['ok'] is False
    assert 'operational_cleanup' not in response['data']
    assert not job.cancelled.is_set() and link.stops == stops
    r.session_id = None
    r.job = None


@pytest.mark.parametrize('restarted', [False, True])
def test_idle_cleanup_failed_job_or_restart_returns_bound_receipt(agent, restarted):
    from consoleagent.runtime import Job
    app, guard, link, old, body, command = agent
    if not restarted:
        assert command('stream/status').status_code == 200
        app.state.runtimes['console'].job = Job('prepare', 'detect', state='failed', panel_test=True)
        link._on = True
    response = command('disconnect', {**body, 'idle_only': True,
        'operational_lease': {**old, 'expires_at': time.time()-1}}).json()
    assert response['ok'] is True
    assert response['data']['operational_cleanup'] == {'generation': old['generation'], 'binding': old['binding']}
    assert not guard.slots and not link.running


@pytest.mark.parametrize('owner', ['player', 'other_preparation', 'same_preparation'])
def test_expired_preparation_cleanup_is_scoped_before_expiry_handling(agent, owner):
    from consoleagent.runtime import Job
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    r = app.state.runtimes['console']
    if owner == 'player':
        r.session_id = 'player'
    else:
        r.job = Job('prepare', None, protected=True,
                    reservation_id='target' if owner == 'same_preparation' else 'other')
    link._on = True
    stops = link.stops
    expired = {**body, 'preparation_only': True, 'reservation_id': 'target', 'session_id': '',
               'standby': False, 'operational_lease': {**old, 'expires_at': time.time()-1}}
    guard.slots['console']['deadline'] = time.monotonic()-1
    response = command('stream/stop', expired).json()
    if owner == 'same_preparation':
        assert response['ok'] and response['data']['operational_cleanup']['generation'] == old['generation']
        assert not link.running and not guard.slots
        # Uma tentativa posterior consegue adquirir a próxima geração.
        assert command('stream/status', {**body, 'operational_lease': {**old, 'generation': 2}}).status_code == 200
    else:
        assert not response['ok'] and 'operational_cleanup' not in response['data']
        assert link.stops == stops and link.running
        if owner == 'player':
            assert r.session_id == 'player'
        else:
            assert not r.job.cancelled.is_set()
        r.session_id, r.job = None, None


def test_old_preparation_cleanup_preserves_successor_generation(agent):
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    assert command('disconnect').json()['ok']
    new = {**body, 'operational_lease': {**old, 'generation': 2}}
    assert command('stream/status', new).status_code == 200
    r = app.state.runtimes['console']
    r.session_id, link._on = 'successor', True
    response = command('stream/stop', {**body, 'preparation_only': True,
                                      'reservation_id': 'old', 'standby': False}).json()
    assert r.session_id == 'successor' and link.running
    assert guard.slots['console']['grant']['generation'] == 2
    r.session_id = None
