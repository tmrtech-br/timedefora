"""Fechamento confirmado da sala, sem console nem rede."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from consoleagent.webrtc import WebRtcHub
from consoleagent.links import DirectLink
from test_ps5_backend_association import http_agent, CID


@pytest.mark.parametrize('route', ['lan', 'internet_psn'])
def test_ps5_offer_takeover_expiry_and_cleanup(http_agent, monkeypatch, route):
    client, app, guard, payload, config, link = http_agent
    payload['target']['route'] = route
    headers = {'Authorization': 'Bearer synthetic'}
    def call(action, **extra):
        return client.post(f'/v1/consoles/{CID}/{action}', json=payload | extra, headers=headers)
    assert call('stream/status').status_code == 200
    rt = app.state.runtimes[CID]
    resets, writes, channels = [], [], []
    pad = NS(reset=lambda: resets.append(True), close=lambda: None, apply=lambda command: writes.append(command))
    monkeypatch.setattr(link, 'new_pad', lambda: pad)
    link._on = True
    assert call('stream/start', session_id='s').json()['ok']
    async def answer(console_id, session_id, offer, link, on_input=None, **options):
        channels.append((on_input, options['media_allowed']))
        return {'type': 'answer', 'sdp': 'simulated'}, 'ok'
    monkeypatch.setattr(app.state.webrtc, 'answer', answer)
    offer = {'type': 'offer', 'sdp': 'simulated'}
    assert call('stream/webrtc', session_id='other', offer=offer).status_code == 403
    assert call('stream/webrtc', session_id='s', offer=offer).json()['ok']
    command = {'type': 'button', 'name': 'cross', 'pressed': True}
    channels[0][0](command)
    assert writes
    assert call('stream/webrtc', session_id='s', offer=offer).json()['ok']
    assert resets
    writes.clear()
    channels[0][0](command)
    assert not writes
    channels[1][0](command)
    assert writes
    guard.slots[CID]['deadline'] = 0
    assert channels[1][1]() is False
    with pytest.raises(PermissionError):
        channels[1][0](command)
    assert call('stream/stop', session_id='s').json()['data']['operational_cleanup']
    assert not link.running and not guard.live(CID)


def test_peer_close_failure_keeps_operational_lease_until_retry(http_agent):
    client, app, guard, payload, config, link = http_agent
    headers = {'Authorization': 'Bearer synthetic'}
    assert client.post(f'/v1/consoles/{CID}/stream/status', json=payload, headers=headers).status_code == 200
    attempts = []
    async def close():
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError('falha simulada')
    app.state.webrtc.peers[CID] = {'session_id': 'old', 'pc': NS(close=close), 'video': None, 'audio': None}
    failed = client.post(f'/v1/consoles/{CID}/disconnect', json=payload, headers=headers).json()
    assert failed['ok'] is False and guard.live(CID)
    assert 'operational_cleanup' not in failed.get('data', {})
    success = client.post(f'/v1/consoles/{CID}/disconnect', json=payload, headers=headers).json()
    assert success['ok'] and success['data']['operational_cleanup']
    assert not guard.live(CID) and len(attempts) == 2


@pytest.mark.parametrize('status,confirmed', [
    ({'status-code': 620, 'host-id': 'AA'}, True),
    ({'status-code': 200, 'host-id': 'AA'}, False),
    ({'status-code': 620, 'host-id': 'BB'}, False), ({}, False),
])
def test_ps5_lan_standby_needs_same_device_observation(monkeypatch, status, confirmed):
    link = DirectLink()
    link.ps5_lifecycle_enabled = True
    requested = []
    async def standby():
        requested.append(True)
        return False  # desconexão/retorno da biblioteca não prova repouso
    async def observe():
        return status
    link.device = NS(host_type='PS5', mac_address='AA', session=NS(async_standby=standby),
                     async_get_status=observe)
    monkeypatch.setattr(link, '_run', lambda coro, timeout: asyncio.run(coro))
    assert link.standby() is confirmed
    assert requested


def test_disabled_lan_standby_keeps_legacy_behavior():
    link = DirectLink()
    link.device = NS(host_type='PS5', session=object())
    assert link.standby() is False


@pytest.mark.asyncio
async def test_cleanup_waits_for_peer_and_retries_failed_close():
    hub = WebRtcHub()
    attempts = []
    async def close():
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError('falha simulada')
    hub.peers['c'] = {'session_id': 's', 'pc': NS(close=close), 'video': None, 'audio': None}
    await hub.close('c', 's')
    with pytest.raises(OSError):
        await hub.confirm_closed('c', 's')
    await hub.confirm_closed('c', 's')
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_cleanup_confirmation_does_not_close_successor():
    hub = WebRtcHub()
    released = asyncio.Event()
    async def close():
        await released.wait()
    old = {'session_id': 'old', 'pc': NS(close=close), 'video': None, 'audio': None}
    hub.peers['c'] = old
    await hub.close('c', 'old')
    successor = {'session_id': 'new'}
    hub.peers['c'] = successor
    confirmation = asyncio.create_task(hub.confirm_closed('c', 'old'))
    await asyncio.sleep(0)
    assert not confirmation.done()
    released.set()
    await confirmation
    assert hub.peers['c'] is successor
