"""Card #357: spectator-token devolve os servidores ICE estáticos configurados (sem banco/rede)."""
import contextlib
import datetime
import uuid
from types import SimpleNamespace

from app.routers import play
from app.services import spectator_authority


def _call(monkeypatch, servers):
    monkeypatch.setattr(play.settings, 'webrtc_ice_servers', servers, raising=False)
    monkeypatch.setattr(play, 'tx', lambda: contextlib.nullcontext(object()))
    monkeypatch.setattr(play, '_own_reservation', lambda *a: {})
    monkeypatch.setattr(play, '_spectator_review_gate', lambda: None)
    monkeypatch.setattr(spectator_authority, 'issue', lambda *a: (
        'tok', {'expires_at': datetime.datetime(2030, 1, 1, tzinfo=datetime.timezone.utc)}))
    response = SimpleNamespace(headers={})
    principal = SimpleNamespace(user_id=str(uuid.uuid4()))
    body = play.SpectatorAttemptIn(attempt_id=uuid.uuid4())
    result = play.spectator_token(uuid.uuid4(), body, response, principal)
    assert response.headers['Cache-Control'] == 'no-store'
    return result


def test_token_returns_configured_static_ice_servers(monkeypatch):
    servers = [{'urls': 'stun:stun.example.invalid:19302'}]
    result = _call(monkeypatch, servers)
    assert result['token'] == 'tok'
    assert result['ice_servers'] == servers


def test_token_returns_empty_list_when_no_ice_configured(monkeypatch):
    assert _call(monkeypatch, [])['ice_servers'] == []
