"""Status rápido, limite por agente e observações em voo nas decisões de término."""
import time
from datetime import timedelta
from threading import Event

import pytest

from app import worker
from app.core.db import insert, one, tx
from app.gamebridge import AdapterError, AdapterResult
from app.services import console_reconnect as reconnect, sessions
from conftest import at
from test_console_reconnect import active, confirm_video, observe, row


def wait_for(predicate, timeout=2):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(.01)
    assert predicate()


def adapter(monkeypatch, fetch):
    original = reconnect.get_adapter
    class Fake:
        simulated = False
        timeout = 1
        get_stream_status = staticmethod(fetch)
    monkeypatch.setattr(reconnect, 'get_adapter', lambda method: Fake() if method == 'remote_play_native' else original(method))


@pytest.fixture(autouse=True)
def clear_probes():
    yield
    with reconnect._pending_lock:
        pending = list(reconnect._pending.values())
    for future in pending:
        future.result(3)
    with reconnect._pending_lock:
        reconnect._pending.clear()
        for name in ('_probe_meta', '_processing'):
            value = getattr(reconnect, name, None)
            if value is not None:
                value.clear()


def test_status_result_is_applied_without_a_second_business_tick(world, freeze, monkeypatch):
    _, _, sid = active(world, freeze)
    freeze(at(2, 8, 1))
    adapter(monkeypatch, lambda *_: AdapterResult(False, False, data={
        'session_active': True, 'streaming': False, 'seconds_without_video': 12}))
    loop = reconnect.ConsoleStatusWorker()
    monkeypatch.setattr(reconnect, 'POLL_INTERVAL', .05)
    loop.start()
    try:
        wait_for(lambda: row(sid)['console_down_since'] is not None)
        assert row(sid)['console_down_since'] == at(2, 8, 1) - timedelta(seconds=12)
    finally:
        loop.stop()
    assert not loop.is_alive()


def test_pending_observation_prevents_early_time_up_but_is_bounded(world, freeze, monkeypatch):
    _, _, sid = active(world, freeze)
    entered, release = Event(), Event()
    def fetch(*_):
        entered.set()
        assert release.wait(3)
        raise AdapterError('agent_unreachable', 'Sem resposta em teste')
    adapter(monkeypatch, fetch)
    freeze(at(2, 8, 29) + timedelta(seconds=59))
    reconnect.poll_console_sessions(at(2, 8, 29) + timedelta(seconds=59))
    try:
        assert entered.wait(1)
        freeze(at(2, 8, 30))
        with tx() as conn:
            worker._end_expired_sessions(conn, at(2, 8, 30))
        assert row(sid)['status'] == 'active'
        freeze(at(2, 8, 30) + timedelta(seconds=8))
        with tx() as conn:
            worker._end_expired_sessions(conn, at(2, 8, 30) + timedelta(seconds=8))
        assert row(sid)['end_reason'] == 'time_up'
    finally:
        release.set()


def test_recovery_response_requested_before_deadline_is_applied_before_failure(world, freeze, monkeypatch):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=0)
    deadline = row(sid)['console_reconnect_deadline']
    entered, release = Event(), Event()
    def fetch(*_):
        entered.set()
        assert release.wait(3)
        return AdapterResult(True, False, data={'session_active': True, 'streaming': True,
            'seconds_without_video': 0, 'outages': [{'sequence': 77, 'started_seconds_ago': 121, 'ended_seconds_ago': 2}]})
    adapter(monkeypatch, fetch)
    reconnect.poll_console_sessions(freeze(deadline - timedelta(seconds=1)))
    try:
        assert entered.wait(1)
        sessions.resolve_console_outages(freeze(deadline + timedelta(seconds=1)))
        assert row(sid)['status'] == 'active'
        release.set()
        with reconnect._pending_lock:
            pending = list(reconnect._pending.values())
        for future in pending:
            future.result(2)
        reconnect.poll_console_sessions(deadline + timedelta(seconds=1))
        confirm_video(api, sid)
        assert row(sid)['console_down_since'] is None
        assert row(sid)['end_reason'] is None
    finally:
        release.set()


def test_pending_call_cannot_extend_failure_deadline_indefinitely(world, freeze, monkeypatch):
    _, _, sid = active(world, freeze)
    observe(sid, freeze(at(2, 8, 5)), seconds=0)
    deadline = row(sid)['console_reconnect_deadline']
    entered, release = Event(), Event()
    def fetch(*_):
        entered.set()
        assert release.wait(3)
        raise AdapterError('agent_unreachable', 'Sem resposta em teste')
    adapter(monkeypatch, fetch)
    reconnect.poll_console_sessions(freeze(deadline - timedelta(seconds=1)))
    try:
        assert entered.wait(1)
        with reconnect._pending_lock:
            for meta in reconnect._probe_meta.values():
                meta['expires_at'] = time.monotonic() - 1
        sessions.resolve_console_outages(freeze(deadline + timedelta(seconds=1)))
        assert row(sid)['status'] == 'active'  # timeout local não é evidência persistida
        sessions.resolve_console_outages(freeze(deadline + timedelta(seconds=7)))
        assert row(sid)['end_reason'] == 'failure'
    finally:
        release.set()


def test_drop_near_contract_end_is_observed_before_time_up(world, freeze, monkeypatch):
    _, _, sid = active(world, freeze)
    entered, release = Event(), Event()
    def fetch(*_):
        entered.set()
        assert release.wait(3)
        return AdapterResult(False, False, data={'session_active': True, 'streaming': False, 'seconds_without_video': 20})
    adapter(monkeypatch, fetch)
    reconnect.poll_console_sessions(freeze(at(2, 8, 29) + timedelta(seconds=59)))
    try:
        assert entered.wait(1)
        freeze(at(2, 8, 30))
        with tx() as conn:
            worker._end_expired_sessions(conn, at(2, 8, 30))
        assert row(sid)['status'] == 'active'
        release.set()
        with reconnect._pending_lock:
            futures = list(reconnect._pending.values())
        for future in futures:
            future.result(2)
        reconnect.poll_console_sessions(at(2, 8, 30))
        assert row(sid)['console_down_since'] == at(2, 8, 29) + timedelta(seconds=40)
        with tx() as conn:
            worker._end_expired_sessions(conn, at(2, 8, 30))
        assert row(sid)['status'] == 'active'
    finally:
        release.set()


def test_two_consoles_on_slow_agent_have_only_one_request_in_flight(world, freeze, monkeypatch):
    _, rid, sid = active(world, freeze)
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        c = insert(conn, 'consoles', {'code': 'SLOW-2', 'name': 'Segundo console de teste', 'platform_id': world['platform']['id']})
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'simulated', 'agent_id': world['agent']['id']})
        a = insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': r['game_id'], 'starts_at': at(2, 8), 'ends_at': at(2, 10)})
        new = insert(conn, 'reservations', {**{k: r[k] for k in ('user_id', 'game_id', 'mode', 'minutes', 'setup_minutes', 'starts_at', 'ends_at', 'blocked_until')},
            'code': 'SLOW-R2', 'console_id': c['id'], 'assignment_id': a['id'], 'status': 'active', 'price_cents': 0, 'total_cents': 0})
        insert(conn, 'game_sessions', {'reservation_id': new['id'], 'user_id': r['user_id'], 'console_id': c['id'],
            'status': 'active', 'adapter_method': 'remote_play_native', 'released_at': at(2, 8), 'first_connected_at': at(2, 8),
            'contract_starts_at': at(2, 8), 'contract_ends_at': at(2, 8, 30)})
    entered, release = Event(), Event()
    calls = []
    def fetch(ref, session_id):
        calls.append(session_id); entered.set()
        assert release.wait(3)
        raise AdapterError('agent_unreachable', 'Sem resposta em teste')
    adapter(monkeypatch, fetch)
    try:
        reconnect.poll_console_sessions(at(2, 8))
        assert entered.wait(1)
        reconnect.poll_console_sessions(at(2, 8))
        assert len(reconnect._pending) == 1
        assert len(calls) == 1
    finally:
        release.set()


def test_worker_stops_status_loop_with_business_worker(monkeypatch):
    called = Event()
    class Diagnostics:
        def start(self): pass
        def stop(self): pass
    monkeypatch.setattr(worker, 'DiagnosticWorker', Diagnostics)
    monkeypatch.setattr(worker, 'tick', lambda: called.set())
    monkeypatch.setattr(reconnect, 'poll_console_sessions', lambda *_: None)
    instance = worker.WorkerThread()
    instance.start()
    try:
        assert called.wait(1)
        assert instance._console_status.is_alive()
    finally:
        instance.stop()
        instance.join(2)
    assert not instance.is_alive()
    assert not instance._console_status.is_alive()


def test_fresh_status_without_fresh_frame_does_not_erase_last_seconds_drop(world, freeze):
    _, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 30))
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': True,
        'seconds_without_video': 0, 'last_video_age_seconds': 5}, n)
    with tx() as conn:
        worker._end_expired_sessions(conn, n)
    assert row(sid)['status'] == 'active'
    n = freeze(n + timedelta(seconds=5))
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': False,
        'seconds_without_video': 10, 'last_video_age_seconds': 10}, n)
    assert row(sid)['console_down_since'] == at(2, 8, 30) - timedelta(seconds=5)


def test_response_completed_within_call_timeout_survives_late_processing(world, freeze, monkeypatch):
    _, _, sid = active(world, freeze)
    freeze(at(2, 8, 1))
    clock = [100.0]
    monkeypatch.setattr(reconnect, '_probe_clock', lambda: clock[0])
    entered, release = Event(), Event()
    def fetch(*_):
        entered.set()
        assert release.wait(3)
        return AdapterResult(False, False, data={'session_active': True, 'streaming': False, 'seconds_without_video': 10})
    adapter(monkeypatch, fetch)
    try:
        reconnect.poll_console_sessions(at(2, 8, 1))
        assert entered.wait(1)
        release.set()
        with reconnect._pending_lock:
            futures = list(reconnect._pending.values())
        for future in futures:
            future.result(2)
        clock[0] = 102.0  # a chamada terminou a tempo; somente a aplicação ficou para depois
        reconnect.poll_console_sessions(at(2, 8, 1))
        assert row(sid)['console_down_since'] == at(2, 8, 1) - timedelta(seconds=10)
    finally:
        release.set()
