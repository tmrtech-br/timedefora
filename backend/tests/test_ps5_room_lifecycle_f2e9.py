"""Reversão da sala PS5 em PostgreSQL descartável; nenhuma rede externa."""
import base64
from datetime import timedelta

import pytest

from app.core.db import insert, tx
from app.core.errors import AppError
from app.services import operational_leases, ps5_psn, sessions
from app.services.consoles import console_ref
from conftest import at, make_user
from test_ps5_selection import selected_world, persist
from test_lease_renewal import reservation


@pytest.fixture
def admitted(selected_world, freeze):
    w = selected_world
    n = freeze(at(2, 8))
    with tx() as conn:
        account_id = base64.b64encode((42).to_bytes(8, 'little')).decode('ascii')
        conn.execute('update psn_accounts set account_id=%s where id=%s', (account_id, w['account']['id']))
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='internet_psn' where console_id=%s",
                     (w['console']['id'],))
    selection = persist(w)
    with tx() as conn:
        conn.execute('update console_connection_configs set ps5_selection_id=%s where console_id=%s',
                     (selection['selection_id'], w['console']['id']))
    r = reservation(w, make_user('roomplayer'), n)
    with tx() as conn:
        s = insert(conn, 'game_sessions', dict(reservation_id=r['id'], user_id=r['user_id'],
            console_id=r['console_id'], status='active', first_connected_at=n, adapter_method='remote_play_native',
            contract_starts_at=n, contract_ends_at=r['ends_at']))
        ref = console_ref(conn, r['console_id'])
    grant = operational_leases.acquire(ref)
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
    return w, r, s, grant


def test_existing_session_can_reconnect_and_offer_while_disabled(admitted):
    w, r, s, grant = admitted
    with tx() as conn:
        ref = console_ref(conn, r['console_id'])
        assert sessions.prepare_session(conn, r)['id'] == s['id']
    association = ps5_psn.association_for_dispatch(ref, {'capabilities': ['ps5_psn_v1']},
        {'action': 'stream/webrtc', 'session_id': str(s['id'])})
    assert association['device_uid'] == 'ab' * 32
    assert operational_leases.for_dispatch(ref, 'stream/webrtc')['generation'] == grant['generation']


@pytest.mark.parametrize('condition', ['expired', 'ended', 'profile', 'ready', 'released'])
def test_disabled_rejects_session_without_live_authority(admitted, freeze, condition):
    w, r, s, grant = admitted
    with tx() as conn:
        if condition == 'ended':
            conn.execute("update game_sessions set status='ended' where id=%s", (s['id'],))
        elif condition == 'profile':
            conn.execute('update game_sessions set profile_interrupted_at=clock_timestamp() where id=%s', (s['id'],))
        elif condition == 'ready':
            conn.execute("update game_sessions set status='ready',first_connected_at=null where id=%s", (s['id'],))
    if condition == 'expired':
        freeze(r['ends_at'] + timedelta(seconds=1))
    elif condition == 'released':
        assert operational_leases.release(grant, confirmed=True)
    with tx() as conn:
        ref = console_ref(conn, r['console_id'])
    with pytest.raises(AppError) as error:
        ps5_psn.association_for_dispatch(ref, {'capabilities': ['ps5_psn_v1']},
            {'action': 'stream/webrtc', 'session_id': str(s['id'])})
    assert error.value.code == 'ps5_psn_disabled'


def test_disabled_blocks_first_admission_before_session_insert(selected_world, freeze):
    w = selected_world
    n = freeze(at(2, 8))
    r = reservation(w, make_user('newroomplayer'), n, status='confirmed')
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='internet_psn' where console_id=%s",
                     (r['console_id'],))
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
    with tx() as conn:
        with pytest.raises(AppError) as error:
            sessions.prepare_session(conn, r)
        assert error.value.code == 'ps5_psn_disabled'
        assert not conn.execute('select 1 from game_sessions where reservation_id=%s', (r['id'],)).fetchone()


def test_disabled_time_up_ends_current_without_admitting_successor(admitted, freeze):
    w, r, s, _ = admitted
    n = freeze(r['ends_at'])
    with tx() as conn:
        next_reservation = insert(conn, 'reservations', dict(code='ROOM-NEXT', user_id=r['user_id'],
            game_id=r['game_id'], console_id=r['console_id'], assignment_id=r['assignment_id'],
            mode='scheduled', minutes=10, starts_at=n, ends_at=n+timedelta(minutes=10),
            blocked_until=n+timedelta(minutes=10), price_cents=100, total_cents=100, status='confirmed'))
        sessions.end_session(conn, s, 'time_up')
    with tx() as conn:
        ended = conn.execute('select * from game_sessions where id=%s', (s['id'],)).fetchone()
        assert ended['status'] == 'ended' and ended['agent_cleanup_pending']
        assert not conn.execute('select 1 from game_sessions where reservation_id=%s', (next_reservation['id'],)).fetchone()
