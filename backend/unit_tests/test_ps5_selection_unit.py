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
