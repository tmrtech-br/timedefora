"""Integração do envelope no adapter; transporte inteiramente simulado."""
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
from app.core import endpoint_http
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
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': [leases.CAPABILITY]}))
    calls = []
    def post(url, **kw):
        calls.append(kw['json'])
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True})
    monkeypatch.setattr(endpoint_http, 'post', post)
    NativePsnOrLanRemotePlayAdapter()._call(ref(True), action)
    assert calls[0]['operational_lease'] == grant


def test_old_agent_rejected_before_any_lease_or_command(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': []}))
    def forbidden(*a, **kw):
        pytest.fail('Não deve reservar ou comandar agente incompatível')
    monkeypatch.setattr(leases, 'for_dispatch', forbidden)
    monkeypatch.setattr(endpoint_http, 'post', forbidden)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().connect(ref(True))
    assert error.value.code == 'not_implemented'


@pytest.mark.parametrize('before_post', [True, False])
def test_unsubmitted_marker_distinguishes_preflight_from_post_timeout(monkeypatch, before_post):
    target = ref(True)
    target.settings['_preparation_attempt'] = 1
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: None)
    def failure(*args, **kwargs):
        raise httpx.ReadTimeout('teste')
    monkeypatch.setattr(endpoint_http, 'get', failure if before_post else lambda *a, **kw:
                        SimpleNamespace(status_code=200, json=lambda: {'capabilities': [leases.CAPABILITY]}))
    monkeypatch.setattr(endpoint_http, 'post', failure)
    with pytest.raises(AdapterError):
        NativePsnOrLanRemotePlayAdapter()._call(target, 'console/prepare')
    assert target._preparation_unsubmitted is before_post


def test_old_agent_allows_unleased_prepare_but_cannot_confirm_cleanup(monkeypatch):
    target = ref(False)
    target.settings.update(_preparation_attempt=1, _preparation_reservation_id='reservation')
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {'capabilities': []}))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {'ok': True, 'simulated': False, 'data': {}}))
    adapter = NativePsnOrLanRemotePlayAdapter()
    assert adapter._call(target, 'console/prepare')['ok'] is True
    target.settings['_preparation_unleased_cleanup'] = True
    target.settings['_preparation_cleanup_snapshot'] = {'reservation_id': 'reservation', 'attempts': 1}
    with pytest.raises(AdapterError) as error:
        adapter.stop_preparation(target, 'reservation', standby=False)
    assert error.value.code == 'not_implemented'
    assert 'procure o suporte' in error.value.message.casefold()
    assert not getattr(target, '_preparation_unleased_confirmed', False)


def test_old_agent_receives_scoped_stop_but_cannot_confirm_receipt(monkeypatch):
    target = ref(False)
    target.settings.update(_preparation_unleased_cleanup=True,
                           _preparation_cleanup_snapshot={'reservation_id': 'reservation', 'attempts': 1})
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {'capabilities': ['preparation_cleanup_v1']}))
    post = Mock(return_value=SimpleNamespace(status_code=200,
        json=lambda: {'ok': True, 'simulated': False, 'data': {'standby': True}}))
    monkeypatch.setattr(endpoint_http, 'post', post)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().stop_preparation(target, 'reservation', standby=True)
    assert error.value.code == 'not_implemented'
    assert 'procure o suporte' in error.value.message.casefold()
    assert post.call_count == 1
    sent = post.call_args.kwargs['json']
    assert sent['preparation_only'] is True and sent['reservation_id'] == 'reservation'
    assert sent['standby'] is True and not getattr(target, '_preparation_unleased_confirmed', False)


def test_old_agent_with_lease_receives_stop_without_releasing_ledger(monkeypatch):
    target = ref(True)
    target.settings.update(_preparation_cleanup=True,
                           _preparation_cleanup_snapshot={'reservation_id': 'reservation', 'attempts': 2})
    grant = {'generation': 9, 'binding': 'opaque'}
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: grant)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'preparation_cleanup_v1']}))
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'simulated': False,
        'data': {'operational_cleanup': {'generation': 9, 'binding': 'opaque'}}}))
    release = Mock()
    monkeypatch.setattr(endpoint_http, 'post', post)
    monkeypatch.setattr(leases, 'release', release)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().stop_preparation(target, 'reservation', standby=True)
    assert error.value.code == 'not_implemented' and post.call_count == 1
    assert post.call_args.kwargs['json']['operational_lease'] == grant
    release.assert_not_called()


@pytest.mark.parametrize('matching', [True, False])
def test_agent_rejection_marks_only_exact_unstarted_attempt(monkeypatch, matching):
    reservation = '00000000-0000-0000-0000-000000000001'
    blocker = '00000000-0000-0000-0000-000000000002'
    target = ref(False)
    target.settings.update(_preparation_attempt=1, _preparation_reservation_id=reservation)
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {'capabilities': ['preparation_cleanup_unleased_v1']}))
    scope = {'console_id': target.console_id, 'reservation_id': reservation, 'attempt': 1 if matching else 2}
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: SimpleNamespace(status_code=409,
        json=lambda: {'code': 'preparation_cleanup_pending', 'not_started': True,
                      'attempt_scope': scope, 'blocking_reservation_id': blocker}))
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter()._call(target, 'console/prepare')
    assert error.value.code == 'preparation_cleanup_pending'
    assert target._preparation_unsubmitted is matching
    assert getattr(error.value, 'blocking_reservation_id', None) == (blocker if matching else None)


def test_manual_fence_ack_does_not_become_agent_cleanup_receipt(monkeypatch):
    target = ref(False)
    target.settings.update(_preparation_unleased_cleanup=True, _preparation_unleased_manual=True,
                           _preparation_cleanup_snapshot={'reservation_id': 'reservation', 'attempts': 1})
    scope = {'console_id': target.console_id, 'reservation_id': 'reservation', 'attempt': 1}
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {'capabilities': ['preparation_cleanup_unleased_v1']}))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'ok': True, 'simulated': False, 'data': {'preparation_manual_resolution': scope}}))
    assert NativePsnOrLanRemotePlayAdapter().stop_preparation(target, 'reservation', standby=False).ok
    assert target._preparation_unleased_manual_confirmed is True
    assert target._preparation_unleased_confirmed is False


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
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': [leases.CAPABILITY]}))
    response = {'ok': True, 'data': {'operational_cleanup': receipt}}
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: response))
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
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': [leases.CAPABILITY]}))
    def forbidden(*a, **kw):
        pytest.fail('Agente antigo pode ignorar diagnostic_only e revogar jogador')
    monkeypatch.setattr(endpoint_http, 'post', forbidden)
    monkeypatch.setattr(leases, 'for_dispatch', forbidden)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().disconnect(ref(True), diagnostic_only=True)
    assert error.value.code == 'not_implemented'


def test_idle_cleanup_refuses_old_agent_before_lease_or_command(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'diagnostic_cleanup_v1']}))
    def forbidden(*a, **kw):
        pytest.fail('Agente antigo não pode ignorar idle_only')
    monkeypatch.setattr(endpoint_http, 'post', forbidden)
    monkeypatch.setattr(leases, 'for_dispatch', forbidden)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().cleanup_idle_connection(ref(True))
    assert error.value.code == 'not_implemented'


def test_preparation_cleanup_refuses_agent_without_scoped_cleanup(monkeypatch):
    target = ref(True)
    target.settings['_preparation_cleanup'] = True
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'diagnostic_cleanup_v1']}))
    post = Mock()
    monkeypatch.setattr(endpoint_http, 'post', post)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().stop_preparation(target, 'reservation', standby=False)
    assert error.value.code == 'not_implemented'
    post.assert_not_called()


def test_preparation_cleanup_never_dispatches_without_exact_grant(monkeypatch):
    target = ref(True)
    target.settings['_preparation_cleanup'] = True
    target.settings['_preparation_cleanup_snapshot'] = {'reservation_id': 'reservation', 'attempts': 2}
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'preparation_cleanup_v1', 'preparation_cleanup_receipt_v2']}))
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: None)
    post = Mock()
    monkeypatch.setattr(endpoint_http, 'post', post)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter().stop_preparation(target, 'reservation', standby=False)
    assert error.value.code == 'operation_cleanup_pending'
    post.assert_not_called()


@pytest.mark.parametrize('scope,simulated,valid', [
    ({'reservation_id': 'reservation', 'attempt': 2}, False, True),
    ({'reservation_id': 'other', 'attempt': 2}, False, False),
    ({'reservation_id': 'reservation', 'attempt': 1}, False, False),
    ({'reservation_id': 'reservation', 'attempt': True}, False, False),
    (None, False, False),
    ({'reservation_id': 'reservation', 'attempt': 2}, True, False),
])
def test_preparation_receipt_requires_exact_authenticated_scope(monkeypatch, scope, simulated, valid):
    target = ref(True)
    target.settings['_preparation_cleanup'] = True
    target.settings['_preparation_cleanup_snapshot'] = {'reservation_id': 'reservation', 'attempts': 2}
    grant = {'generation': 9, 'binding': 'opaque'}
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: grant)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'preparation_cleanup_v1', 'preparation_cleanup_receipt_v2']}))
    response = {'ok': True, 'simulated': simulated, 'data': {'operational_cleanup': {
        'generation': 9, 'binding': 'opaque', 'preparation': scope}}}
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: response))
    monkeypatch.setattr(endpoint_http, 'post', post)
    release = Mock(return_value=True)
    monkeypatch.setattr(leases, 'release', release)
    adapter = NativePsnOrLanRemotePlayAdapter()
    if valid:
        assert adapter.stop_preparation(target, 'reservation', standby=False).ok
    else:
        with pytest.raises(AdapterError) as error:
            adapter.stop_preparation(target, 'reservation', standby=False)
        assert error.value.code == 'operation_cleanup_pending'
    assert post.call_args.kwargs['json']['preparation_attempt'] == 2
    assert release.call_args.kwargs['confirmed'] is valid


@pytest.mark.parametrize('action', ['metrics', 'stream/status', 'script/status', 'discover'])
@pytest.mark.parametrize('live', [False, True])
def test_ps5_read_without_lease_raises_and_live_read_keeps_envelope(monkeypatch, action, live):
    from app.services import ps5_psn
    target = ref(True)
    target.settings['network_route'] = 'internet_psn'
    grant = {'generation': 9, 'binding': 'opaque'} if live else None
    monkeypatch.setattr(leases, 'for_dispatch', lambda r, a: grant)
    association = Mock(return_value={'contract': 'ps5_psn_v1'})
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', association)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'ps5_psn_v1']}))
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {'ok': True}))
    monkeypatch.setattr(endpoint_http, 'post', post)
    if live:
        NativePsnOrLanRemotePlayAdapter()._call(target, action)
        assert post.call_args.kwargs['json']['operational_lease'] == grant
        assert post.call_args.kwargs['json']['target']['ps5_association']['contract'] == 'ps5_psn_v1'
    else:
        post.assert_not_called()
        association.assert_not_called()
        with pytest.raises(AdapterError) as error:
            NativePsnOrLanRemotePlayAdapter()._call(target, action)
        assert error.value.code == 'operation_lease_required'


@pytest.mark.parametrize('action', ['connect', 'console/prepare', 'screen/snapshot', 'stream/start', 'input'])
def test_ps5_operational_action_still_requires_lease(monkeypatch, action):
    from app.services import ps5_psn
    target = ref(True)
    target.settings['network_route'] = 'internet_psn'
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'ps5_psn_v1']}))
    post = Mock()
    monkeypatch.setattr(endpoint_http, 'post', post)
    with pytest.raises(AdapterError) as error:
        NativePsnOrLanRemotePlayAdapter()._call(target, action)
    assert error.value.code == 'operation_lease_required'
    post.assert_not_called()


@pytest.mark.parametrize('supported', [False, True])
def test_ps5_gate_requires_capability_and_carries_generation(monkeypatch, supported):
    from app.services import ps5_psn
    target = ref(True)
    target.settings['network_route'] = 'internet_psn'
    grant = {'generation': 9, 'binding': 'opaque', 'multiplayer_gate_generation': 4}
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: grant)
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    capabilities = [leases.CAPABILITY, 'ps5_psn_v1'] + (['mel0049_gate_v1'] if supported else [])
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': capabilities}))
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {'ok': True}))
    monkeypatch.setattr(endpoint_http, 'post', post)
    if not supported:
        with pytest.raises(AdapterError):
            NativePsnOrLanRemotePlayAdapter()._call(target, 'connect')
        post.assert_not_called()
    else:
        NativePsnOrLanRemotePlayAdapter()._call(target, 'connect')
        assert post.call_args.kwargs['json']['multiplayer_gate_generation'] == 4


@pytest.mark.parametrize('guest_capability', [False, True])
def test_guest_identity_only_in_private_authorized_target(monkeypatch, guest_capability):
    from app.services import ps5_psn
    target = ref(True)
    target.settings['network_route'] = 'internet_psn'
    grant = {'generation': 9, 'binding': 'opaque', 'multiplayer_gate_generation': 4}
    monkeypatch.setattr(leases, 'for_dispatch', lambda *a: grant)
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    caps = [leases.CAPABILITY, 'ps5_psn_v1', 'mel0049_gate_v1']
    if guest_capability:
        caps.append('mel0049_guest_v1')
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
                        json=lambda: {'capabilities': caps}))
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {'ok': True}))
    monkeypatch.setattr(endpoint_http, 'post', post)
    payload = {'game': {'reservation_id': 'synthetic'}, 'settings': target.settings,
               '_multiplayer': {'player_count': 2, 'guest_account_id': '123'}}
    if not guest_capability:
        with pytest.raises(AdapterError):
            NativePsnOrLanRemotePlayAdapter()._call(target, 'console/prepare', payload)
        post.assert_not_called()
        return
    NativePsnOrLanRemotePlayAdapter()._call(target, 'console/prepare', payload)
    body = post.call_args.kwargs['json']
    assert body['target']['multiplayer'] == payload['_multiplayer']
    assert '_multiplayer' not in body and 'guest_account_id' not in str(body['game'])
    assert 'guest_account_id' not in str(body['settings'])
