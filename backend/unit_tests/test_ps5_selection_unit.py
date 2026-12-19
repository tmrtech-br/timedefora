"""Persistência privada: somente opções e identidades sintéticas, sem rede."""
import json
from unittest.mock import MagicMock, Mock

import pytest
from psycopg.errors import DeadlockDetected, ExclusionViolation, SerializationFailure

from app.core import security
from app.core.errors import AppError
from app.services import ps5_discovery as discovery
from app.services import ps5_selection as service
from test_ps5_discovery import env  # noqa: F401


@pytest.fixture
def store(env, monkeypatch):
    env.conn = MagicMock()
    env.rows = []
    monkeypatch.setattr(service, 'tx', discovery.tx)
    monkeypatch.setattr(service, 'diagnose_selection', lambda *a, **k: None)

    def one(conn, query, params):
        if 'insert into ps5_console_selections' in query:
            env.rows.append(params)
            return {'id': 'opaque-selection', 'revision': 1}
        if 'physical_device_id' in query:
            return {'physical_device_id': 'physical', 'owner_user_id': 'owner'}
        raise AssertionError(query)

    monkeypatch.setattr(service, 'one', one)
    # Resolver recebe exatamente a conexão usada pela escrita.
    original = discovery.resolve_option
    def resolve(*args, **kwargs):
        assert kwargs['conn'] is env.conn
        return original(*args, **kwargs)
    monkeypatch.setattr(service, 'resolve_option', resolve)
    return env


def option():
    return discovery.discover('console', 'account', owner_user_id='owner')['options'][0]['option_id']


def save(store, token, **kwargs):
    return service.persist_selection(token, 'console', 'account', owner_user_id='owner',
                                     conn=store.conn, **kwargs)


@pytest.mark.parametrize('destination', ['configuration', 'proposal'])
def test_persist_encrypted_and_only_return_opaque_reference(store, destination, caplog):
    result = save(store, option(), destination=destination)
    assert result == {'selection_id': 'opaque-selection', 'revision': 1}
    values = store.rows[0]
    assert security.decrypt(values[4]) == 'ab' * 32
    assert values[5] == security.hmac_hex('ps5-remoteplay-device-v1', 'ab' * 32)
    assert values[6] == 'Sala'
    assert 'ab' * 32 not in json.dumps(result) + caplog.text + str(values)
    assert store.conn.execute.called


@pytest.mark.parametrize('change', ['expired', 'tampered', 'account', 'owner', 'platform', 'disabled'])
def test_invalid_selection_never_writes(store, monkeypatch, change):
    monkeypatch.setattr(discovery.time, 'time', lambda: 1000)
    token = option()
    if change == 'expired':
        monkeypatch.setattr(discovery.time, 'time', lambda: 1301)
    elif change == 'tampered':
        token = ('A' if token[0] != 'A' else 'B') + token[1:]
    elif change == 'account':
        store.account['account_id'] = 'changed'
    elif change == 'owner':
        store.console['owner_user_id'] = 'changed'
    elif change == 'platform':
        store.console['platform_code'] = 'PS4'
    else:
        store.enabled = False
    with pytest.raises(AppError):
        save(store, token)
    assert not store.rows
    store.conn.execute.assert_not_called()


@pytest.mark.parametrize('error_type', [ExclusionViolation, DeadlockDetected, SerializationFailure])
def test_database_conflict_is_sanitized(store, monkeypatch, error_type):
    monkeypatch.setattr(service, 'one', Mock(side_effect=error_type('private-detail')))
    with pytest.raises(AppError) as error:
        save(store, option())
    assert error.value.code == 'ps5_selection_conflict'
    assert 'private-detail' not in str(error.value)


def test_invalid_destination_never_writes(store):
    with pytest.raises(ValueError):
        save(store, option(), destination='untrusted-column')
    store.conn.execute.assert_not_called()


@pytest.mark.parametrize('name', [None, 'Sala'])
def test_saved_selection_summary_exposes_only_reference_and_display_name(monkeypatch, name):
    monkeypatch.setattr(service, 'one', lambda *a: {'id': 'opaque', 'display_name': name})
    assert service.selection_summary(object(), 'console', 'opaque', 'account') == {
        'ps5_selection_id': 'opaque', 'ps5_display_name': name}


def test_summary_of_invalidated_selection_is_empty(monkeypatch):
    monkeypatch.setattr(service, 'one', lambda *a: None)
    assert service.selection_summary(object(), 'console', 'opaque', 'account') == {}


@pytest.mark.parametrize('secret', ['sony-private', 'private-token', 'ab' * 32])
def test_persisted_name_cannot_echo_private_identifier(store, secret):
    store.devices[0]['name'] = secret
    save(store, option())
    assert store.rows[0][6] == 'PS5'


def _violation(name):
    """ExclusionViolation com diag.constraint_name (diag é somente leitura)."""
    class Violation(ExclusionViolation):
        diag = type('Diag', (), {'constraint_name': name})()
    return Violation('private-detail')


@pytest.mark.parametrize('name,code', [
    ('ps5_console_selections_device_hmac_coalesce_excl', 'ps5_device_other_holder'),
    ('ps5_console_selections_physical_device_id_coalesce_excl', 'ps5_device_other_holder'),
    ('ps5_console_selections_device_hmac_physical_device_id_excl', 'ps5_device_identity_mismatch'),
    ('ps5_console_selections_physical_device_id_device_hmac_excl', 'ps5_device_identity_mismatch'),
    ('unknown_constraint', 'ps5_selection_conflict'), (None, 'ps5_selection_conflict')])
def test_constraint_name_maps_to_specific_error(name, code):
    exc = _violation(name)
    error = service._db_conflict(exc, None, 'c', 'a', None)
    assert error.code == code and error.status == 409
    assert 'private-detail' not in error.message


@pytest.mark.parametrize('error_type', [DeadlockDetected, SerializationFailure])
def test_transient_errors_ask_retry(error_type):
    error = service._db_conflict(error_type('x'), None, 'c', 'a', None)
    assert error.code == 'ps5_selection_conflict' and 'Tente novamente' in error.message


def test_diagnosis_wins_over_constraint_name(monkeypatch):
    monkeypatch.setattr(service, 'diagnose_selection', lambda *a: 'ps5_device_platform_owned')
    exc = _violation('ps5_console_selections_device_hmac_coalesce_excl')
    assert service._db_conflict(exc, None, 'c', 'a', 'd').code == 'ps5_device_platform_owned'


def test_all_codes_have_actionable_message_without_ids():
    for code, message in service._MESSAGES.items():
        assert message and 'uuid' not in message.lower()
    assert 'suporte' in service._MESSAGES['ps5_device_platform_owned']


def _diag(monkeypatch, console, account, cfg, alias=None, other=None):
    def one(conn, query, params=None):
        if 'from consoles x join platforms' in query: return console
        if 'from psn_accounts' in query: return account
        if 'console_connection_configs' in query: return cfg
        if 'from consoles al' in query: return alias
        if 'from ps5_console_selections' in query: return other
        raise AssertionError(query)
    monkeypatch.setattr(service, 'one', one)
    return service.diagnose_selection(None, 'c1', 'a1', 'ab' * 32)


BASE_C = dict(id='c1', deleted_at=None, owner_user_id='o', physical_device_id='p', owner_requested_psn_account_id='a1',
              owner_onboarding_agent_id=None, platform_code='PS5')
BASE_A = dict(owner_user_id='o', status='linked', account_id='sony', agent_action=None, agent_id='g1')
BASE_CFG = dict(psn_account_id='a1', agent_id='g1')


@pytest.mark.parametrize('c,a,cfg,alias,other,code', [
    ({}, {}, {}, None, None, None),
    ({'deleted_at': 1}, {}, {}, None, None, 'ps5_console_unavailable'),
    ({'platform_code': 'PS4'}, {}, {}, None, None, 'ps5_console_not_ps5'),
    ({}, {'status': 'pending'}, {}, None, None, 'ps5_account_unavailable'),
    ({}, {'owner_user_id': 'x'}, {}, None, None, 'ps5_account_owner_mismatch'),
    ({}, {}, {'psn_account_id': 'other'}, None, None, 'ps5_account_mismatch'),
    ({}, {'agent_id': 'g2'}, {}, None, None, 'ps5_agent_mismatch'),
    ({}, {}, {}, {'owner_user_id': 'z', 'platform_code': 'PS5'}, None, 'ps5_device_alias_conflict'),
    ({}, {}, {}, {'owner_user_id': 'o', 'platform_code': 'PS4'}, None, 'ps5_device_alias_conflict'),
    ({}, {}, {}, {'owner_user_id': None, 'platform_code': 'PS5'}, None, 'ps5_device_platform_owned'),
    ({}, {'account_id': ''}, {}, None, None, None),
    ({}, {}, {}, None, {'owner_user_id': None, 'same_hmac': True, 'same_physical': True}, 'ps5_device_platform_owned'),
    ({}, {}, {}, None, {'owner_user_id': 'z', 'same_hmac': True, 'same_physical': False}, 'ps5_device_other_owner'),
    ({}, {}, {}, None, {'owner_user_id': 'o', 'same_hmac': True, 'same_physical': False}, 'ps5_device_identity_mismatch'),
    ({}, {}, {}, None, {'owner_user_id': 'o', 'same_hmac': True, 'same_physical': True}, None),
])
def test_diagnose_selection_mapping(monkeypatch, c, a, cfg, alias, other, code):
    assert _diag(monkeypatch, {**BASE_C, **c}, {**BASE_A, **a}, {**BASE_CFG, **cfg}, alias, other) == code


def test_diagnose_missing_rows(monkeypatch):
    assert _diag(monkeypatch, None, None, None) == 'ps5_console_unavailable'
    assert _diag(monkeypatch, BASE_C, None, BASE_CFG) == 'ps5_account_unavailable'
    assert _diag(monkeypatch, BASE_C, BASE_A, None) == 'ps5_config_missing'
