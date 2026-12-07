"""MEL-0012/P2: snapshot F2 chega ao contrato F1 sem banco ou console."""
import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import security
from app.core.errors import AppError
from app.gamebridge.agent_client import DirectRemotePlayAdapter
from app.services import consoles, settings_store


def reference(monkeypatch, *, guard=True, route='lan', **changes):
    monkeypatch.setattr(settings_store, 'get_settings', lambda conn: {'screen_guard_enabled': guard})
    row = dict(console_pk='qa', platform_code='PS4', method='remote_play_direct',
               outbound_token_enc=None, endpoint_url='https://agent.invalid', internal_host='192.0.2.1',
               capture_ident=None, control_ident=None, physical_device_id='device', agent_id='agent', version=1)
    for key in ('resolution', 'fps', 'codec', 'bitrate_kbps', 'low_latency', 'audio_enabled',
                'network_route', 'public_host', 'public_port', 'console_identifier', 'psn_account_id',
                'psn_device_uid', 'standby_after_session', 'keep_awake_minutes'):
        row[key] = None
    row.update(network_route=route, console_identifier='QA', psn_account_id='transport-record')
    profile = dict(is_current=True, version=2, profile_version=2, state='aprovado_para_teste',
                   approved_at='2026-12-07', approved_by='staff', display_name='Perfil QA',
                   expected_account_enc=security.encrypt('42'))
    profile.update(changes)
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [row, profile] if guard else [row]
    return consoles.console_ref(conn, 'qa')


def test_guard_chains_approved_snapshot_to_strict_pairing(monkeypatch):
    target = DirectRemotePlayAdapter._target(reference(monkeypatch))
    assert target['protected_identity'] is True
    assert target['expected_account_id'] == '42'
    assert 'expected_account_enc' not in target


@pytest.mark.parametrize('changes', [dict(is_current=False), dict(profile_version=3),
                                   dict(state='suspenso'), dict(approved_by=None)])
def test_unapproved_identity_never_falls_back_to_legacy(monkeypatch, changes):
    target = DirectRemotePlayAdapter._target(reference(monkeypatch, **changes))
    assert target['protected_identity'] is True
    assert target['expected_account_id'] == ''


@pytest.mark.parametrize('snapshot', ['invalid-ciphertext', '', None])
def test_invalid_snapshot_fails_without_disclosing_it(monkeypatch, snapshot):
    with pytest.raises(AppError) as exc:
        reference(monkeypatch, expected_account_enc=snapshot)
    assert exc.value.code == 'profile_identity_invalid'
    assert 'invalid-ciphertext' not in str(exc.value)


def test_default_does_not_activate_strict_pairing(monkeypatch):
    target = DirectRemotePlayAdapter._target(reference(monkeypatch, guard=False))
    assert 'protected_identity' not in target
    assert 'expected_account_id' not in target


@pytest.mark.parametrize('route', ['lan', 'internet_psn'])
def test_console_ref_reaches_real_target_and_selects_only_snapshot_account(monkeypatch, route):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'agent'))
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import target_from
    from consoleagent.links import DirectLink
    from pyremoteplay.profile import Profiles

    mac, duid = '001122334455', 'ab' * 32
    cfg = AgentConfig('offline', 'synthetic', 'synthetic', screen_guard_enabled=True,
                      consoles={'QA': {'protected_identity': True, 'qa_console_id': 'qa', 'mac': mac,
                                       'approved_duid': duid, 'psn_user': 'Other', 'regist_key': 'wrong'}})
    ref = reference(monkeypatch, route=route)
    t = target_from(cfg, 'qa', {'target': DirectRemotePlayAdapter._target(ref)})
    assert t.protected_identity and t.expected_account_id == '42'
    assert t.approved_mac == mac
    if route == 'internet_psn':
        assert t.approved_duid == duid
        from remoteplay.psn.connection import check_identity
        check_identity(t, account='42', duid=duid, mac=mac)
        with pytest.raises(ValueError, match='identidade'):
            check_identity(t, account='43', duid=duid, mac=mac)
        with pytest.raises(ValueError, match='identidade'):
            check_identity(t, account='42', duid='cd' * 32, mac=mac)
    profiles = Profiles({name: {'id': base64.b64encode(number.to_bytes(8, 'little')).decode(),
                               'hosts': {mac: {'type': 'PS4', 'data': {'RegistKey': '31323300', 'RP-Key': 'ab' * 16}}}}
                         for name, number in [('Other', 43), ('Expected', 42)]})
    link = DirectLink()
    assert link._user_for(SimpleNamespace(mac_address=mac), t, profiles) == 'Expected'
    monkeypatch.setattr('consoleagent.links.load_profiles', lambda: profiles)
    assert link.regist_key(t) == '123'
    with pytest.raises(ValueError, match='identidade'):
        target_from(cfg, 'unapproved-console', {'target': DirectRemotePlayAdapter._target(ref)})
