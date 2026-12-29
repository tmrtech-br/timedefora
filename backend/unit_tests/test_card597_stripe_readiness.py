"""P8: a leitura externa e a revalidação transacional não compartilham travas."""
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from app.core.errors import AppError
from app.services import stripe_readiness as readiness


@pytest.fixture
def env(monkeypatch):
    state = {'required': True, 'selected': True, 'configured': True,
             'row': {'account_id': 'acct_test', 'status': 'active', 'version': '1',
                     'last_synced_at': datetime(2026, 1, 1, tzinfo=timezone.utc)},
             'sync': 'active', 'calls': 0, 'locked': False}

    @contextmanager
    def tx():
        assert not state['locked'], 'consulta externa não deve ocorrer com transação de operação aberta'
        class Conn:
            def execute(self, *args):
                return None
        yield Conn()

    def sync(_):
        assert not state['locked']
        state['calls'] += 1
        if isinstance(state['sync'], Exception):
            raise state['sync']
        return state['sync']

    monkeypatch.setattr(readiness, 'tx', tx)
    monkeypatch.setattr(readiness.settings, 'stripe_test_user_ids', ('owner', 'other'))
    monkeypatch.setattr(readiness, 'get_settings', lambda conn: {'stripe_required_to_publish': state['required']})
    monkeypatch.setattr(readiness.stripe_provider, 'selected_for', lambda conn, uid: state['selected'])
    monkeypatch.setattr(readiness.stripe_provider, 'configured', lambda: state['configured'])
    monkeypatch.setattr(readiness.stripe_accounts, 'sync', sync)
    monkeypatch.setattr(readiness, 'one', lambda conn, sql, params: state['row'])
    monkeypatch.setattr(readiness.owner_terms, 'lock', lambda conn: None)
    return state


def test_default_is_off():
    from app.services.settings_store import DEFAULTS
    assert DEFAULTS['stripe_required_to_publish'] is False


@pytest.mark.parametrize('change', ['account_id', 'status'])
def test_revalidates_account_after_external_read(env, change):
    token = readiness.prepare('owner')
    assert token and env['calls'] == 1
    env['row'] = dict(env['row'])
    env['row'][change] = {'account_id': 'other', 'status': 'restricted', 'version': '2',
                          'last_synced_at': datetime(2026, 2, 1, tzinfo=timezone.utc)}[change]
    env['locked'] = True
    assert not readiness.ready(object(), 'owner', token)
    with pytest.raises(AppError) as exc:
        readiness.require(object(), 'owner', token)
    assert exc.value.code == 'stripe_account_required'


@pytest.mark.parametrize('change', ['last_synced_at', 'version'])
def test_newer_equivalent_read_does_not_invalidate(env, change):
    token = readiness.prepare('owner')
    env['row'][change] = {'last_synced_at': datetime(2026, 2, 1, tzinfo=timezone.utc), 'version': '2'}[change]
    assert readiness.ready(object(), 'owner', token)
    assert readiness.booking_ready(object(), 'owner', token)


def test_two_concurrent_preparations_accept_same_active_account(env):
    first = readiness.prepare('owner')
    env['row']['version'] = '2'
    second = readiness.prepare('owner')
    assert readiness.ready(object(), 'owner', first)
    assert readiness.booking_ready(object(), 'owner', second)
    env['row']['status'] = 'restricted'
    assert not readiness.booking_ready(object(), 'owner', first)
    assert not readiness.ready(object(), 'owner', second)


@pytest.mark.parametrize('status', ['restricted', None])
def test_external_failure_fails_closed(env, status):
    env['sync'] = status
    assert readiness.prepare('owner') is None
    assert not readiness.ready(object(), 'owner', None)


def test_outage_allows_only_nonrestricted_existing_console(env, monkeypatch):
    monkeypatch.setattr(readiness, '_unavailable', lambda user_id, cause='provider': (str(user_id), None, None, 'unavailable', None))
    env['sync'] = RuntimeError('indisponível')
    token = readiness.prepare('owner')
    assert not readiness.ready(object(), 'owner', token)
    assert readiness.booking_ready(object(), 'owner', token)
    env['row']['status'] = 'restricted'
    assert not readiness.booking_ready(object(), 'owner', token)


def test_flag_allowlist_and_activation_race(env):
    env['required'] = False
    assert readiness.prepare('owner') is None
    assert readiness.ready(object(), 'owner', None)
    assert env['calls'] == 0
    env['required'] = True
    assert not readiness.ready(object(), 'owner', None)
    env['selected'] = False
    assert readiness.ready(object(), 'owner', None)


def test_token_cannot_be_reused_by_another_owner(env):
    token = readiness.prepare('owner')
    assert readiness.ready(object(), 'owner', token)
    assert not readiness.ready(object(), 'other', token)


def test_preexisting_console_allows_pending_but_not_restricted(env):
    env['row']['status'] = env['sync'] = 'pending'
    token = readiness.prepare('owner')
    assert not readiness.ready(object(), 'owner', token)
    assert readiness.booking_ready(object(), 'owner', token)
    env['row']['status'] = 'restricted'
    assert not readiness.booking_ready(object(), 'owner', token)


def test_unlinked_account_is_locked_and_new_link_invalidates_token(env):
    env['row'] = {'account_id': None, 'status': 'pending', 'last_synced_at': None, 'version': '1'}
    env['sync'] = None
    token = readiness.prepare('owner')
    assert readiness.booking_ready(object(), 'owner', token)
    assert not readiness.ready(object(), 'owner', token)
    env['row']['account_id'] = 'new_account'
    assert not readiness.booking_ready(object(), 'owner', token)


def test_restricted_unlinked_account_still_blocks_booking(env):
    env['row'] = {'account_id': None, 'status': 'restricted', 'last_synced_at': None, 'version': '1'}
    env['sync'] = None
    assert readiness.prepare('owner') is None
    assert not readiness.booking_ready(object(), 'owner', None)


@pytest.mark.parametrize('payload, expected', [
    ('{"pix_key":"titular@example.com"}', True),
    ('{"pix_key":"sem-arroba"}', False),
    ('{"pix_key":null}', False),
    ('não é JSON', False),
])
def test_pix_guard_revalidates_decrypted_destination(monkeypatch, payload, expected):
    from app.services import owner_payouts
    from types import SimpleNamespace
    monkeypatch.setattr(readiness, 'required', lambda *args: True)
    monkeypatch.setattr(owner_payouts.security, 'decrypt', lambda _: payload)
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: {'destination_enc': 'fake'}))
    assert owner_payouts.has_pix_key(conn, 'owner') is expected


def test_legacy_pix_preserved_when_requirement_does_not_apply(monkeypatch):
    from app.services import owner_payouts
    from types import SimpleNamespace
    monkeypatch.setattr(readiness, 'required', lambda *args: False)
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: {'exists': 1}))
    assert owner_payouts.has_pix_key(conn, 'owner')


def test_streamer_without_pix_is_unchanged_outside_requirement(monkeypatch):
    from app.services import streamers
    monkeypatch.setattr(readiness, 'streamer_user', lambda *args: 'owner')
    monkeypatch.setattr(readiness, 'required', lambda *args: False)
    streamers._require_receiving(object(), 'streamer', {'commission_bps': 1000, 'destination_enc': None}, None)
