from types import SimpleNamespace

import pytest

from consoleagent.config import AgentConfig
from consoleagent.runtime import target_from
from remoteplay.psn.native import validate_target, require_device


def config():
    return AgentConfig('unused', 'synthetic', 'synthetic', ps5_psn_native_enabled=True,
                       consoles={'bench': {'platform': 'PS5', 'psn_device_uid': 'ab' * 32,
                                            'psn_account_id': 'synthetic-record'}})


def test_target_carries_explicit_local_identity():
    t = target_from(config(), 'bench', {'target': {'route': 'internet_psn'}})
    assert t.platform == 'PS5' and t.psn_device_uid == 'ab' * 32
    assert t.psn_account_id == 'synthetic-record'
    validate_target(t)
    assert 'abab' not in repr(t)


@pytest.mark.parametrize('uid', ['', 'bad', 'cd' * 32])
def test_missing_malformed_or_divergent_duid_rejected(uid):
    with pytest.raises(ValueError):
        target_from(config(), 'bench', {'target': {'route': 'internet_psn', 'psn_device_uid': uid}})


def test_remote_account_cannot_replace_local_binding():
    with pytest.raises(ValueError):
        target_from(config(), 'bench', {'target': {'route': 'internet_psn', 'psn_account_id': 'other'}})


@pytest.mark.parametrize('devices', [[], [{'duid': 'cd'*32, 'platform': 'PS5', 'remoteplay_enabled': True}],
                                     [{'duid': 'ab'*32, 'platform': 'PS5', 'remoteplay_enabled': False}]])
def test_device_must_belong_to_account_and_enable_remoteplay(devices):
    with pytest.raises(ValueError):
        require_device(devices, 'ab'*32)


def test_link_target_requires_local_authorization():
    with pytest.raises(ValueError):
        validate_target(SimpleNamespace(platform='PS5', psn_device_uid='ab'*32,
                                        psn_account_id='synthetic-record', ps5_psn_authorized=False))


def test_changed_duid_invalidates_connection_reuse():
    from dataclasses import replace
    from consoleagent.runtime import ConsoleRuntime
    t = target_from(config(), 'bench', {'target': {'route': 'internet_psn'}})
    assert ConsoleRuntime._connection_identity(t) != ConsoleRuntime._connection_identity(replace(t, psn_device_uid='cd'*32))
