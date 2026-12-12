"""Etapa 6: adapter com serviços e transporte simulados."""
from types import SimpleNamespace as NS
from contextlib import contextmanager
from pathlib import Path
import json

import httpx
from app.core import endpoint_http
import pytest

from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.gamebridge.contract import ConsoleRef, AdapterError
from app.services import operational_leases, ps5_psn, psn_oauth


def oauth_account(number):
    """Formato realmente produzido pelo OAuth, somente Sony simulada."""
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            200, json={'user_id': str(number), 'online_id': 'synthetic'}))) as client:
        return psn_oauth.account_info(client, 'synthetic')['account_id']


def ref():
    return ConsoleRef('synthetic', 'PS5', 'remote_play_native', 'https://agent.invalid', 'synthetic',
                     settings={'network_route': 'internet_psn', 'central_exclusion_enabled': True})


def test_enabled_adapter_sends_private_backend_association(monkeypatch):
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'}, raising=False)
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: {'generation': 1})
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: NS(status_code=200,
        json=lambda: {'capabilities': ['ps5_psn_v1', operational_leases.CAPABILITY]}))
    calls = []
    def post(*a, **kw):
        calls.append(kw['json'])
        return NS(status_code=200, json=lambda: {'ok': True})
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert NativePsnOrLanRemotePlayAdapter()._call(ref(), 'connect')['ok']
    assert calls[0]['target']['ps5_association'] == {'contract': 'ps5_psn_v1'}
    assert calls[0]['operational_lease'] == {'generation': 1}


@pytest.mark.parametrize('action', ['disconnect', 'stream/stop', 'input/revoke'])
def test_cleanup_available_after_product_disabled(monkeypatch, action):
    target = ref()
    target.settings['central_exclusion_enabled'] = False
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: pytest.fail('limpeza não depende de anúncio'))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: NS(status_code=200, json=lambda: {'ok': True}))
    assert NativePsnOrLanRemotePlayAdapter()._call(target, action)['ok']


@pytest.mark.parametrize('capabilities,grant', [([], {'generation': 1}),
    (['ps5_psn_v1', operational_leases.CAPABILITY], None)])
def test_missing_capability_or_grant_never_dispatches(monkeypatch, capabilities, grant):
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: grant)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: NS(status_code=200,
                        json=lambda: {'capabilities': capabilities}))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('não despachar'))
    with pytest.raises(AdapterError):
        NativePsnOrLanRemotePlayAdapter()._call(ref(), 'connect')


@pytest.fixture
def private_selection(monkeypatch):
    row = dict(id='selection', console_id='synthetic', psn_account_id='record', physical_device_id='physical',
               owner_user_id=None, agent_id='agent', version=4, method='remote_play_native',
               network_route='internet_psn', account_id=oauth_account(42), device_identity_enc='synthetic', revision=2)
    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(ps5_psn, 'tx', tx)
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda *a: {'ps5_psn_enabled': True})
    monkeypatch.setattr(ps5_psn, 'one', lambda *a: row)
    monkeypatch.setattr(ps5_psn.security, 'decrypt', lambda *a: 'ab'*32)
    target = ref()
    target.settings['central_exclusion_context'] = ['physical', 'agent', '4',
                                                  'remote_play_native', 'internet_psn', 'record']
    return target, row


def test_dispatch_resolves_private_applied_selection(private_selection):
    target, row = private_selection
    association = ps5_psn.association_for_dispatch(target, {'capabilities': ['ps5_psn_v1']})
    assert association['device_uid'] == 'ab'*32 and association['account_id'] == '42'
    assert association['revision'] == 2 and association['selection_id'] == 'selection'


@pytest.mark.parametrize('number', [1, 42, 0x0102030405060708, 2**64 - 1])
def test_oauth_storage_dispatch_and_agent_contract(monkeypatch, private_selection, caplog, number):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'agent'))
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import target_from
    from consoleagent.identity import account_id
    target, row = private_selection
    cid = '00000000-0000-0000-0000-000000000001'
    pid = '00000000-0000-0000-0000-000000000002'
    row.update(id=cid, physical_device_id=pid, account_id=oauth_account(number))
    target.console_id = cid
    target.settings.update(physical_device_id=pid, psn_account_id='record')
    target.settings['central_exclusion_context'][0] = pid
    assert len(row['account_id']) == 12
    config = AgentConfig('unused', 'synthetic', 'synthetic', ps5_psn_native_enabled=True)
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: {
        'console_id': cid, 'resources': ['physical:'+pid]})
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: NS(status_code=200,
        json=lambda: {'capabilities': ['ps5_psn_v1', operational_leases.CAPABILITY]}))
    accepted = []
    def post(*args, **kwargs):
        payload = kwargs['json']
        parsed = target_from(config, cid, payload)
        assert parsed.psn_expected_account == str(number)
        assert parsed.psn_expected_account == account_id(row['account_id'], encoded=True)
        assert parsed.ps5_psn_authorized
        accepted.append(parsed)
        return NS(status_code=200, json=lambda: {'ok': True})
    monkeypatch.setattr(endpoint_http, 'post', post)
    result = NativePsnOrLanRemotePlayAdapter()._call(target, 'connect')
    assert len(accepted) == 1 and result == {'ok': True}
    assert row['account_id'] not in caplog.text + json.dumps(result)
    assert str(number) not in caplog.text + json.dumps(result)


@pytest.mark.parametrize('account', [None, 42, b'KgAAAAAAAAA=', '', '42', '00042',
    'not-base64!!', 'KgAAAAAAAAA', 'KgAAAAAAAAA==', 'KgAAAAAAAAA=\n',
    'K gAAAAAAAAA=', 'KgAAAAAAAAA-', 'AAAAAAAAAAA=', 'AQ==', 'AQAAAAAAAAAA',
    'KgAAAAAAAAB=', '\uff2bgAAAAAAAAA='])
def test_malformed_stored_account_rejected(monkeypatch, private_selection, caplog, account):
    from app.core.errors import AppError
    target, row = private_selection
    row['account_id'] = account
    with pytest.raises(AppError) as error:
        ps5_psn.association_for_dispatch(target, {'capabilities': ['ps5_psn_v1']})
    assert error.value.code == 'ps5_selection_invalid'
    assert error.value.message == 'Associação PS5 indisponível. Consulte novamente.'
    assert not caplog.text


@pytest.mark.parametrize('flag', [False, None, 1, 'true'])
def test_real_product_flag_blocks_before_private_storage(monkeypatch, private_selection, flag):
    from app.core.errors import AppError
    target, row = private_selection
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda *a: {'ps5_psn_enabled': flag})
    monkeypatch.setattr(ps5_psn, 'one', lambda *a: pytest.fail('não ler seleção com chave desligada'))
    with pytest.raises(AppError) as error:
        ps5_psn.association_for_dispatch(target, {'capabilities': ['ps5_psn_v1']})
    assert error.value.code == 'ps5_psn_disabled'


@pytest.mark.parametrize('failure', ['removed', 'changed_context', 'cipher', 'invalid_duid', 'account'])
def test_invalid_private_selection_never_authorizes(monkeypatch, private_selection, failure):
    from app.core.errors import AppError
    target, row = private_selection
    if failure == 'removed':
        monkeypatch.setattr(ps5_psn, 'one', lambda *a: None)
    elif failure == 'changed_context':
        row['version'] = 5
    elif failure == 'cipher':
        def fail(*a):
            raise ValueError('synthetic private value')
        monkeypatch.setattr(ps5_psn.security, 'decrypt', fail)
    elif failure == 'invalid_duid':
        monkeypatch.setattr(ps5_psn.security, 'decrypt', lambda *a: 'bad')
    else:
        row['account_id'] = 'invalid'
    with pytest.raises(AppError) as error:
        ps5_psn.association_for_dispatch(target, {'capabilities': ['ps5_psn_v1']})
    assert error.value.code == 'ps5_selection_invalid'
    assert 'synthetic private value' not in error.value.message
