from contextlib import contextmanager
from types import SimpleNamespace
import asyncio
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.routers import play

_REAL_CURRENT_STAGE_ATTEMPT = play._current_stage_attempt

@pytest.fixture(autouse=True)
def clear_stage_cache(monkeypatch):
    monkeypatch.setattr(play, '_current_stage_attempt', lambda ref, rid, attempt: attempt)
    with play._stage_cache_lock:
        play._stage_cache.clear()
    yield
    with play._stage_cache_lock:
        play._stage_cache.clear()


@pytest.mark.parametrize('payload,expected', [
    ({'ok': True, 'data': {'stage': 'console_join', 'secret': 'private'}}, 'console_join'),
    ({'ok': True, 'data': {'stage': 'private'}}, None),
    ({'ok': True, 'data': {}}, None),
    ({'ok': False, 'data': {'stage': 'console_join'}}, None),
    ({'ok': True, 'data': {'stage': ['console_join']}}, None),
])
def test_agent_response_is_allowlisted(monkeypatch, payload, expected):
    adapter = NativePsnOrLanRemotePlayAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda *_: True)
    monkeypatch.setattr(adapter, '_call', lambda *a, **k: payload)
    assert adapter.preparation_stage(object(), 'reservation') == expected


def test_old_agent_does_not_receive_new_request(monkeypatch):
    adapter = NativePsnOrLanRemotePlayAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda *_: False)
    monkeypatch.setattr(adapter, '_call', lambda *a, **k: pytest.fail('chamada a agente antigo'))
    assert adapter.preparation_stage(object(), 'reservation') is None


@pytest.mark.parametrize('current,expected', [(True, 'console_join'), (False, None)])
def test_revalidates_attempt_after_agent_response(monkeypatch, current, expected):
    from app.gamebridge import registry
    from app.services import consoles
    adapter = SimpleNamespace(preparation_stage=lambda ref, rid: 'console_join')
    monkeypatch.setattr(registry, 'get_adapter', lambda method: adapter)
    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play, 'one', lambda conn, sql, args: current)
    ref = SimpleNamespace(method='remote_play_native', console_id='console')
    monkeypatch.setattr(consoles, 'console_ref', lambda *args: ref)
    assert play._waiting_room_stage(ref, 'reservation', 3) == expected


def test_unavailable_agent_does_not_change_waiting_room(monkeypatch):
    from app.gamebridge import registry
    def fail(*args):
        raise RuntimeError('indisponível')
    monkeypatch.setattr(registry, 'get_adapter', fail)
    assert play._waiting_room_stage(SimpleNamespace(method='x'), 'a', 1) is None


def test_waiting_room_rejects_other_owner_before_querying_agent(monkeypatch):
    from app.services import preparation
    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play, 'one', lambda *args: {'user_id': 'owner'})
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *args: pytest.fail('consulta não autorizada'))
    monkeypatch.setattr(preparation, '_console_busy', lambda *args: pytest.fail('consulta não autorizada'))
    with pytest.raises(Exception) as error:
        play.waiting_room('reservation', None, SimpleNamespace(user_id='other'))
    assert getattr(error.value, 'status', None) == 404


def test_ps5_status_requires_existing_operational_lease(monkeypatch):
    from app.core import endpoint_http
    from app.gamebridge.contract import AdapterError, ConsoleRef
    from app.services import operational_leases
    ref = ConsoleRef('qa', 'PS5', 'remote_play_native', agent_endpoint='https://agent.invalid',
                     agent_token='synthetic', settings={'network_route': 'internet_psn',
                                                       'central_exclusion_enabled': True})
    adapter = NativePsnOrLanRemotePlayAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda *_: True)
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *args: None)
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('envio sem concessão'))
    with pytest.raises(AdapterError) as error:
        adapter.preparation_stage(ref, 'reservation')
    assert error.value.code == 'operation_lease_required'


def test_ps5_status_does_not_send_cloud_binding(monkeypatch):
    import httpx
    from app.core import endpoint_http
    from app.gamebridge.contract import ConsoleRef
    from app.services import operational_leases, ps5_psn, ps5_cloud
    ref = ConsoleRef('qa', 'PS5', 'remote_play_native', agent_endpoint='https://agent.invalid',
        agent_token='synthetic', settings={'network_route': 'internet_psn', 'central_exclusion_enabled': True,
                                           'has_ps5_cloud_binding': True})
    adapter = NativePsnOrLanRemotePlayAdapter()
    grant = {'generation': 1, 'binding': 'opaque'}
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: grant)
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    monkeypatch.setattr(ps5_cloud, 'binding_for_dispatch', lambda *a: pytest.fail('vínculo cloud consultado'))
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: httpx.Response(200, json={
        'capabilities': ['ps5_psn_v1', operational_leases.CAPABILITY]}))
    bodies = []
    def post(*args, **kwargs):
        bodies.append(kwargs['json'])
        return httpx.Response(200, json={'ok': True, 'data': {'stage': 'control_ack'}})
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert adapter._call(ref, 'preparation/status', {'reservation_id': 'a'})['data']['stage'] == 'control_ack'
    assert bodies[0]['operational_lease'] == grant
    assert bodies[0]['target']['ps5_association'] == {'contract': 'ps5_psn_v1'}
    assert 'ps5_cloud_binding' not in bodies[0]['target']


def test_slow_stage_read_does_not_block_scheduling_refresh(monkeypatch):
    from fastapi import BackgroundTasks
    background = BackgroundTasks()
    calls = []
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: calls.append('stage') or 'control_ack')
    background.add_task(lambda: calls.append('refresh'))
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    assert play._cached_waiting_room_stage(background, ref, 'reservation', 1) is None
    assert calls == []
    assert len(background.tasks) == 2
    asyncio.run(background())
    assert calls == ['refresh', 'stage']


def test_cache_isolated_and_replaced_when_stage_changes(monkeypatch):
    from fastapi import BackgroundTasks
    clock = [0.0]
    stage = ['control_ack']
    monkeypatch.setattr(play, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: stage[0])
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) is None
    asyncio.run(bg())
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) == 'control_ack'
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'b', 1) is None
    clock[0] = 4.0
    stage[0] = 'media_video'
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) == 'control_ack'
    asyncio.run(bg())
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) == 'media_video'
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 2) == 'media_video'
    play._forget_waiting_room_stage('a')
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) is None


def test_repeated_poll_does_not_alternate_missing_values(monkeypatch):
    from fastapi import BackgroundTasks
    clock = [0.0]
    monkeypatch.setattr(play, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: 'control_ack')
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    observations = []
    for _ in range(12):
        bg = BackgroundTasks()
        observations.append(play._cached_waiting_room_stage(bg, ref, 'a', 1))
        asyncio.run(bg())
        clock[0] += 2.5
    assert observations == [None] + ['control_ack'] * 11


def test_poll_carries_observed_stage_across_claims_while_agent_is_slow(monkeypatch):
    from fastapi import BackgroundTasks
    clock = [0.0]
    monkeypatch.setattr(play, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: 'control_ack')
    ref = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 1})
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, ref, 'r', 1) is None
    asyncio.run(bg())
    observations = []
    for attempt in range(2, 6):
        clock[0] += 2.5
        bg = BackgroundTasks()
        observations.append(play._cached_waiting_room_stage(bg, ref, 'r', attempt))
        asyncio.run(bg())
    assert observations == ['control_ack'] * 4


def test_changed_attempt_carries_only_matching_recent_identity(monkeypatch):
    from fastapi import BackgroundTasks
    clock = [0.0]
    monkeypatch.setattr(play, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: 'console_join')
    ref = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 1})
    first = BackgroundTasks()
    play._cached_waiting_room_stage(first, ref, 'r', 1)
    asyncio.run(first())
    clock[0] = 2.5
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'r', 2) == 'console_join'
    other = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 2})
    assert play._cached_waiting_room_stage(BackgroundTasks(), other, 'r', 3) is None
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'other', 2) is None
    different_console = SimpleNamespace(console_id='other', method='x', settings=ref.settings)
    assert play._cached_waiting_room_stage(BackgroundTasks(), different_console, 'r', 4) is None


def test_claim_during_refresh_keeps_observation_while_new_attempt_is_checked(monkeypatch):
    from fastapi import BackgroundTasks
    clock, attempt = [0.0], [1]
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(play, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(play, '_current_stage_attempt', lambda *a: attempt[0])
    def read(ref, rid, attempt_id):
        if attempt_id == 2:
            entered.set()
            assert release.wait(3)
            return 'media_video'
        return 'control_ack'
    monkeypatch.setattr(play, '_waiting_room_stage', read)
    ref = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 7})
    initial = BackgroundTasks()
    assert play._cached_waiting_room_stage(initial, ref, 'r', 1) is None
    asyncio.run(initial())
    clock[0] = 2.5
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'r', 1) == 'control_ack'
    clock[0] = 5.0
    refresh = BackgroundTasks()
    assert play._cached_waiting_room_stage(refresh, ref, 'r', 1) == 'control_ack'
    attempt[0] = 2
    worker = threading.Thread(target=lambda: asyncio.run(refresh()))
    worker.start()
    assert entered.wait(3)
    clock[0] = 7.5
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'r', 2) == 'control_ack'
    release.set()
    worker.join(3)
    assert not worker.is_alive()
    clock[0] = 10.0
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'r', 2) == 'media_video'


def test_claim_cannot_carry_stage_beyond_max_age(monkeypatch):
    from fastapi import BackgroundTasks
    clock = [0.0]
    monkeypatch.setattr(play, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: 'control_ack')
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    initial = BackgroundTasks()
    play._cached_waiting_room_stage(initial, ref, 'r', 1)
    asyncio.run(initial())
    clock[0] = 10.1
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'r', 2) is None


def test_refresh_claim_reads_current_attempt_before_observation(monkeypatch):
    from fastapi import BackgroundTasks
    current = [1]
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    monkeypatch.setattr(play, '_current_stage_attempt', lambda *a: current[0], raising=False)
    monkeypatch.setattr(play, '_waiting_room_stage', lambda ref, rid, attempt:
                        'console_join' if attempt == current[0] else None)
    bg = BackgroundTasks()
    bg.add_task(lambda: current.__setitem__(0, 2))
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) is None
    asyncio.run(bg())
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) is None
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 2) == 'console_join'


def test_out_of_order_attempt_cannot_restore_old_stage(monkeypatch):
    from fastapi import BackgroundTasks
    entered, release = threading.Event(), threading.Event()
    def read(ref, rid, attempt):
        if attempt == 1:
            entered.set()
            assert release.wait(3)
            return 'console_join'
        return 'media_video'
    monkeypatch.setattr(play, '_waiting_room_stage', read)
    ref = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 7})
    old = BackgroundTasks()
    assert play._cached_waiting_room_stage(old, ref, 'a', 1) is None
    worker = threading.Thread(target=lambda: asyncio.run(old()))
    worker.start()
    assert entered.wait(3)
    new = BackgroundTasks()
    assert play._cached_waiting_room_stage(new, ref, 'a', 2) is None
    asyncio.run(new())
    release.set()
    worker.join(3)
    assert not worker.is_alive()
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) is None
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 2) == 'media_video'


def test_generation_change_never_reuses_cached_stage(monkeypatch):
    from fastapi import BackgroundTasks
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: 'control_ack')
    first = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 1})
    second = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 2})
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, first, 'a', 1) is None
    asyncio.run(bg())
    assert play._cached_waiting_room_stage(BackgroundTasks(), first, 'a', 1) == 'control_ack'
    assert play._cached_waiting_room_stage(BackgroundTasks(), second, 'a', 1) is None


def test_late_old_lease_response_cannot_replace_new_lease(monkeypatch):
    from fastapi import BackgroundTasks
    entered, release = threading.Event(), threading.Event()
    first = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 1})
    second = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 2})
    def read(ref, rid, attempt):
        if ref.settings['central_exclusion_generation'] == 1:
            entered.set()
            assert release.wait(3)
            return 'console_join'
        return 'media_video'
    monkeypatch.setattr(play, '_waiting_room_stage', read)
    old = BackgroundTasks()
    assert play._cached_waiting_room_stage(old, first, 'a', 1) is None
    worker = threading.Thread(target=lambda: asyncio.run(old()))
    worker.start()
    assert entered.wait(3)
    new = BackgroundTasks()
    assert play._cached_waiting_room_stage(new, second, 'a', 1) is None
    asyncio.run(new())
    release.set()
    worker.join(3)
    assert not worker.is_alive()
    assert play._cached_waiting_room_stage(BackgroundTasks(), second, 'a', 1) == 'media_video'


def test_changed_lease_during_agent_call_is_discarded(monkeypatch):
    from app.gamebridge import registry
    ref = SimpleNamespace(console_id='c', method='x', settings={'central_exclusion_generation': 1})
    def read(ref, rid):
        ref.settings['central_exclusion_generation'] = 2
        return 'control_ack'
    monkeypatch.setattr(registry, 'get_adapter', lambda _: SimpleNamespace(preparation_stage=read))
    monkeypatch.setattr(play, 'tx', lambda: pytest.fail('resposta de concessão divergente'))
    assert play._waiting_room_stage(ref, 'a', 1) is None


def test_stale_value_expires_and_agent_error_clears_it(monkeypatch):
    from fastapi import BackgroundTasks
    clock = [0.0]
    response = ['control_ack']
    monkeypatch.setattr(play, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: response[0])
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    initial = BackgroundTasks()
    play._cached_waiting_room_stage(initial, ref, 'a', 1)
    asyncio.run(initial())
    clock[0] = 4.0
    response[0] = None
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) == 'control_ack'
    asyncio.run(bg())
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) is None
    response[0] = 'media_video'
    clock[0] = 8.0
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) is None
    asyncio.run(bg())
    clock[0] = 12.0
    pending = BackgroundTasks()
    assert play._cached_waiting_room_stage(pending, ref, 'a', 1) == 'media_video'
    clock[0] = 19.0
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) is None


def test_current_attempt_requires_same_console_and_lease(monkeypatch):
    from app.services import consoles
    ref = SimpleNamespace(console_id='c', settings={'central_exclusion_generation': 1})
    active = [ref]
    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play, 'one', lambda *args: {'attempts': 2})
    monkeypatch.setattr(consoles, 'console_ref', lambda *args: active[0])
    assert _REAL_CURRENT_STAGE_ATTEMPT(ref, 'reservation', 1) == 2
    active[0] = SimpleNamespace(console_id='c', settings={'central_exclusion_generation': 2})
    assert _REAL_CURRENT_STAGE_ATTEMPT(ref, 'reservation', 1) is None


def test_concurrent_poll_is_singleflight_and_cancel_discards_late_result(monkeypatch):
    from fastapi import BackgroundTasks
    entered, release = threading.Event(), threading.Event()
    def slow(*args):
        entered.set()
        assert release.wait(3)
        return 'control_ack'
    monkeypatch.setattr(play, '_waiting_room_stage', slow)
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) is None
    worker = threading.Thread(target=lambda: asyncio.run(bg()))
    worker.start()
    assert entered.wait(3)
    other = BackgroundTasks()
    assert play._cached_waiting_room_stage(other, ref, 'a', 1) is None
    assert not other.tasks
    play._forget_waiting_room_stage('a')
    release.set()
    worker.join(3)
    assert not worker.is_alive()
    assert play._cached_waiting_room_stage(BackgroundTasks(), ref, 'a', 1) is None


def test_slow_poll_runs_after_refresh_and_does_not_block_caller(monkeypatch):
    from fastapi import BackgroundTasks
    entered, release, refreshed = threading.Event(), threading.Event(), threading.Event()
    def slow(*args):
        entered.set()
        assert release.wait(3)
        return None
    monkeypatch.setattr(play, '_waiting_room_stage', slow)
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    bg = BackgroundTasks()
    bg.add_task(refreshed.set)
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) is None
    worker = threading.Thread(target=lambda: asyncio.run(bg()))
    worker.start()
    assert entered.wait(3) and refreshed.is_set()
    release.set()
    worker.join(3)
    assert not worker.is_alive()


@pytest.mark.parametrize('busy', [False, True])
def test_waiting_room_returns_and_schedules_refresh_before_poll(monkeypatch, busy):
    from fastapi import BackgroundTasks
    from app.services import consoles, preparation
    now = datetime(2026, 12, 3, 18, tzinfo=timezone.utc)
    row = dict(id='r', user_id='u', console_id='c', game_id='g', status='confirmed', starts_at=now,
               ends_at=now + timedelta(minutes=30), blocked_until=now + timedelta(minutes=30))
    prep = dict(status='pending', last_message='', created_at=now, attempt_until=None, attempts=1)
    @contextmanager
    def tx():
        yield object()
    def one(conn, sql, args):
        if 'from reservations' in sql:
            return row
        if 'console_preparations' in sql:
            return prep
        return None
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play, 'one', one)
    monkeypatch.setattr(play.timeutil, 'now', lambda: now)
    monkeypatch.setattr(play, '_reservation_view', lambda *a: {})
    monkeypatch.setattr(play.scheduling, 'public_queue', lambda *a, **k: [])
    monkeypatch.setattr(play.recovery, 'eligibility', lambda *a: None)
    ref = SimpleNamespace(console_id='c', method='x', settings={}, platform_code='PS4')
    monkeypatch.setattr(consoles, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(preparation, 'deadline', lambda *a: now + timedelta(minutes=3))
    monkeypatch.setattr(preparation, '_console_busy', lambda *a: busy)
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: pytest.fail('rede antes da resposta'))
    background = BackgroundTasks()
    result = play.waiting_room('r', background, SimpleNamespace(user_id='u'))
    assert result['preparation']['issue'] == ('O console está ocupado. Vamos tentar novamente.' if busy else None)
    assert result['preparation']['occupied'] is busy
    assert 'stage' not in result['preparation']
    assert background.tasks[0].func is preparation.refresh_due
    assert background.tasks[1].func is play._refresh_waiting_room_stage


def test_unavailable_is_cached_without_fabricating_stage(monkeypatch):
    from fastapi import BackgroundTasks
    calls = []
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *a: calls.append(1))
    ref = SimpleNamespace(console_id='c', method='x', settings={})
    bg = BackgroundTasks()
    assert play._cached_waiting_room_stage(bg, ref, 'a', 1) is None
    asyncio.run(bg())
    again = BackgroundTasks()
    assert play._cached_waiting_room_stage(again, ref, 'a', 1) is None
    assert calls == [1] and not again.tasks
