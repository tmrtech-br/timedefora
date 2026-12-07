"""F3B com PostgreSQL local descartável; o agente é sempre um dublê."""
from datetime import timedelta
from unittest.mock import Mock

import pytest
from app.core import timeutil, security
from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.gamebridge import AdapterResult
from app.services import preparation, sessions, profile_guard
from app.services.consoles import console_ref
from conftest import at, login, make_user, pay
from test_physical_console import book
from test_console_profiles import owned, propose, review  # noqa: F401


@pytest.fixture
def guarded(owned, freeze):
    profile = propose(owned)
    review(owned, profile, name_unique_attested=True)
    user = make_user('guard_player')
    api = login(user)
    response = book(api, owned)
    assert response.status_code == 201, response.text
    rid = response.json()['id']
    assert pay(api, rid).status_code == 200
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('screen_guard_enabled','true')")
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        p = preparation._row(conn, r, timeutil.now())
    return dict(**owned, profile=profile, api=api, user=user, reservation=r, preparation=p)


def check(w, **changes):
    return {**dict(status='confirmado', generation=7, profile_version=w['profile']['version'],
                   at=timeutil.now().isoformat()), **changes}


def finish(w, proof):
    with tx() as conn:
        return preparation._finish(conn, w['reservation'], w['preparation'], Mock(simulated=False),
                                   AdapterResult(True, False, data={'profile_check': proof}), None, timeutil.now())


@pytest.mark.parametrize('status', ['divergente', 'inconclusivo', None])
def test_preparation_cannot_be_ready_without_proof(guarded, status):
    assert finish(guarded, check(guarded, status=status)) == 'pending'


def test_approved_target_and_confirmed_preparation(guarded):
    with tx() as conn:
        target = console_ref(conn, guarded['console']['id']).settings
    assert target['expected_profile_name'] == 'Perfil QA'
    assert target['profile_name_unique'] is True
    assert finish(guarded, check(guarded)) == 'ready'
    with tx() as conn:
        s = sessions.prepare_session(conn, guarded['reservation'])
    assert s['profile_generation'] == 7
    assert s['profile_guard_enabled'] is True


def test_no_approval_even_forged_confirmed_cannot_release(guarded):
    with tx() as conn:
        conn.execute("update console_profiles set state='proposto',approved_by=null,approved_at=null where id=%s",
                     (guarded['profile']['id'],))
    assert finish(guarded, check(guarded)) == 'pending'


def test_stale_proof_blocks_worker_join_and_waiting_room(guarded, freeze):
    assert finish(guarded, check(guarded)) == 'ready'
    freeze(at(2, 8) + timedelta(seconds=31))
    with tx() as conn, pytest.raises(AppError):
        sessions.prepare_session(conn, guarded['reservation'])
    room = guarded['api'].get(f"/reservations/{guarded['reservation']['id']}/waiting-room")
    assert room.status_code == 200, room.text
    assert room.json()['can_join'] is False
    assert room.json()['console_ready'] is False


def test_interruption_is_idempotent_and_never_credits_time(guarded):
    from app.services.console_reconnect import apply_console_status
    make_user('guard_staff', roles=('superadmin',))
    assert finish(guarded, check(guarded)) == 'ready'
    with tx() as conn:
        s = sessions.prepare_session(conn, guarded['reservation'])
        conn.execute("update game_sessions set status='active',first_connected_at=%s where id=%s",
                     (timeutil.now(), s['id']))
        insert(conn, 'session_input_tokens', {'session_id': s['id'], 'user_id': s['user_id'],
            'reservation_id': s['reservation_id'], 'console_id': s['console_id'],
            'token_hash': security.sha256('synthetic-input'), 'expires_at': s['contract_ends_at']})
    data = {'session_id': str(s['id']), 'session_active': True, 'screen_state': 'interrompida',
            'video_generation': 8, 'profile_check': check(guarded, status='inconclusivo', generation=8)}
    # Geração velha e outra sessão não podem interromper a atual.
    apply_console_status(s['id'], {**data, 'video_generation': 6,
                         'profile_check': check(guarded, generation=6)}, timeutil.now())
    apply_console_status(s['id'], {**data, 'session_id': 'other'}, timeutil.now())
    with tx() as conn:
        assert one(conn, 'select profile_interrupted_at from game_sessions where id=%s', (s['id'],))['profile_interrupted_at'] is None
    apply_console_status(s['id'], data, timeutil.now())
    apply_console_status(s['id'], data, timeutil.now())
    with tx() as conn:
        state = one(conn, 'select * from game_sessions where id=%s', (s['id'],))
        assert state['profile_interrupted_at'] == timeutil.now()
        assert state['profile_unavailable_since'] == timeutil.now()
        assert state['uncredited_seconds'] == 0
        assert one(conn, 'select revoked_at from session_input_tokens where session_id=%s', (s['id'],))['revoked_at'] is not None
        assert one(conn, "select count(*) n from session_events where session_id=%s and event_type='profile_interrupted'", (s['id'],))['n'] == 1
        assert one(conn, "select count(*) n from audit_logs where action='profile.session_interrupted' and record_id=%s", (str(s['id']),))['n'] == 1
        assert one(conn, "select count(*) n from notifications where dedupe_key like %s", (f"profile_interrupted:{s['id']}:%",))['n'] >= 1
        with pytest.raises(AppError):
            sessions.prepare_session(conn, guarded['reservation'])


@pytest.mark.parametrize('changes,allowed', [({}, True), ({'status': 'divergente'}, False),
    ({'status': 'inconclusivo'}, False), ({'generation': 6}, False), ({'profile_version': 999}, False)])
def test_join_rechecks_current_agent_generation(guarded, monkeypatch, changes, allowed):
    from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
    assert finish(guarded, check(guarded)) == 'ready'
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native' where console_id=%s", (guarded['console']['id'],))
        s = sessions.prepare_session(conn, guarded['reservation'])
    active = ['']
    calls = []
    def agent_call(self, ref, action, payload=None, timeout=None):
        calls.append(action)
        if action == 'stream/start':
            active[0] = payload['session_id']
        return {'ok': True, 'data': {'session_id': active[0], 'session_active': bool(active[0]),
                'screen_state': 'confirmada', 'video_generation': 7,
                'profile_check': check(guarded, **changes)}}
    monkeypatch.setattr(NativePsnOrLanRemotePlayAdapter, '_call', agent_call)
    response = guarded['api'].post(f"/reservations/{guarded['reservation']['id']}/join", json={'input_device': 'gamepad'})
    assert response.status_code == (200 if allowed else 503), response.text
    assert ('stream/start' in calls) is allowed
    with tx() as conn:
        tokens = conn.execute('select revoked_at from session_input_tokens where session_id=%s', (s['id'],)).fetchall()
    assert tokens
    assert all((t['revoked_at'] is None) == allowed for t in tokens)
    if not allowed:
        room = guarded['api'].get(f"/reservations/{guarded['reservation']['id']}/waiting-room")
        assert room.json()['can_join'] is False
        with tx() as conn:
            state = one(conn, 'select * from game_sessions where id=%s', (s['id'],))
            assert state['status'] == 'ready'
            assert state['first_connected_at'] is None


def test_heartbeat_registers_profile_interruption_only_for_authenticated_agent(guarded):
    assert finish(guarded, check(guarded)) == 'ready'
    with tx() as conn:
        s = sessions.prepare_session(conn, guarded['reservation'])
        conn.execute("update game_sessions set status='active' where id=%s", (s['id'],))
        conn.execute('update console_agents set credential_hash=%s where id=%s',
                     (security.sha256('synthetic-agent'), guarded['agent']['id']))
    body = {'consoles': [{'console_id': str(guarded['console']['id']), 'session_id': str(s['id']),
            'screen_state': 'interrompida', 'video_generation': 8,
            'profile_check': check(guarded, generation=8, status='inconclusivo')}]}
    assert guarded['api'].post('/agents/heartbeat', json=body, headers={'Authorization': 'Bearer wrong'}).status_code == 401
    response = guarded['api'].post('/agents/heartbeat', json=body, headers={'Authorization': 'Bearer synthetic-agent'})
    assert response.status_code == 200, response.text
    with tx() as conn:
        assert one(conn, 'select profile_interrupted_at from game_sessions where id=%s', (s['id'],))['profile_interrupted_at'] == timeutil.now()


def test_disabled_retains_legacy_preparation_and_release(guarded):
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='screen_guard_enabled'")
    assert finish(guarded, None) == 'ready'
    with tx() as conn:
        s = sessions.prepare_session(conn, guarded['reservation'])
        assert s['profile_guard_enabled'] is False
        assert 'expected_profile_name' not in console_ref(conn, guarded['console']['id']).settings


def test_guarded_preparation_waits_until_start_to_preserve_thirty_second_proof(guarded, freeze):
    freeze(at(2, 7, 59))
    with tx() as conn:
        assert preparation._claim(conn, guarded['reservation']['id'], timeutil.now()) == 'pending'


def test_expired_ready_preparation_returns_to_pending(guarded, freeze, monkeypatch):
    from app.gamebridge import AdapterError
    assert finish(guarded, check(guarded)) == 'ready'
    freeze(at(2, 8) + timedelta(seconds=31))
    def failed(*args):
        raise AdapterError('profile_unconfirmed', 'Sem prova recente')
    monkeypatch.setattr(preparation, 'get_adapter', lambda *a: Mock(prepare_console=failed))
    assert preparation.ensure_now(guarded['reservation']['id']) == 'pending'
    with tx() as conn:
        assert one(conn, 'select status from console_preparations where reservation_id=%s',
                   (guarded['reservation']['id'],))['status'] == 'pending'


@pytest.mark.parametrize(('timeout', 'expected_seconds'), [
    (None, 90), (Mock(), 90), ('30', 90), (30j, 90),
    (float('nan'), 90), (float('inf'), 90), (-float('inf'), 90),
    (0, 90), (-30, 90), (True, 90), (False, 90),
    (5, 90), (30, 250), (12.5, 110),
])
def test_claim_validates_adapter_timeout(guarded, monkeypatch, timeout, expected_seconds):
    from types import SimpleNamespace
    monkeypatch.setattr(preparation, 'get_adapter', lambda *a: SimpleNamespace(timeout=timeout))
    now = timeutil.now()
    with tx() as conn:
        claim = preparation._claim(conn, guarded['reservation']['id'], now)
        assert isinstance(claim, tuple)
        row = one(conn, 'select attempt_until from console_preparations where reservation_id=%s',
                  (guarded['reservation']['id'],))
        assert row['attempt_until'] == now + timedelta(seconds=expected_seconds)
