"""Seleção LAN isolada: nenhum acesso a console ou cofre real."""
import base64
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent import links
from consoleagent.runtime import Target
from pyremoteplay.profile import Profiles
from remoteplay.psn import accounts


@pytest.fixture
def lan(monkeypatch):
    encode = lambda n: base64.b64encode(n.to_bytes(8, 'little')).decode()
    profiles = Profiles({'Primeira': {'id': encode(1), 'hosts': {}},
                         'Escolhida': {'id': encode(2), 'hosts': {}}})
    profiles.get_users = lambda mac: ['Primeira', 'Escolhida']
    record = {'online_id': 'Escolhida', 'account_id': encode(2), 'status': 'linked'}
    store = SimpleNamespace(get=Mock(return_value=record))
    monkeypatch.setattr(accounts, 'shared_store', lambda _: store)
    monkeypatch.setattr(links, 'load_profiles', lambda: profiles)
    dev = SimpleNamespace(host_name='ConsoleTeste', mac_address='aabbccddeeff', is_on=True,
                          register=Mock(return_value=True))
    link = links.DirectLink()
    monkeypatch.setattr(link, '_device', lambda _: dev)
    target = Target('c', 'lan', '192.0.2.1', 'PS5', 'console', 'console', psn_account_id='registro')
    return link, target, profiles, dev, store


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
def test_pair_uses_exact_selected_account(lan, platform):
    link, target, profiles, dev, store = lan
    target.platform = platform
    target.psn_user = 'Primeira'
    ok, message = link.pair(target, '12345678')
    assert ok
    assert dev.register.call_args.args[0] == 'Escolhida'
    assert 'Escolhida' in message and 'logada' in message
    store.get.assert_called_with('registro')


@pytest.mark.parametrize('pin', ['', '12345678'])
def test_missing_selected_account_never_falls_back(lan, pin):
    link, target, _, dev, store = lan
    store.get.return_value = None
    ok, message = link.pair(target, pin)
    assert not ok and 'não encontrada' in message
    dev.register.assert_not_called()
    with pytest.raises(links.LinkError, match='não encontrada'):
        link._user_for(dev, target, links.load_profiles())


def test_no_selection_keeps_legacy_behaviour(lan):
    link, target, profiles, dev, store = lan
    target.psn_account_id = ''
    assert link.pair(target, '12345678')[0]
    assert dev.register.call_args.args[0] == 'Primeira'
    target.psn_user = 'Escolhida'
    assert link._user_for(dev, target, profiles) == 'Escolhida'
    store.get.assert_not_called()


def test_selected_account_shared_by_connection_and_checks(lan):
    link, target, profiles, dev, _ = lan
    assert link._user_for(dev, target, profiles) == 'Escolhida'
    profiles.get_users = lambda _: ['Primeira']
    with pytest.raises(links.LinkError, match='Escolhida'):
        link._user_for(dev, target, profiles)


def test_pair_refusal_names_online_id_without_secrets(lan):
    link, target, _, dev, store = lan
    store.get.return_value['access_token'] = 'SEGREDO-SINTETICO'
    dev.register.return_value = False
    ok, message = link.pair(target, '12345678')
    assert not ok and 'Escolhida' in message and 'logada' in message
    assert 'SEGREDO-SINTETICO' not in message
    assert store.get.return_value['account_id'] not in message


def test_pair_can_register_linked_vault_account_without_old_local_login(lan):
    link, target, profiles, dev, _ = lan
    profiles.remove_user('Escolhida')
    ok, message = link.pair(target, '12345678')
    assert ok and 'Escolhida' in message
    assert dev.register.call_args.args[0] == 'Escolhida'
    assert profiles.get_user_profile('Escolhida').id == base64.b64encode((2).to_bytes(8, 'little')).decode()


@pytest.mark.parametrize('status', ['pending', 'expired', 'disabled'])
def test_unlinked_vault_account_never_registers(lan, status):
    link, target, _, dev, store = lan
    store.get.return_value['status'] = status
    assert not link.pair(target, '12345678')[0]
    dev.register.assert_not_called()


def test_wake_uses_selected_registration_key(lan):
    link, target, profiles, _, store = lan
    profiles['Primeira']['hosts'] = {'aabbccddeeff': {'type': 'PS5', 'data': {'RegistKey': b'1111'.hex(), 'RP-Key': 'aa'}}}
    profiles['Escolhida']['hosts'] = {'aabbccddeeff': {'type': 'PS5', 'data': {'RegistKey': b'2222'.hex(), 'RP-Key': 'bb'}}}
    target.mac = 'aabbccddeeff'
    assert link.regist_key(target) == '2222'
    store.get.return_value = None
    with pytest.raises(links.LinkError, match='não encontrada'):
        link.regist_key(target)


def test_connect_uses_selected_account(lan, monkeypatch):
    import asyncio
    link, target, _, dev, _ = lan
    async def yes(*args): return True
    dev.host_type = 'PS5'
    dev.create_session = Mock(return_value=SimpleNamespace(error=''))
    dev.connect = yes
    dev.async_wait_for_session = yes
    dev.controller = Mock()
    monkeypatch.setattr(links, '_rp', lambda: (None, None, None))
    monkeypatch.setattr(links, '_make_receiver', lambda *a, **k: object())
    monkeypatch.setattr(link, '_ensure_loop', lambda: None)
    monkeypatch.setattr(link, '_run', lambda coro, _: asyncio.run(coro))
    link.start(target)
    assert dev.create_session.call_args.args == ('Escolhida',)


def test_no_selection_does_not_open_vault_for_wake(lan):
    link, target, profiles, _, store = lan
    target.psn_account_id = ''
    profiles['Primeira']['hosts'] = {'aabbccddeeff': {'type': 'PS5', 'data': {'RegistKey': b'1111'.hex(), 'RP-Key': 'aa'}}}
    assert link.regist_key(target) == '1111'
    store.get.assert_not_called()


@pytest.fixture
def two_console_keys(lan):
    link, target, profiles, _, _ = lan
    for name in ['Primeira', 'Escolhida']:
        profiles[name]['hosts'] = {
            '001122334455': {'type': 'PS5', 'data': {'RegistKey': b'1111'.hex(), 'RP-Key': 'aa'}},
            'aabbccddeeff': {'type': 'PS5', 'data': {'RegistKey': b'2222'.hex(), 'RP-Key': 'bb'}},
        }
    return link, target, profiles


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
@pytest.mark.parametrize('selected', [False, True])
def test_wake_selects_second_host_by_discovered_mac(two_console_keys, platform, selected):
    from consoleagent.config import AgentConfig
    from consoleagent.discovery import ConsoleInfo
    from consoleagent.runtime import ConsoleRuntime, Deps, Job

    link, target, _ = two_console_keys
    target.platform = platform
    if not selected:
        target.psn_account_id = ''
    discover = Mock(side_effect=[
        [ConsoleInfo(target.host, 'em repouso', '620', host_id='AABBCCDDEEFF')],
        [ConsoleInfo(target.host, 'ligado', '200', host_id='AABBCCDDEEFF')],
    ])
    wake = Mock()
    runtime = ConsoleRuntime(AgentConfig('x', 'a', 'b'), Deps(
        link=link, discover=discover, wake=wake, sleep=lambda _: None))
    assert runtime._wake(target, Job('connect', None)) == 'Console acordado.'
    wake.assert_called_once_with(target.host, '2222', platform)
    assert target.mac == ''


@pytest.mark.parametrize('selected', [False, True])
def test_wake_key_without_mac_rejects_multiple_hosts(two_console_keys, selected):
    link, target, _ = two_console_keys
    if not selected:
        target.psn_account_id = ''
    target.regist_key = 'unsafe-fallback'
    with pytest.raises(links.LinkError, match='MAC.*mais de um'):
        link.regist_key(target)


@pytest.mark.parametrize('selected', [False, True])
def test_wake_key_never_uses_another_console(two_console_keys, selected):
    link, target, _ = two_console_keys
    if not selected:
        target.psn_account_id = ''
    target.mac = 'ffeeddccbbaa'
    target.regist_key = 'unsafe-fallback'
    with pytest.raises(links.LinkError, match='registro'):
        link.regist_key(target)


@pytest.mark.parametrize('selected', [False, True])
@pytest.mark.parametrize('mac', ['', 'AA:BB:CC:DD:EE:FF'])
def test_single_console_key_keeps_legacy_selection(two_console_keys, selected, mac):
    link, target, profiles = two_console_keys
    if not selected:
        target.psn_account_id = ''
    for name in ['Primeira', 'Escolhida']:
        del profiles[name]['hosts']['001122334455']
    target.mac = mac
    assert link.regist_key(target) == '2222'


def test_selected_account_never_uses_other_accounts_target_key(two_console_keys):
    link, target, profiles = two_console_keys
    del profiles['Escolhida']['hosts']['aabbccddeeff']
    target.mac = 'aabbccddeeff'
    target.regist_key = 'unsafe-fallback'
    with pytest.raises(links.LinkError, match='registro'):
        link.regist_key(target)


@pytest.mark.parametrize('host_id', ['', None])
def test_wake_without_discovered_mac_never_sends_ambiguous_key(two_console_keys, host_id):
    from consoleagent.config import AgentConfig
    from consoleagent.discovery import ConsoleInfo
    from consoleagent.runtime import ConsoleRuntime, Deps, Job

    link, target, _ = two_console_keys
    wake = Mock()
    runtime = ConsoleRuntime(AgentConfig('x', 'a', 'b'), Deps(
        link=link, wake=wake, sleep=lambda _: None,
        discover=lambda *args: [ConsoleInfo(target.host, 'em repouso', '620', host_id=host_id)]))
    with pytest.raises(links.LinkError, match='MAC.*mais de um'):
        runtime._wake(target, Job('connect', None))
    wake.assert_not_called()
