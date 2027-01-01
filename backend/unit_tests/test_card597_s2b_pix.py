from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.core import timeutil
from app.core.errors import AppError
from app.services import settings_store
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
        if 'from mfa_factors' in sql:
            return {'confirmed_at': timeutil.now() - timedelta(hours=25)}
        if 'password_hash' in sql:
            return {'password_hash': 'hash', 'email': 'user@example.test'}
        if 'from streamers' in sql:
            row = rows.get(args[0])
            return row if row and (len(args) == 1 or row['user_id'] == args[1] and row['status'] != 'archived') else None
        raise AssertionError(sql)
    def edit(conn, sid, data, pix, clear, **kwargs):
        assert kwargs['pix_only_self_service'] is True
        rows[sid].update(destination_enc='ciphertext', destination_masked='••••' + pix[1][-2:], pix_key_type=pix[0], pix_updated_at=timeutil.now())
    monkeypatch.setattr(portal, 'tx', tx)
    monkeypatch.setattr(portal.streamer_terms, 'promote', lambda conn: None)
    monkeypatch.setattr(portal, 'one', one)
    monkeypatch.setattr(portal.streamers, '_lock', lambda conn, sid: rows[sid])
    monkeypatch.setattr(portal.streamers, 'edit', edit)
    monkeypatch.setattr(portal.security, 'rate_limit', lambda *args: None)
    monkeypatch.setattr(portal.security, 'verify_password', lambda pw_hash, password: password == 'correct')
    monkeypatch.setattr(settings_store, 'get_settings', lambda conn: {'streamer_pix_mfa_cooldown_hours': 24})
    monkeypatch.setattr(portal.streamer_retention, 'has_pix', lambda row: bool(row['destination_enc']))
    monkeypatch.setattr(portal.streamers, 'owner_match_reasons', lambda conn, row: [])
    monkeypatch.setattr(portal.streamers, 'same_as_owner_pix', lambda conn, user_id, dest: None)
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
    def reject(_, **kwargs):
        raise AppError(403, 'streamer_terms_required', 'termos')
    monkeypatch.setattr(portal, '_linked_streamer', reject)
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


def test_access_preserves_pix(monkeypatch):
    from app.services import streamer_link, streamer_retention, streamers
    mine = {'id': 'a', 'name': 'Canal', 'status': 'active', 'owner_authorized': False,
            'destination_enc': 'segredo-cifrado', 'destination_masked': '••••aa', 'pix_key_type': 'email'}
    monkeypatch.setattr(streamer_link, 'linked', lambda conn, user_id: mine)
    monkeypatch.setattr(streamer_link, 'current_terms', lambda conn: {'id': 'terms'})
    monkeypatch.setattr(streamer_link, 'accepted_at', lambda conn, user_id, terms_id: 'data')
    monkeypatch.setattr(streamer_retention, 'has_pix', lambda row: bool(row['destination_enc']))
    monkeypatch.setattr(streamers, 'same_as_owner_pix', lambda conn, user_id, dest: None)
    monkeypatch.setattr(streamer_link.streamer_terms, 'upcoming', lambda conn: None)
    user = SimpleNamespace(user_id='ua', roles={'client'}, is_staff=False)
    result = streamer_link.access(object(), user)
    assert 'retention' not in result          # card 656: não há mais valor com prazo para expirar
    assert result['has_pix'] is True and result['pix_masked'] == '••••aa'
    assert result['pix_key_type'] == 'email' and 'segredo-cifrado' not in str(result)


def test_payout_rejects_destination_changed_before_payment(monkeypatch):
    from app.services import streamers
    now = timeutil.now()
    row = {'id': 'a', 'pix_updated_at': now, 'destination_enc': 'encrypted'}
    def lookup(conn, sql, args):
        return None if 'streamer_payouts' in sql else row
    monkeypatch.setattr(streamers, 'one', lookup)
    monkeypatch.setattr(streamers.payout_deadline, 'lock', lambda conn: None)
    with pytest.raises(AppError) as error:
        streamers.pay(object(), 'a', expected_amount_cents=100,
                      expected_pix_updated_at=now - timedelta(seconds=1), paid_on=None,
                      proof_url=None, notes='', idempotency_key='request-123', by_user='admin')
    assert error.value.code == 'destination_changed'


def test_pix_cooldown_blocks_new_factor(env, monkeypatch):
    original = portal.one
    def lookup(conn, sql, args):
        if 'from mfa_factors' in sql:
            return {'confirmed_at': timeutil.now() - timedelta(hours=23)}
        return original(conn, sql, args)
    monkeypatch.setattr(portal, 'one', lookup)
    body = portal.StreamerPixIn(pix_key_type='email', pix_key='alice@example.com', current_password='correct')
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua'), env['a']))
    assert error.value.code == 'mfa_cooldown'
    assert env['a']['destination_enc'] == 'encrypted-a'


@pytest.mark.parametrize('before,after', [(['pix_key'], []), ([], ['pix_key'])])
def test_pix_match_changes_audited_and_only_admin_notified(env, monkeypatch, before, after):
    matches = iter([before, after])
    audit = []
    notices = []
    monkeypatch.setattr(portal.streamers, 'owner_match_reasons', lambda conn, row: next(matches))
    monkeypatch.setattr(portal, 'audit_event', lambda *args, **kwargs: audit.append(kwargs['details']))
    monkeypatch.setattr(portal.streamer_link, '_tell', lambda *args: notices.append(args))
    body = portal.StreamerPixIn(pix_key_type='email', pix_key='alice@example.com', current_password='correct')
    result = portal.save_pix(body, (principal('ua'), env['a']))
    assert audit[0]['owner_match_before'] == before and audit[0]['owner_match_after'] == after
    assert 'pix_key' in notices[0][-1] and 'pix_key' not in notices[0][-2]
    assert 'alice@example.com' not in str(audit) + str(notices) + str(result)
    assert audit[0]['pix_masked'] == '••••om' and audit[0]['changed_at']


def test_pix_rate_limit_refusal_stops_write(env, monkeypatch):
    from app.core.errors import too_many
    def limited(*args):
        raise too_many()
    monkeypatch.setattr(portal.security, 'rate_limit', limited)
    body = portal.StreamerPixIn(pix_key_type='email', pix_key='alice@example.com', current_password='correct')
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua'), env['a']))
    assert error.value.code == 'rate_limited' and env['a']['destination_enc'] == 'encrypted-a'


def test_confirmation_code_is_single_use(env, monkeypatch):
    original = portal.one
    state = {'used': False}
    class Conn:
        def execute(self, sql, args):
            assert 'update password_reset_tokens set used_at' in sql
            state['used'] = True
    @contextmanager
    def tx(*args):
        yield Conn()
    def lookup(conn, sql, args):
        if 'password_hash' in sql:
            return {'password_hash': None, 'email': 'user@example.test'}
        if 'password_reset_tokens' in sql:
            assert args[1] == portal._pix_code_hash('ua', 'user@example.test', '12345678')
            return None if state['used'] else {'id': 'token'}
        return original(conn, sql, args)
    monkeypatch.setattr(portal, 'tx', tx)
    monkeypatch.setattr(portal.streamer_terms, 'promote', lambda conn: None)
    monkeypatch.setattr(portal, 'one', lookup)
    body = portal.StreamerPixIn(pix_key_type='email', pix_key='alice@example.com', confirmation_code='12345678')
    assert portal.save_pix(body, (principal('ua'), env['a']))['has_pix']
    with pytest.raises(AppError) as error:
        portal.save_pix(body, (principal('ua'), env['a']))
    assert error.value.code == 'invalid_confirmation'


def test_pix_only_edit_does_not_require_inactive_stripe(monkeypatch):
    from app.services import streamers
    old_stamp = timeutil.now()
    before = {'id': 'a', 'name': 'Canal', 'status': 'active', 'email': 'a@example.test',
              'commission_bps': 1000, 'pix_updated_at': old_stamp, 'destination_enc': None}
    state = dict(before)
    monkeypatch.setattr(streamers, '_lock', lambda conn, sid: dict(state))
    monkeypatch.setattr(streamers, '_pix_columns', lambda kind, key: {
        'destination_enc': 'cipher', 'pix_key_type': kind, 'destination_masked': '••••om',
        'pix_updated_at': old_stamp})
    monkeypatch.setattr(streamers, 'one', lambda conn, sql, args: state)
    def update(conn, table, sid, changed):
        state.update(changed)
    monkeypatch.setattr(streamers, 'update', update)
    monkeypatch.setattr(streamers, 'audit_event', lambda *args, **kwargs: None)
    monkeypatch.setattr(streamers, '_require_receiving', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('Stripe não deve ser consultado')))
    result = streamers.edit(object(), 'a', {}, ('email', 'alice@example.com'), False,
                            include_owner_match=False, pix_only_self_service=True)
    assert result['pix_key_type'] == 'email' and state['destination_enc'] == 'cipher'
    assert state['pix_updated_at'] > old_stamp
    with pytest.raises(ValueError):
        streamers.edit(object(), 'a', {'status': 'active'}, ('email', 'alice@example.com'), False,
                       include_owner_match=False, pix_only_self_service=True)


def test_streamer_mfa_activation_sends_notice(monkeypatch):
    from app.services import auth
    notices = []
    class Cursor:
        def __init__(self, row):
            self.row = row
        def fetchone(self):
            return self.row
    class Conn:
        def execute(self, sql, args=()):
            if 'from mfa_factors' in sql:
                return Cursor({'id': 'factor'})
            if 'from streamers' in sql:
                return Cursor({'ok': 1})
            return Cursor(None)
    @contextmanager
    def attempt(*args):
        yield Conn()
    monkeypatch.setattr(auth, '_mfa_attempt', attempt)
    monkeypatch.setattr(auth, '_check_totp', lambda *args: True)
    monkeypatch.setattr(auth, 'insert', lambda *args, **kwargs: None)
    monkeypatch.setattr(auth, 'audit_event', lambda *args, **kwargs: None)
    monkeypatch.setattr(auth.notifications, 'notify', lambda *args, **kwargs: notices.append((args, kwargs)))
    assert len(auth.mfa_confirm('ua', 'session', '123456')) == 8
    assert notices[0][0][2] == 'streamer_access'
    assert '123456' not in str(notices)


def test_manual_payout_requires_timestamp_with_timezone():
    from pydantic import ValidationError
    from app.routers.streamers import StreamerPayoutIn
    payload = {'expected_amount_cents': 100, 'idempotency_key': 'payment-123'}
    with pytest.raises(ValidationError):
        StreamerPayoutIn(**payload)
    with pytest.raises(ValidationError):
        StreamerPayoutIn(**payload, expected_pix_updated_at='2026-12-01T10:00:00')
    assert StreamerPayoutIn(**payload, expected_pix_updated_at=None).expected_pix_updated_at is None


def test_paused_without_history_can_access_pix(monkeypatch):
    @contextmanager
    def connection():
        yield object()
    user = SimpleNamespace(user_id='ua', is_staff=False, roles={'client'})
    mine = {'id': 'a', 'status': 'paused'}
    monkeypatch.setattr(portal, 'tx', connection)
    monkeypatch.setattr(portal.streamer_link, 'linked', lambda conn, uid: mine)
    def lookup(conn, sql, args):
        assert 'policy_acceptances' in sql
        return {'accepted': True}
    monkeypatch.setattr(portal, 'one', lookup)
    monkeypatch.setattr(portal.streamer_terms, 'promote', lambda conn: None)
    assert portal.pix_access(user) == (user, mine)


def test_email_code_request_requires_password_when_account_has_one(env):
    with pytest.raises(AppError) as error:
        portal.pix_confirmation((principal('ua'), env['a']))
    assert error.value.code == 'password_required'


def test_invalid_saved_key_is_not_reported_as_pix(monkeypatch):
    monkeypatch.setattr(portal.streamer_retention, 'has_pix', lambda row: False)
    monkeypatch.setattr(portal.streamers, 'same_as_owner_pix', lambda conn, user_id, dest: None)
    result = portal._pix_state(object(), 'ua', {'destination_enc': 'cipher', 'destination_masked': '••••xx',
                                'pix_key_type': 'email', 'pix_updated_at': None})
    assert result['has_pix'] is False
