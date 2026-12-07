"""F1: dublês locais, sem rede, console ou cofre de contas."""
import base64
from types import SimpleNamespace as NS

import pytest

from consoleagent import links
from consoleagent.config import AgentConfig
from consoleagent.runtime import Target, target_from
from pyremoteplay.profile import Profiles

MAC = '001122334455'
DUID = 'ab' * 32
ACCOUNT = base64.b64encode((42).to_bytes(8, 'little')).decode()


def target(**changes):
    values = dict(host='192.0.2.1', psn_user='A', psn_account_id='42', mac=MAC,
                  regist_key='wrong-fallback', protected_identity=True, expected_account_id='42',
                  approved_mac=MAC, approved_duid=DUID, profile='QA', nickname='QA', direct=True, passcode='')
    return NS(**(values | changes))


def profiles(*names):
    return Profiles({name: {'id': ACCOUNT if name != 'B' else base64.b64encode((43).to_bytes(8, 'little')).decode(),
                           'hosts': {MAC: {'type': 'PS4', 'data': {'RegistKey': '31323300', 'RP-Key': 'ab' * 16}}}}
                     for name in names})


def test_expected_account_missing_never_uses_first():
    with pytest.raises(ValueError, match='identidade'):
        links.DirectLink()._user_for(NS(mac_address=MAC), target(expected_account_id=''), profiles('A'))


def test_two_accounts_same_mac_selects_only_expected():
    assert links.DirectLink()._user_for(NS(mac_address=MAC), target(psn_user='B'), profiles('B', 'A')) == 'A'


def test_duplicate_account_is_ambiguous():
    with pytest.raises(ValueError, match='identidade'):
        links.DirectLink()._user_for(NS(mac_address=MAC), target(), profiles('A', 'A-copy'))


def test_key_of_other_account_and_fallback_rejected(monkeypatch):
    monkeypatch.setattr(links, 'load_profiles', lambda: profiles('B'))
    with pytest.raises(ValueError, match='identidade'):
        links.DirectLink().regist_key(target())


def test_key_comes_only_from_expected_account(monkeypatch):
    monkeypatch.setattr(links, 'load_profiles', lambda: profiles('B', 'A'))
    assert links.DirectLink().regist_key(target()) == '123'


@pytest.mark.parametrize('actual', ['', '112233445566'])
def test_direct_mac_missing_or_mismatch(actual):
    with pytest.raises(ValueError, match='identidade'):
        links.DirectLink()._user_for(NS(mac_address=actual), target(), profiles('A'))


def test_off_preserves_first_account_and_key_fallback(monkeypatch):
    link = links.DirectLink()
    assert link._user_for(NS(mac_address=MAC), target(protected_identity=False, psn_user='absent'), profiles('B', 'A')) == 'B'
    monkeypatch.setattr(links, 'load_profiles', lambda: profiles())
    assert link.regist_key(target(protected_identity=False)) == 'wrong-fallback'


def test_api_identity_required_and_local_qa_allowlist():
    cfg = AgentConfig('x', 'a', 'b', consoles={'QA': {'protected_identity': True, 'qa_console_id': 'c1', 'mac': MAC, 'approved_duid': DUID}})
    with pytest.raises(ValueError, match='identidade'):
        target_from(cfg, 'c1', {'target': {'console_identifier': 'QA'}})
    t = target_from(cfg, 'c1', {'target': {'console_identifier': 'QA', 'expected_account_id': '42'}})
    assert t.protected_identity and t.expected_account_id == '42'
    with pytest.raises(ValueError, match='identidade'):
        target_from(cfg, 'other', {'target': {'console_identifier': 'QA', 'expected_account_id': '42'}})


def test_screen_guard_cannot_use_unprotected_identity():
    cfg = AgentConfig('offline', 'a', 'b', screen_guard_enabled=True)
    with pytest.raises(ValueError, match='identidade'):
        target_from(cfg, 'qa', {'target': {'protected_identity': False}})


def test_screen_guard_requires_expected_snapshot_even_with_local_authorization():
    cfg = AgentConfig('offline', 'a', 'b', screen_guard_enabled=True,
                      consoles={'qa': {'protected_identity': True, 'qa_console_id': 'qa', 'mac': MAC}})
    with pytest.raises(ValueError, match='identidade'):
        target_from(cfg, 'qa', {'target': {}})
    t = target_from(cfg, 'qa', {'target': {'protected_identity': True, 'expected_account_id': '42'}})
    assert t.protected_identity and t.expected_account_id == '42'


def test_chiaki_profile_mismatch_blocks_without_opening(monkeypatch):
    link = links.ChiakiLink('unused')
    seen = []
    monkeypatch.setattr(link.driver, 'registered', lambda nickname, profile='': seen.append(profile) or False)
    monkeypatch.setattr(link.driver, 'start_direct', lambda *a: pytest.fail('abriu Chiaki'))
    with pytest.raises(ValueError, match='identidade'):
        link.start(target())
    assert seen == ['QA']


def test_identity_diagnostics_do_not_leak(caplog):
    secret = 'do-not-print-account-or-key'
    with caplog.at_level('DEBUG'), pytest.raises(ValueError) as exc:
        links.DirectLink()._user_for(NS(mac_address=MAC), target(expected_account_id=secret), profiles('A'))
    assert secret not in str(exc.value) + caplog.text

@pytest.mark.parametrize('field,value', [('duid', ''), ('duid', 'cd' * 32), ('mac', ''), ('mac', '112233445566'), ('account', ''), ('account', '43')])
def test_psn_identity_missing_or_mismatch(field, value):
    from remoteplay.psn import connection
    observed = dict(account='42', duid=DUID, mac=MAC) | {field: value}
    with pytest.raises(ValueError, match='identidade'):
        connection.check_identity(target(), **observed)


def test_psn_identity_accepts_only_approved_association():
    from remoteplay.psn import connection
    connection.check_identity(target(), account='42', duid=DUID, mac=MAC)


@pytest.mark.asyncio
@pytest.mark.parametrize('observed_mac,observed_duid,observed_account', [('', DUID, '42'), ('112233445566', DUID, '42'), (MAC, '', '42'), (MAC, 'cd' * 32, '42'), (MAC, DUID, '43')])
async def test_psn_mismatch_stops_before_session_or_media(monkeypatch, observed_mac, observed_duid, observed_account):
    from contextlib import asynccontextmanager
    from remoteplay.psn import connection as c

    @asynccontextmanager
    async def peer(*a, **k):
        yield NS(duid=observed_duid, session=NS(account_id=observed_account)), None

    @asynccontextmanager
    async def candidates(*a, **k):
        yield None, {'connRequest': {'candidate': [{'type': 'LOCAL', 'addr': '192.0.2.1'}]}}

    @asynccontextmanager
    async def channel(*a, **k):
        yield None, 0

    async def offer(*a, **k):
        return NS(request={'connRequest': {'candidate': []}}, custom_data=b'')

    async def select(*a, **k):
        return {}

    async def accept(*a, **k):
        pass

    async def register(*a, **k):
        return NS(mac=observed_mac)

    async def forbidden(*a, **k):
        pytest.fail('abriu sessão ou mídia antes de conferir identidade')

    for name, fn in dict(open_remote_peer=peer, confirm_control_offer=offer, open_control_candidates=candidates,
                         select_control_candidate=select, accept_control_candidate=accept,
                         open_control_rudp=channel, register_ps4=register,
                         initialize_ps4_session=forbidden, open_ps4_media=forbidden).items():
        monkeypatch.setattr(c, name, fn)
    with pytest.raises(ValueError, match='identidade'):
        async with c.open_ps4_connection(None, 'synthetic', None, lambda *a: None, identity_target=target()):
            pytest.fail('liberou conexão')


def test_protected_pair_never_tries_other_account(monkeypatch):
    link = links.DirectLink()
    monkeypatch.setattr(links, 'load_profiles', lambda: profiles('B'))
    monkeypatch.setattr(link, '_device', lambda *a: pytest.fail('tentou aparelho sem conta esperada'))
    ok, message = link.pair(target(), '12345678')
    assert not ok and 'identidade' in message


def test_chiaki_query_uses_requested_profile(monkeypatch):
    from consoleagent import chiaki
    driver = chiaki.ChiakiDriver('unused')
    monkeypatch.setattr(chiaki.ChiakiDriver, 'available', property(lambda self: True))
    seen = []
    monkeypatch.setattr(chiaki.subprocess, 'run', lambda args, **kw: seen.append(args) or NS(returncode=0, stdout=''))
    assert driver.registered('QA', 'QA-PROFILE') is False
    assert seen == [['unused', '--profile', 'QA-PROFILE', 'list']]


def test_conflicting_api_identities_rejected():
    cfg = AgentConfig('x', 'a', 'b', consoles={'QA': {'protected_identity': True, 'qa_console_id': 'c1', 'mac': MAC}})
    with pytest.raises(ValueError, match='identidade'):
        target_from(cfg, 'c1', {'target': {'console_identifier': 'QA', 'expected_account_id': '42'},
                              'settings': {'expected_account_id': '43'}})


def test_library_diagnostics_redact_secrets_in_protected_context(caplog, monkeypatch):
    import logging
    link = links.DirectLink()
    secret = 'do-not-print-account-or-key'
    def device(host):
        logging.getLogger('pyremoteplay.register').debug('Register Info: %s', secret)
        raise RuntimeError(secret)
    monkeypatch.setattr(link, '_device', device)
    monkeypatch.setattr(links, 'load_profiles', lambda: profiles('A'))
    with caplog.at_level('DEBUG'):
        ok, message = link.pair(target(), '12345678')
    assert not ok
    assert secret not in message + caplog.text


def test_local_refs_are_read_only_and_never_print_raw_values(tmp_path, capsys):
    import json
    from consoleagent import identity_refs
    p = tmp_path / 'profiles.json'
    raw = json.dumps(profiles('A', 'B').data)
    p.write_text(raw, encoding='utf-8')
    evidence = tmp_path / 'evidence.json'
    evidence.write_text(json.dumps({'account_id': '42', 'mac': MAC, 'duid': DUID, 'access_token': 'do-not-print'}), encoding='utf-8')
    assert identity_refs.main(['--profiles', str(p), '--evidence', str(evidence)]) == 0
    out = capsys.readouterr().out
    for secret in [MAC, DUID, ACCOUNT, 'do-not-print', 'RegistKey', 'RP-Key', '31323300']:
        assert secret not in out
    assert 'CONTA-' in out and 'MAC-' in out and 'DUID-' in out
    assert p.read_text(encoding='utf-8') == raw
    assert sorted(x.name for x in tmp_path.iterdir()) == ['evidence.json', 'profiles.json']


def test_missing_local_refs_file_is_not_created(tmp_path, capsys):
    from consoleagent import identity_refs
    missing = tmp_path / 'missing.json'
    assert identity_refs.main(['--profiles', str(missing)]) == 1
    assert not missing.exists()
    assert str(missing) not in capsys.readouterr().err


def test_protected_start_cannot_reuse_unverified_legacy_connection(monkeypatch):
    from consoleagent.runtime import ConsoleRuntime, Deps
    cfg = AgentConfig('x', 'a', 'b')
    rt = ConsoleRuntime(cfg, Deps(link=NS()))
    monkeypatch.setattr(rt, 'start_session', lambda sid: pytest.fail('aceitou conexão sem prova F1'))
    t = Target('qa', 'lan', '192.0.2.1', 'PS4', 'QA', 'QA', protected_identity=True,
               expected_account_id='42', approved_mac=MAC)
    ok, message = rt.start_stream(t, 'synthetic-session')
    assert not ok and 'pareamento' in message


def test_wake_mismatch_never_sends_key(monkeypatch):
    from consoleagent.runtime import ConsoleRuntime, Deps, Job
    t = Target('qa', 'lan', '192.0.2.1', 'PS4', 'QA', 'QA', protected_identity=True,
               expected_account_id='42', approved_mac=MAC)
    rt = ConsoleRuntime(AgentConfig('x', 'a', 'b'), Deps(
        link=NS(regist_key=lambda t: pytest.fail('consultou chave de aparelho divergente')),
        discover=lambda *a: [NS(state='em repouso', host_id='112233445566')],
        wake=lambda *a: pytest.fail('enviou despertar a aparelho divergente')))
    with pytest.raises(ValueError, match='identidade'):
        rt._wake(t, Job('connect', None))


@pytest.mark.asyncio
async def test_psn_registration_keeps_mac_without_printing_keys(monkeypatch):
    from remoteplay.psn import registration as r
    from remoteplay.remote.rudp import SessionResponse
    raw = b'PS4-RegistKey: 31323300\r\nRP-Key: ' + b'ab' * 16 + b'\r\nPS4-Mac: 001122334455\r\n'
    class Channel:
        async def request_session(self, *a, **k):
            return SessionResponse(200, {'content-length': str(len(raw))}, raw, 7)
        async def finish_exchange(self, counter):
            assert counter == 7
    monkeypatch.setattr(r, 'build_ps4_request', lambda *a: (b'synthetic', NS(decrypt=lambda value: value)))
    peer = NS(session=NS(account_id='42'), data1=b'', data2=b'')
    result = await r.register_ps4(Channel(), 0, peer, b'', '192.0.2.1')
    assert result.mac == bytes.fromhex(MAC)
    assert MAC not in repr(result) and '313233' not in repr(result) and 'abab' not in repr(result)

@pytest.mark.parametrize('flag', ['true', 'false', 1, {}, []])
def test_malformed_protection_flag_never_silently_downgrades(flag):
    cfg = AgentConfig('x', 'a', 'b')
    with pytest.raises(ValueError, match='identidade'):
        target_from(cfg, 'qa', {'target': {'protected_identity': flag}})
