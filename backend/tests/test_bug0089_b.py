from datetime import timedelta

import pytest

from app.core import timeutil
from app.core.db import one, tx
from app.gamebridge.registry import _ADAPTERS
from app.services import preparation
from conftest import at, login, make_user, pay, reserve


@pytest.fixture
def pending_attempt(world, freeze):
    user = login(make_user('long_attempt'))
    rid = reserve(user, world, 10, 'scheduled', at(2, 8)).json()['id']
    assert pay(user, rid).status_code == 200
    freeze(at(2, 8))
    return rid


def test_slow_attempt_remains_single_owner_past_observation(world, pending_attempt, freeze, monkeypatch):
    rid = pending_attempt
    adapter = _ADAPTERS['simulated']
    original = adapter.prepare_console
    calls = []

    def slow(ref, payload):
        calls.append(True)
        if len(calls) == 1:
            freeze(timeutil.now() + timedelta(seconds=65))
            assert preparation.ensure_now(rid) == 'pending'
        return original(ref, payload)

    monkeypatch.setattr(adapter, 'prepare_console', slow)
    assert preparation.ensure_now(rid) == 'ready'
    with tx() as conn:
        p = one(conn, 'select * from console_preparations where reservation_id=%s', (rid,))
        assert p['attempts'] == 1 and p['attempt_until'] is None
    assert len(calls) == 1


@pytest.mark.parametrize('error', [RuntimeError('unexpected'), preparation.AdapterError('agent_unreachable', 'offline')])
def test_attempt_fence_is_released_on_every_exception(world, pending_attempt, monkeypatch, error):
    rid = pending_attempt
    def fail(*args):
        raise error
    monkeypatch.setattr(_ADAPTERS['simulated'], 'prepare_console', fail)
    if isinstance(error, preparation.AdapterError):
        assert preparation.ensure_now(rid) == 'pending'
    else:
        with pytest.raises(RuntimeError, match='unexpected'):
            preparation.ensure_now(rid)
    with tx() as conn:
        assert one(conn, 'select attempt_until from console_preparations where reservation_id=%s', (rid,))['attempt_until'] is None


@pytest.mark.parametrize('timed_out', [False, True])
def test_finally_preserves_cloud_pause_returned_by_agent(world, pending_attempt, freeze, monkeypatch, timed_out):
    from app.gamebridge.contract import AdapterResult
    rid = pending_attempt
    until = timeutil.now() + timedelta(minutes=10)
    def paused(*args):
        if timed_out:
            freeze(timeutil.now() + preparation.PREP_GRACE_PSN)
        return AdapterResult(False, False, message='Unconfirmed opening',
            data={'cloud_launch': True, 'cloud_blocked_until': until.timestamp()})
    monkeypatch.setattr(_ADAPTERS['simulated'], 'prepare_console', paused)
    assert preparation.ensure_now(rid) == ('failed' if timed_out else 'pending')
    with tx() as conn:
        p = one(conn, 'select * from console_preparations where reservation_id=%s', (rid,))
        assert preparation.cloud_pause_until(p, timeutil.now()) == until


def test_expired_cloud_marker_does_not_keep_fence_after_exception(world, pending_attempt, monkeypatch):
    from app.core.db import insert
    rid = pending_attempt
    with tx() as conn:
        insert(conn, 'console_preparations', dict(reservation_id=rid, console_id=world['console']['id'],
            last_message=preparation.CLOUD_PAUSED, attempt_until=timeutil.now()-timedelta(seconds=1)))
    def fail(*args):
        raise RuntimeError('unexpected')
    monkeypatch.setattr(_ADAPTERS['simulated'], 'prepare_console', fail)
    with pytest.raises(RuntimeError, match='unexpected'):
        preparation.ensure_now(rid)
    with tx() as conn:
        p = one(conn, 'select * from console_preparations where reservation_id=%s', (rid,))
        assert p['attempt_until'] is None
        assert not (p['last_message'] or '').startswith(preparation.CLOUD_PAUSED)
