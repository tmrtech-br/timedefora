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
    assert 'IP' in response.json()['message']
    session = _row('select * from game_sessions where reservation_id=%s', rid)
    assert session is None or (session['status'] == 'ready' and session['first_connected_at'] is None)
    assert not _row('''select 1 from session_input_tokens t join game_sessions s on s.id=t.session_id
                       where s.reservation_id=%s and t.revoked_at is null''', rid)
    assert not _row('''select 1 from session_connections c join game_sessions s on s.id=c.session_id
                       where s.reservation_id=%s and c.disconnected_at is null''', rid)


def test_happy_start_activates_only_after_agent_confirmation(world, freeze, monkeypatch):
    user, rid = _paid(world, freeze, at(2, 8))
    adapter = _ADAPTERS['simulated']
    original = adapter.start_stream
    def start(ref, sid):
        session = _row('select * from game_sessions where id=%s', sid)
        assert session['status'] == 'ready' and session['first_connected_at'] is None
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
