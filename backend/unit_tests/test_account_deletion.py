"""Regressões MEL-0105 que não precisam de banco nem serviços externos."""
import sys
from pathlib import Path
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import settings
from app.core.errors import AppError
from app.services import account_deletion as deletion, deletion_email


def test_email_canonical_and_versioned(monkeypatch):
    monkeypatch.setattr(settings, 'deletion_email_hmac_keys', '{"v1":"' + 'x' * 32 + '","v2":"' + 'y' * 32 + '"}')
    monkeypatch.setattr(settings, 'deletion_email_hmac_version', 'v2')
    assert deletion_email.fingerprints('  Pessoa@EXAMPLE.COM ') == deletion_email.fingerprints('pessoa@example.com')
    prints = deletion_email.fingerprints('pessoa@example.com')
    assert len(prints) == 2 and prints['v1'] != prints['v2']
    assert all(len(v) == 64 for v in prints.values())


@pytest.mark.parametrize('keys', ['', '{}', '{"v1":"short"}', 'invalid'])
def test_email_missing_key_fails_closed(monkeypatch, keys):
    monkeypatch.setattr(settings, 'deletion_email_hmac_keys', keys)
    with pytest.raises(AppError) as exc:
        deletion_email.fingerprints('pessoa@example.com')
    assert exc.value.status == 503


@pytest.mark.parametrize('stored,password', [(None, ''), (None, 'anything'), ('hash', ''), ('hash', 'wrong')])
def test_password_required_including_google(monkeypatch, stored, password):
    monkeypatch.setattr(deletion.security, 'rate_limit', lambda *a: None)
    monkeypatch.setattr(deletion.security, 'verify_password', lambda h, p: False)
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: {
        'password_hash': stored, 'status': 'active', 'deleted_at': None}))
    @contextmanager
    def attempt(*a):
        yield conn
    monkeypatch.setattr(deletion.auth, '_mfa_attempt', attempt)
    with pytest.raises(AppError) as exc:
        deletion.verify_identity('user', password, '')
    assert exc.value.status == 401


def test_avatar_cannot_escape_media(tmp_path):
    avatars = tmp_path / 'avatars'
    avatars.mkdir()
    outside = tmp_path / 'keep.txt'
    outside.write_text('keep')
    with pytest.raises(ValueError):
        deletion.avatar_path('/api/media/avatars/../keep.txt', tmp_path)
    assert outside.exists()


def test_avatar_removal_is_idempotent(tmp_path):
    avatars = tmp_path / 'avatars'
    avatars.mkdir()
    target = avatars / 'old.png'
    target.write_bytes(b'avatar')
    path = deletion.avatar_path('/api/media/avatars/old.png', tmp_path)
    path.unlink(missing_ok=True)
    path.unlink(missing_ok=True)
    assert not target.exists()
