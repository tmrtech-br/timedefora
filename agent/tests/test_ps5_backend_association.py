"""Etapa 6: associação sintética, sem cofre, rede ou console reais."""
import base64
import asyncio
import time
from copy import deepcopy

import pytest

from consoleagent.config import AgentConfig
from consoleagent.runtime import target_from, ConsoleRuntime
from remoteplay.psn.native import open_authorized_connection
from test_ps5_native_pipeline import pipeline


CID = '00000000-0000-0000-0000-000000000001'
PID = '00000000-0000-0000-0000-000000000002'


def body():
    return {'target': {'route': 'internet_psn', 'platform_code': 'PS5',
            'physical_device_id': PID, 'psn_account_id': 'record', 'psn_device_uid': None,
            'host': '192.0.2.1', 'local_host': '192.0.2.1',
            'ps5_association': {'contract': 'ps5_psn_v1', 'console_id': CID,
                'physical_device_id': PID, 'psn_account_id': 'record', 'account_id': '42',
                'device_uid': 'ab'*32, 'selection_id': CID, 'revision': 1}},
            'operational_lease': {'console_id': CID, 'resources': ['physical:'+PID]}}


def cfg():
    return AgentConfig('unused', 'synthetic', 'synthetic', ps5_psn_native_enabled=True,
                       consoles={CID: {'host': '192.0.2.99'}})


def test_backend_association_needs_no_local_console_binding_or_lan_fallback():
    target = target_from(cfg(), CID, body())
    assert target.ps5_psn_authorized and target.psn_device_uid == 'ab'*32
    assert target.psn_account_id == 'record'
    assert target.psn_expected_account == '42'
    assert target.host is None and target.local_host == ''
    assert 'abab' not in repr(target)


@pytest.mark.parametrize('field,value', [('console_id', PID), ('physical_device_id', CID),
    ('psn_account_id', 'other'), ('device_uid', 'bad'), ('contract', 'ps5_psn_v2'),
    ('revision', True), ('account_id', ''), ('selection_id', 'bad')])
def test_invalid_association_is_rejected(field, value):
    payload = body()
    payload['target']['ps5_association'][field] = value
    with pytest.raises(ValueError):
        target_from(cfg(), CID, payload)


def test_association_requires_central_grant():
    payload = body()
    payload.pop('operational_lease')
    with pytest.raises(ValueError):
        target_from(cfg(), CID, payload)


def test_changed_association_invalidates_reuse():
    payload = body()
    other = deepcopy(payload)
    other['target']['ps5_association']['revision'] = 2
    assert ConsoleRuntime._connection_identity(target_from(cfg(), CID, payload)) != (
        ConsoleRuntime._connection_identity(target_from(cfg(), CID, other)))


@pytest.mark.asyncio
async def test_vault_canonical_account_must_match_backend_before_token(monkeypatch):
    target = target_from(cfg(), CID, body())
    class Store:
        def get(self, key):
            return {'status': 'linked', 'account_id': base64.b64encode((43).to_bytes(8, 'little')).decode()}
        async def access_token(self, *args):
            pytest.fail('não renovar conta divergente')
    with pytest.raises(ValueError):
        async with open_authorized_connection(None, Store(), target, None, None, enabled=True):
            pytest.fail('não abrir sessão divergente')


@pytest.fixture
def http_agent(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from consoleagent import server
    from consoleagent.operational_lease import LeaseGuard
    from consoleagent.runtime import Deps
    from test_psn_revisao import FlakyPsnLink
    guard = LeaseGuard(tmp_path / 'leases')
    monkeypatch.setattr(server, 'LeaseGuard', lambda: guard)
    link = FlakyPsnLink(0)
    config = cfg()
    app = server.create_app(config, deps=Deps(link=link))
    payload = body()
    payload['method'] = 'remote_play_native'
    payload['operational_lease'].update(generation=1, agent_id='synthetic', binding='b'*64,
                                        expires_at=time.time()+60)
    with TestClient(app) as client:
        yield client, app, guard, payload, config, link
    for slot in list(guard.slots.values()):
        link.stop()
        guard.finish(slot['grant'], confirmed=True)


def test_http_accepts_backend_binding_and_cleans_with_local_flag_off(http_agent):
    client, app, guard, payload, config, link = http_agent
    headers = {'Authorization': 'Bearer synthetic'}
    response = client.post(f'/v1/consoles/{CID}/stream/status', json=payload, headers=headers)
    assert response.status_code == 200
    assert CID in app.state.runtimes and guard.live(CID)
    config.ps5_psn_native_enabled = False
    response = client.post(f'/v1/consoles/{CID}/disconnect', json=payload, headers=headers)
    assert response.json()['ok']
    assert response.json()['data']['operational_cleanup']['generation'] == 1
    assert not guard.live(CID) and not link.running


def test_http_never_accepts_unauthenticated_association(http_agent):
    client, app, guard, payload, config, link = http_agent
    response = client.post(f'/v1/consoles/{CID}/connect', json=payload)
    assert response.status_code == 401
    assert not guard.slots and not app.state.runtimes and not link.starts


def test_http_local_bench_binding_cannot_replace_backend_association(http_agent):
    client, app, guard, payload, config, link = http_agent
    config.consoles[CID].update(platform='PS5', psn_account_id='record', psn_device_uid='ab'*32)
    payload['target'].pop('ps5_association')
    response = client.post(f'/v1/consoles/{CID}/connect', json=payload,
                           headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 422 and not link.starts and not app.state.runtimes


def test_http_legacy_settings_cannot_bypass_backend_binding(http_agent):
    client, app, guard, payload, config, link = http_agent
    config.consoles[CID].update(platform='PS5', psn_account_id='record', psn_device_uid='ab'*32)
    payload['target'].pop('ps5_association')
    payload['target'].pop('platform_code')
    payload['target'].pop('route')
    payload['settings'] = {'network_route': 'internet_psn'}
    response = client.post(f'/v1/consoles/{CID}/stream/status', json=payload,
                           headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 422 and not app.state.runtimes


def test_http_failed_cleanup_keeps_lease_until_retry(http_agent, monkeypatch):
    client, app, guard, payload, config, link = http_agent
    headers = {'Authorization': 'Bearer synthetic'}
    assert client.post(f'/v1/consoles/{CID}/stream/status', json=payload, headers=headers).status_code == 200
    link._on = True
    stop = link.stop
    def failed_stop():
        raise OSError('synthetic')
    monkeypatch.setattr(link, 'stop', failed_stop)
    failed = client.post(f'/v1/consoles/{CID}/disconnect', json=payload, headers=headers)
    assert not failed.json()['ok'] and guard.live(CID)
    assert 'operational_cleanup' not in failed.json()['data']
    monkeypatch.setattr(link, 'stop', stop)
    assert client.post(f'/v1/consoles/{CID}/disconnect', json=payload, headers=headers).json()['ok']
    assert not guard.live(CID)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['removed', 'identity', 'transport', 'cancel'])
async def test_backend_association_pipeline_releases_resources(monkeypatch, pipeline, tmp_path, failure):
    from types import SimpleNamespace as NS
    from remoteplay.psn import connection
    from remoteplay.psn import lease
    monkeypatch.setattr(lease, 'LOCK_ROOT', tmp_path / 'process-locks')
    calls, peer = pipeline
    if failure == 'removed':
        async def devices(*a):
            return []
        monkeypatch.setattr('remoteplay.psn.devices.list_psn_devices', devices)
    elif failure == 'identity':
        peer.session.account_id = '43'
    class Store:
        def get(self, key):
            return {'status': 'linked', 'account_id': base64.b64encode((42).to_bytes(8, 'little')).decode()}
        async def access_token(self, *args):
            return 'synthetic'
    ready = asyncio.Event()
    async def run():
        receiver = NS(latest_video=NS(width=1280, height=720))
        async with open_authorized_connection(None, Store(), target_from(cfg(), CID, body()),
                                               receiver, lambda *a: None, enabled=True):
            ready.set()
            if failure == 'transport':
                raise ConnectionError('synthetic transport loss')
            await asyncio.Future()
    if failure == 'cancel':
        task = asyncio.create_task(run())
        await asyncio.wait_for(ready.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(ConnectionError if failure == 'transport' else ValueError):
            await run()
    if failure == 'removed':
        assert calls == []
    else:
        assert calls[-1] == 'close_peer'
    if failure in ('transport', 'cancel'):
        assert calls[-6:] == ['close_media', 'close_udp', 'close_control', 'close_rudp', 'close_udp', 'close_peer']
    assert not connection._reserved_accounts and not connection._reserved_devices
    with connection.reserve_psn_identity('42', 'ab'*32, record_id='record'):
        pass  # limpeza também liberou o lock entre processos
