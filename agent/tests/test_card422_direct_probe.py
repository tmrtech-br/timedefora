"""Card 422: teste de conexão direta antes do pagamento. Peers reais em loopback, sem console nem rede."""
import asyncio
import re

import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from fastapi.testclient import TestClient

from consoleagent.config import AgentConfig
from consoleagent.probe import DirectProbes, strip_relay_candidates
from consoleagent.server import create_app


async def browser_offer():
    browser = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    channel = browser.createDataChannel('direct-probe')
    await browser.setLocalDescription(await browser.createOffer())
    return browser, channel


async def wait_for(check):
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(.05)
    raise AssertionError('tempo esgotado')


@pytest.mark.asyncio
async def test_direct_connection_delivers_nonce():
    probes = DirectProbes([])
    browser, channel = await browser_offer()
    try:
        channel.on('open', lambda: channel.send('codigo-sorteado'))
        answer = await probes.offer('p1', browser.localDescription.sdp)
        assert probes.status('p1') == {'connected': False, 'received': None}
        await browser.setRemoteDescription(RTCSessionDescription(answer, 'answer'))
        await wait_for(lambda: probes.status('p1')['connected'])
        assert probes.status('p1') == {'connected': True, 'received': 'codigo-sorteado'}
        assert probes.status('outro') == {'connected': False, 'received': None}
    finally:
        await browser.close()
        await probes.close_all()


@pytest.mark.asyncio
async def test_probe_never_uses_turn_and_expires():
    seen = []

    class Stop(Exception):
        pass

    def factory(configuration):
        seen.append(configuration)
        raise Stop()

    probes = DirectProbes([{'urls': ['stun:example.invalid:3478', 'turn:example.invalid:3478']},
                           {'urls': 'turns:example.invalid:443', 'username': 'u', 'credential': 'c'}], peer_factory=factory)
    with pytest.raises(Stop):
        await probes.offer('p1', 'v=0')
    assert [server.urls for server in seen[0].iceServers] == [['stun:example.invalid:3478']]

    probes = DirectProbes([], ttl=.05)
    browser, _ = await browser_offer()
    try:
        await probes.offer('p2', browser.localDescription.sdp)
        await wait_for(lambda: not probes.peers)
    finally:
        await browser.close()


@pytest.mark.asyncio
async def test_probe_capacity_is_bounded():
    probes = DirectProbes([], cap=1)
    first, _ = await browser_offer()
    second, _ = await browser_offer()
    try:
        await probes.offer('p1', first.localDescription.sdp)
        with pytest.raises(OverflowError):
            await probes.offer('p2', second.localDescription.sdp)
    finally:
        await first.close()
        await second.close()
        await probes.close_all()


def test_relay_candidates_are_removed():
    sdp = ('v=0\r\na=candidate:1 1 udp 1 10.0.0.1 5000 typ host\r\n'
           'a=candidate:2 1 udp 1 1.2.3.4 5000 typ relay raddr 0.0.0.0 rport 0\r\n')
    assert 'relay' not in strip_relay_candidates(sdp) and 'typ host' in strip_relay_candidates(sdp)


def test_routes_need_token_and_never_touch_the_player_peer():
    app = create_app(AgentConfig('http://127.0.0.1:8000', 'hb', 'cmd', consoles={}))
    sentinel = object()
    app.state.webrtc.peers['console-em-uso'] = sentinel
    with TestClient(app) as client:
        assert 'direct_probe_v1' in client.get('/').json()['capabilities']
        body = {'probe_id': '11111111-1111-1111-1111-111111111111'}
        assert client.post('/v1/direct-probe/status', json=body).status_code == 401
        headers = {'Authorization': 'Bearer cmd'}
        response = client.post('/v1/direct-probe/status', json=body, headers=headers)
        assert response.json()['data'] == {'connected': False, 'received': None}
        assert client.post('/v1/direct-probe/offer', json=body, headers=headers).status_code == 422
        assert client.post('/v1/direct-probe/nada', json=body, headers=headers).status_code == 404
    assert app.state.webrtc.peers['console-em-uso'] is sentinel
    app.state.webrtc.peers.clear()


@pytest.mark.asyncio
async def test_probe_alone_limits_dtls_before_creating_peer(monkeypatch):
    # O teste pode ser o primeiro peer do processo: sem vídeo antes, OpenSSL 4 nunca fecha o DTLS.
    from aiortc.rtcdtlstransport import RTCCertificate

    def unpatched(self, srtp_profiles):
        raise AssertionError('não usado')

    class Stop(Exception):
        pass

    installed = []

    def factory(configuration):
        installed.append(getattr(RTCCertificate._create_ssl_context, '_locaplay_dtls12', False))
        raise Stop()

    monkeypatch.setattr(RTCCertificate, '_create_ssl_context', unpatched)
    with pytest.raises(Stop):
        await DirectProbes([], peer_factory=factory).offer('p1', 'v=0')
    assert installed == [True]


@pytest.mark.asyncio
async def test_unconfirmed_probe_logs_reason_without_addresses(caplog):
    probes = DirectProbes([])
    browser, _ = await browser_offer()
    try:
        await probes.offer('p1', browser.localDescription.sdp)
        await probes.close('p1')  # a resposta nunca chega ao navegador
    finally:
        await browser.close()
    text = caplog.text
    assert 'sem confirmação' in text and 'ice=' in text and 'conexão=' in text and 'host=' in text
    assert not re.search(r'\d+\.\d+\.\d+\.\d+|\.local|a=candidate|ice-pwd', text)


@pytest.mark.asyncio
async def test_confirmed_probe_logs_nothing(caplog):
    probes = DirectProbes([])
    browser, channel = await browser_offer()
    try:
        channel.on('open', lambda: channel.send('codigo'))
        answer = await probes.offer('p1', browser.localDescription.sdp)
        await browser.setRemoteDescription(RTCSessionDescription(answer, 'answer'))
        await wait_for(lambda: probes.status('p1')['connected'])
        await probes.close('p1')
    finally:
        await browser.close()
    assert 'sem confirmação' not in caplog.text
