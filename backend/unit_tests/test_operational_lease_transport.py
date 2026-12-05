"""Integração do envelope no adapter; transporte inteiramente simulado."""
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.gamebridge.contract import AdapterError, ConsoleRef
from app.services import operational_leases as leases


def ref(enabled):
    return ConsoleRef('synthetic', 'PS5', 'remote_play_native', 'https://agent.invalid', 'synthetic',
                      settings={'network_route': 'lan', 'central_exclusion_enabled': enabled})


@pytest.mark.parametrize('action', ['connect', 'console/prepare', 'stream/start', 'test/controls',
                                  'test/video-audio', 'script/test', 'stream/webrtc', 'input'])
def test_every_operational_command_carries_generation(monkeypatch, action):
    grant = dict(generation=9, binding='opaque')
    monkeypatch.setattr(leases, 'for_dispatch', lambda r, a: grant)
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': [leases.CAPABILITY]}))
    calls = []
    def post(url, **kw):
        calls.append(kw['json'])
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True})
    monkeypatch.setattr(httpx, 'post', post)
    NativePsnOrLanRemotePlayAdapter()._call(ref(True), action)
    assert calls[0]['operational_lease'] == grant


def test_old_agent_rejected_before_any_lease_or_command(monkeypatch):
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': []}))
    def forbidden(*a, **kw):
        pytest.fail('Não deve reservar ou comandar agente incompatível')
    monkeypatch.setattr(leases, 'for_dispatch', forbidden)
    monkeypatch.setattr(httpx, 'post', forbidden)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().connect(ref(True))
    assert error.value.code == 'not_implemented'


@pytest.mark.parametrize('action', ['health', 'connect', 'input', 'disconnect', 'stream/status'])
def test_disabled_without_lease_never_opens_transaction(monkeypatch, action):
    def forbidden(*a, **kw):
        pytest.fail('Caminho desligado sem concessão não deve consultar/lockar o banco')
    monkeypatch.setattr(leases, 'tx', forbidden)
    assert leases.for_dispatch(ref(False), action) is None


@pytest.mark.parametrize('receipt,confirmed', [(None, False), ({'generation': 8, 'binding': 'opaque'}, False),
                                         ({'generation': 9, 'binding': 'opaque'}, True)])
def test_only_matching_cleanup_receipt_releases(monkeypatch, receipt, confirmed):
    grant = dict(generation=9, binding='opaque')
    monkeypatch.setattr(leases, 'for_dispatch', lambda r, a: grant)
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': [leases.CAPABILITY]}))
    response = {'ok': True, 'data': {'operational_cleanup': receipt}}
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: response))
    released = []
    monkeypatch.setattr(leases, 'release', lambda g, **kw: released.append((g, kw['confirmed'])))
    if confirmed:
        result = NativePsnOrLanRemotePlayAdapter()._call(ref(False), 'disconnect')
        assert 'operational_cleanup' not in result['data']
    else:
        with pytest.raises(AdapterError) as error:
            NativePsnOrLanRemotePlayAdapter()._call(ref(False), 'disconnect')
        assert error.value.code == 'operation_cleanup_pending'
    assert released == [(grant, confirmed)]


def test_diagnostic_cleanup_refuses_old_agent_before_command(monkeypatch):
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': [leases.CAPABILITY]}))
    def forbidden(*a, **kw):
        pytest.fail('Agente antigo pode ignorar diagnostic_only e revogar jogador')
    monkeypatch.setattr(httpx, 'post', forbidden)
    monkeypatch.setattr(leases, 'for_dispatch', forbidden)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().disconnect(ref(True), diagnostic_only=True)
    assert error.value.code == 'not_implemented'


def test_preparation_cleanup_refuses_agent_without_scoped_cleanup(monkeypatch):
    target = ref(True)
    target.settings['_preparation_cleanup'] = True
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'diagnostic_cleanup_v1']}))
    post = Mock()
    monkeypatch.setattr(httpx, 'post', post)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().stop_preparation(target, 'reservation', standby=False)
    assert error.value.code == 'not_implemented'
    post.assert_not_called()
