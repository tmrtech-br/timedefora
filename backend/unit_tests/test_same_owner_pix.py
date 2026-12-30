import pytest
import json
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.routers import admin  # Inicializa os routers na mesma ordem da aplicação.
from app.core import security
from app.services import streamers
from app.services import streamer_link


class Connection:
    def __init__(self, destinations):
        self.destinations = destinations

    def execute(self, query, params):
        assert "user_id=%s" in query and "kind='pix'" in query
        assert params == ('self',)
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


@pytest.mark.parametrize(('streamer', 'owner', 'expected'), [
    ('529.982.247-25', '52998224725', True),
    ('+55 (11) 98765-4321', '+5511987654321', True),
    ('Alice@Example.COM', 'alice@example.com', True),
    ('alice@example.com', 'bruno@example.com', False),  # Mesma máscara: ••••om.
    ('11.222.333/0001-81', '11222333000181', True),
    ('550E8400-E29B-41D4-A716-446655440000', '550e8400-e29b-41d4-a716-446655440000', True),
    (None, 'alice@example.com', None),
    ('alice@example.com', None, None),
])
def test_encrypted_destinations(monkeypatch, streamer, owner, expected):
    monkeypatch.setattr(security, '_aes', lambda: AESGCM(b'\x01' * 32))
    encrypt = lambda key: security.encrypt(json.dumps({'pix_key': key})) if key else None
    owner_token = encrypt(owner)
    row = {'destination_enc': owner_token} if owner_token else None
    assert streamers.same_as_owner_pix(Connection(row), 'self', encrypt(streamer)) is expected


@pytest.mark.parametrize('broken_side', ['streamer', 'owner'])
@pytest.mark.parametrize('invalid_json', [False, True])
def test_unreadable_destination_returns_none(monkeypatch, broken_side, invalid_json):
    monkeypatch.setattr(security, '_aes', lambda: AESGCM(b'\x01' * 32))
    valid = security.encrypt(json.dumps({'pix_key': 'alice@example.com'}))
    broken = security.encrypt('not json') if invalid_json else 'not-a-ciphertext'
    streamer = broken if broken_side == 'streamer' else valid
    owner = broken if broken_side == 'owner' else valid
    assert streamers.same_as_owner_pix(Connection({'destination_enc': owner}), 'self', streamer) is None
