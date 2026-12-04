"""Etapa 6: adapter com serviços e transporte simulados."""
from types import SimpleNamespace as NS
from contextlib import contextmanager

import httpx
import pytest

from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.gamebridge.contract import ConsoleRef, AdapterError
from app.services import operational_leases, ps5_psn


def ref():
    return ConsoleRef('synthetic', 'PS5', 'remote_play_native', 'https://agent.invalid', 'synthetic',
                     settings={'network_route': 'internet_psn', 'central_exclusion_enabled': True})


def test_enabled_adapter_sends_private_backend_association(monkeypatch):
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'}, raising=False)
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: {'generation': 1})
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: NS(status_code=200,
        json=lambda: {'capabilities': ['ps5_psn_v1', operational_leases.CAPABILITY]}))
    calls = []
    def post(*a, **kw):
        calls.append(kw['json'])
        return NS(status_code=200, json=lambda: {'ok': True})
    monkeypatch.setattr(httpx, 'post', post)
    assert NativePsnOrLanRemotePlayAdapter()._call(ref(), 'connect')['ok']
    assert calls[0]['target']['ps5_association'] == {'contract': 'ps5_psn_v1'}
    assert calls[0]['operational_lease'] == {'generation': 1}


@pytest.mark.parametrize('action', ['disconnect', 'stream/stop', 'input/revoke'])
def test_cleanup_available_after_product_disabled(monkeypatch, action):
    target = ref()
    target.settings['central_exclusion_enabled'] = False
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: pytest.fail('limpeza não depende de anúncio'))
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: NS(status_code=200, json=lambda: {'ok': True}))
    assert NativePsnOrLanRemotePlayAdapter()._call(target, action)['ok']


@pytest.mark.parametrize('capabilities,grant', [([], {'generation': 1}),
    (['ps5_psn_v1', operational_leases.CAPABILITY], None)])
def test_missing_capability_or_grant_never_dispatches(monkeypatch, capabilities, grant):
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: grant)
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: NS(status_code=200,
                        json=lambda: {'capabilities': capabilities}))
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: pytest.fail('não despachar'))
    with pytest.raises(AdapterError):
        NativePsnOrLanRemotePlayAdapter()._call(ref(), 'connect')


@pytest.fixture
def private_selection(monkeypatch):
    row = dict(id='selection', console_id='synthetic', psn_account_id='record', physical_device_id='physical',
               owner_user_id=None, agent_id='agent', version=4, method='remote_play_native',
               network_route='internet_psn', account_id='00042', device_identity_enc='synthetic', revision=2)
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
