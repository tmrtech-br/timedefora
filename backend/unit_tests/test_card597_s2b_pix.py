from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.routers import admin  # carrega as rotas na mesma ordem da aplicação
from app.routers import streamer_portal as portal


@pytest.fixture
def env(monkeypatch):
    rows = {
        'a': {'id': 'a', 'user_id': 'ua', 'name': 'A', 'status': 'active', 'destination_enc': 'encrypted-a', 'destination_masked': '••••aa', 'pix_key_type': 'email', 'pix_updated_at': None},
        'b': {'id': 'b', 'user_id': 'ub', 'name': 'B', 'status': 'active', 'destination_enc': 'encrypted-b', 'destination_masked': '••••bb', 'pix_key_type': 'email', 'pix_updated_at': None},
    }
    @contextmanager
    def tx(*args):
        yield object()
    def one(conn, sql, args):
        if 'policy_acceptances' in sql:
            return {'ok': 1}
        if 'password_hash' in sql:
            return {'password_hash': 'hash', 'email': 'user@example.test'}
        if 'from streamers' in sql:
            row = rows.get(args[0])
            return row if row and (len(args) == 1 or row['user_id'] == args[1] and row['status'] != 'archived') else None
        raise AssertionError(sql)
    def edit(conn, sid, data, pix, clear, **kwargs):
        assert kwargs['stripe_token'] == 'prepared'
        rows[sid].update(destination_enc='ciphertext', destination_masked='••••' + pix[1][-2:], pix_key_type=pix[0], pix_updated_at='2026-12-29T00:00:00+00:00')
    monkeypatch.setattr(portal, 'tx', tx)
    monkeypatch.setattr(portal, 'one', one)
    monkeypatch.setattr(portal.streamers, '_lock', lambda conn, sid: rows[sid])
    monkeypatch.setattr(portal.streamers, 'edit', edit)
    monkeypatch.setattr(portal.security, 'rate_limit', lambda *args: None)
    monkeypatch.setattr(portal.security, 'verify_password', lambda pw_hash, password: password == 'correct')
    monkeypatch.setattr(portal.stripe_readiness, 'prepare', lambda uid: 'prepared')
    monkeypatch.setattr(portal, 'audit_event', lambda *args, **kwargs: None)
    monkeypatch.setattr(portal.streamer_link, '_tell', lambda *args: None)
    return rows


def principal(user, mfa=True):
    return SimpleNamespace(user_id=user, mfa_enabled=mfa, mfa_verified=mfa)


def test_pix_isolation_and_masking(env):
    key = 'alice@example.com'
    body = portal.StreamerPixIn(pix_key_type='email', pix_key=key, current_password='correct')
    result = portal.save_pix(body, (principal('ua'), env['a']))
    assert result['pix_masked'] == '••••om' and result['has_pix']
    assert key not in str(result) and 'ciphertext' not in str(result)
    assert portal.get_pix((principal('ub'), env['b']))['pix_masked'] == '••••bb'
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua'), env['b']))
    assert error.value.code == 'streamer_not_linked'
    assert env['b']['destination_enc'] == 'encrypted-b'


@pytest.mark.parametrize('key,kind,password,mfa,expected', [
    ('bad', 'email', 'correct', True, 'invalid_pix_key'),
    ('alice@example.com', 'email', 'wrong', True, 'invalid_password'),
    ('alice@example.com', 'email', 'correct', False, 'mfa_required'),
])
def test_rejects_invalid_credentials_and_pix(env, key, kind, password, mfa, expected):
    body = portal.StreamerPixIn(pix_key_type=kind, pix_key=key, current_password=password)
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua', mfa), env['a']))
    assert error.value.code == expected
    assert env['a']['destination_enc'] == 'encrypted-a'


def test_archived_and_missing_terms_rejected(env, monkeypatch):
    body = portal.StreamerPixIn(pix_key_type='email', pix_key='alice@example.com', current_password='correct')
    env['a']['status'] = 'archived'
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua'), env['a']))
    assert error.value.code == 'streamer_not_linked'
    env['a']['status'] = 'active'
    monkeypatch.setattr(portal, 'one', lambda *args: None)
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua'), env['a']))
    assert error.value.code == 'terms_required'


def test_pix_access_translates_terms_error(monkeypatch):
    def reject(_):
        raise AppError(403, 'streamer_terms_required', 'termos')
    monkeypatch.setattr(portal, 'linked_streamer', reject)
    with pytest.raises(AppError) as error:
        portal.pix_access(principal('ua'))
    assert error.value.code == 'terms_required'


def test_confirmation_code_required_without_password(env, monkeypatch):
    original_one = portal.one
    def one(conn, sql, args):
        if 'password_hash' in sql:
            return {'password_hash': None, 'email': 'user@example.test'}
        if 'password_reset_tokens' in sql:
            return None
        return original_one(conn, sql, args)
    monkeypatch.setattr(portal, 'one', one)
    body = portal.StreamerPixIn(pix_key_type='email', pix_key='alice@example.com', confirmation_code='12345678')
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua'), env['a']))
    assert error.value.code == 'invalid_confirmation'
    assert env['a']['destination_enc'] == 'encrypted-a'


def test_access_preserves_pix_and_retention(monkeypatch):
    from app.services import streamer_link, streamer_retention
    mine = {'id': 'a', 'name': 'Canal', 'status': 'active', 'owner_authorized': False,
            'destination_enc': 'segredo-cifrado', 'destination_masked': '••••aa', 'pix_key_type': 'email'}
    monkeypatch.setattr(streamer_link, 'linked', lambda conn, user_id: mine)
    monkeypatch.setattr(streamer_link, 'current_terms', lambda conn: {'id': 'terms'})
    monkeypatch.setattr(streamer_link, 'accepted_at', lambda conn, user_id, terms_id: 'data')
    monkeypatch.setattr(streamer_retention, 'at_risk', lambda conn, streamer_id: {'amount_cents': 123})
    user = SimpleNamespace(user_id='ua', roles={'client'}, is_staff=False)
    result = streamer_link.access(object(), user)
    assert result['retention'] == {'amount_cents': 123}
    assert result['has_pix'] is True and result['pix_masked'] == '••••aa'
    assert result['pix_key_type'] == 'email' and 'segredo-cifrado' not in str(result)
