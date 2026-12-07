"""BUG-0056: execute somente na CI com PostgreSQL descartável."""
import pytest

from app import worker
from app.gamebridge import AdapterError, AdapterResult
from app.gamebridge.registry import _ADAPTERS
from app.core.db import tx
from test_preparacao import _paid, _row
from conftest import at


@pytest.mark.parametrize('released', [False, True])
@pytest.mark.parametrize('failure', ['connecting', 'exception'])
def test_failed_start_does_not_activate_or_issue_input(world, freeze, monkeypatch, released, failure):
    user, rid = _paid(world, freeze, at(2, 8))
    if released:
        worker.tick()  # preparo pronto antes de trocar Wi-Fi por cabo
    adapter = _ADAPTERS['simulated']
    def start(*args):
        if failure == 'exception':
            raise AdapterError('agent_unreachable', 'Sem imagem no IP salvo.')
        return AdapterResult(False, False, 'Inconclusivo: confira rede/IP.', data={})
    monkeypatch.setattr(adapter, 'start_stream', start)
    response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 503
    assert 'IP' in response.json()['detail']
    session = _row('select * from game_sessions where reservation_id=%s', rid)
    assert session is None or (session['status'] == 'ready' and session['first_connected_at'] is None)
    assert not _row('''select 1 from session_input_tokens t join game_sessions s on s.id=t.session_id
                       where s.reservation_id=%s and t.revoked_at is null''', rid)
    assert not _row('''select 1 from session_connections c join game_sessions s on s.id=c.session_id
                       where s.reservation_id=%s and c.disconnected_at is null''', rid)


def test_happy_start_provisionally_activates_and_requires_agent_media(world, freeze, monkeypatch):
    user, rid = _paid(world, freeze, at(2, 8))
    adapter = _ADAPTERS['simulated']
    original = adapter.start_stream
    def start(ref, sid):
        session = _row('select * from game_sessions where id=%s', sid)
        # Main publishes activation before contacting the agent; failure must undo it.
        assert session['status'] == 'active' and session['first_connected_at'] == at(2, 8)
        assert ref.settings['require_media'] is True
        return original(ref, sid)
    monkeypatch.setattr(adapter, 'start_stream', start)
    response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 200, response.text
    session = _row('select * from game_sessions where reservation_id=%s', rid)
    assert session['status'] == 'active' and session['first_connected_at'] == at(2, 8)


def test_superseded_attempt_cannot_activate_after_agent_returns(world, freeze, monkeypatch):
    user, rid = _paid(world, freeze, at(2, 8))
    def start(ref, sid):
        with tx() as conn:
            conn.execute("""update session_input_tokens set revoked_at=clock_timestamp(),revoke_reason='reconnected'
                            where session_id=%s""", (sid,))
        return AdapterResult(True, True)
    monkeypatch.setattr(_ADAPTERS['simulated'], 'start_stream', start)
    response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 409 and response.json()['code'] == 'input_revoked'
    session = _row('select * from game_sessions where reservation_id=%s', rid)
    assert session['status'] == 'ready' and session['first_connected_at'] is None
    assert not _row('''select 1 from session_connections where session_id=%s
                       and disconnected_at is null''', session['id'])


def test_failed_rejoin_preserves_existing_clock(world, freeze, monkeypatch):
    user, rid = _paid(world, freeze, at(2, 8))
    assert user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    previous = _row('select * from game_sessions where reservation_id=%s', rid)
    freeze(at(2, 8, 1))
    monkeypatch.setattr(_ADAPTERS['simulated'], 'start_stream', lambda *args: AdapterResult(False, False))
    response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 503
    current = _row('select * from game_sessions where reservation_id=%s', rid)
    assert current['status'] == 'active'
    assert current['first_connected_at'] == previous['first_connected_at']
    assert current['contract_ends_at'] == previous['contract_ends_at']


def test_old_failed_start_does_not_undo_newer_join(world, freeze, monkeypatch):
    user, rid = _paid(world, freeze, at(2, 8))
    adapter = _ADAPTERS['simulated']
    original = adapter.start_stream
    newer = {}

    def start(ref, sid):
        # A second tab replaces this attempt while the agent call is in flight.
        monkeypatch.setattr(adapter, 'start_stream', original)
        response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
        assert response.status_code == 200, response.text
        newer.update(response.json())
        raise AdapterError('agent_unreachable', 'Sem imagem no IP salvo.')

    monkeypatch.setattr(adapter, 'start_stream', start)
    response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 503
    session = _row('select * from game_sessions where reservation_id=%s', rid)
    assert session['status'] == 'active' and session['first_connected_at'] == at(2, 8)
    assert _row('select 1 from session_connections where id=%s and disconnected_at is null',
                newer['connection_id'])


def test_first_native_join_keeps_browser_video_wait(world, freeze, monkeypatch):
    user, rid = _paid(world, freeze, at(2, 8))
    worker.tick()
    adapter = _ADAPTERS['simulated']
    monkeypatch.setattr(adapter, 'simulated', False)

    def start(ref, sid):
        session = _row('select * from game_sessions where id=%s', sid)
        assert ref.settings['require_media'] is True
        assert session['status'] == 'active'
        assert session['console_down_since'] == at(2, 8)
        assert session['console_agent_video_at'] == at(2, 8)
        return AdapterResult(True, False)

    monkeypatch.setattr(adapter, 'start_stream', start)
    response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 200, response.text
    session = _row('select * from game_sessions where reservation_id=%s', rid)
    # Agent media confirmation does not bypass the browser's video-ready signal.
    assert session['console_down_since'] == at(2, 8)
    assert _row('select 1 from session_console_outages where session_id=%s and ended_at is null',
                session['id'])


def test_failed_first_native_join_removes_provisional_video_wait(world, freeze, monkeypatch):
    user, rid = _paid(world, freeze, at(2, 8))
    worker.tick()
    adapter = _ADAPTERS['simulated']
    monkeypatch.setattr(adapter, 'simulated', False)
    monkeypatch.setattr(adapter, 'start_stream', lambda *args: AdapterResult(False, False))
    response = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 503
    session = _row('select * from game_sessions where reservation_id=%s', rid)
    assert session['status'] == 'ready' and session['first_connected_at'] is None
    assert session['console_down_since'] is None and session['console_agent_video_at'] is None
    assert not _row('select 1 from session_console_outages where session_id=%s and ended_at is null',
                    session['id'])
