import pytest

from app.routers import admin  # Inicializa os routers na mesma ordem da aplicação.
from app.services import streamers
from app.services import streamer_link


class Connection:
    def __init__(self, destinations):
        self.destinations = destinations

    def execute(self, query, params):
        assert "user_id=%s" in query and "kind='pix'" in query
        return self

    def fetchone(self):
        return self.destinations


@pytest.mark.parametrize(('streamer', 'owner', 'expected'), [
    ('a@example.com', 'A@example.com', True),
    ('a@example.com', 'b@example.com', False),
    ('529.982.247-25', '52998224725', True),
    (None, 'a@example.com', None),
    ('a@example.com', None, None),
    ('inválido', 'a@example.com', None),
])
def test_same_owner_pix(monkeypatch, streamer, owner, expected):
    monkeypatch.setattr(streamers, '_safe_pix_of', lambda value, **kwargs: value)
    row = {'destination_enc': owner} if owner else None
    assert streamers.same_as_owner_pix(Connection(row), 'self', streamer) is expected


def test_access_without_streamer(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(streamer_link, '_require_personal', lambda principal: None)
    monkeypatch.setattr(streamer_link, 'linked', lambda conn, user_id: None)
    assert streamer_link.access(None, SimpleNamespace(user_id='self')) == {
        'linked': False, 'same_as_owner_pix': None}
