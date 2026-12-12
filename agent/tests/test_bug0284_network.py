"""#284: diagnóstico e escolha de caminho UDP sem expor endereços."""
import logging
import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from remoteplay.remote.holepunch import PunchFailed
from remoteplay.remote.stun import Mapping


def test_punch_failure_has_safe_stage_and_reason(caplog):
    from consoleagent.links import _log_psn_end_safe
    error = PunchFailed('detalhe privado 192.168.1.2')
    with caplog.at_level(logging.WARNING):
        _log_psn_end_safe(SimpleNamespace(cancelled=lambda: False, exception=lambda: error))
    assert 'etapa=control_udp' in caplog.text
    assert 'motivo=udp_blocked' in caplog.text
    assert '192.168.1.2' not in caplog.text


def test_destination_dependent_mapping_is_not_nat2():
    from remoteplay.remote.stun import classify_nat
    mappings = (Mapping('203.0.113.1', 4000, 'a', 5000),
                Mapping('203.0.113.1', 4001, 'b', 5000))
    assert classify_nat(mappings) == 'symmetric'


@pytest.mark.parametrize('mappings, expected', [
    ((), 'unknown'),
    ((Mapping('203.0.113.1', 4000, 'a', 5000),), 'unknown'),
    ((Mapping('203.0.113.1', 4000, 'a', 5000), Mapping('203.0.113.1', 4000, 'b', 5000)), 'stable'),
])
def test_nat_evidence_requires_multiple_destinations(mappings, expected):
    from remoteplay.remote.stun import classify_nat
    assert classify_nat(mappings) == expected


def test_different_sockets_cannot_prove_symmetric_nat():
    from remoteplay.remote.stun import classify_nat
    assert classify_nat((Mapping('203.0.113.1', 4000, 'a', 5000),
                         Mapping('203.0.113.1', 4001, 'b', 5001))) == 'unknown'


def test_identity_wrapper_preserves_only_safe_udp_diagnostics():
    from consoleagent import identity, links
    error = PunchFailed('segredo 192.168.1.2', stage='media_udp', reason='symmetric_nat')
    with pytest.raises(links.LinkError) as raised:
        identity.transport_failure(error)
    assert raised.value.stage == 'media_udp'
    assert raised.value.reason == 'symmetric_nat'
    assert 'NAT simétrico' in str(raised.value)
    assert 'segredo' not in str(raised.value) and '192.168' not in str(raised.value)
    assert links._safe_psn_network_message(raised.value) == str(raised.value)


@pytest.fixture
def fake_networks(monkeypatch):
    from remoteplay.psn import network
    live = []
    closed = []
    modes = {'192.0.2.1': 'symmetric', '192.0.2.2': 'stable', '100.64.0.1': 'stable'}
    class UDP:
        def __init__(self, *, local_address):
            self.local_address = local_address
        async def __aenter__(self):
            live.append(self.local_address)
            return self
        async def __aexit__(self, *args):
            live.remove(self.local_address)
            closed.append(self.local_address)
        async def probe_many(self):
            mode = modes[self.local_address]
            if mode == 'blocked':
                raise TimeoutError('endereço privado')
            if mode == 'wait':
                await asyncio.Future()
            if mode == 'unknown':
                return (Mapping('203.0.113.1', 4000, 'a', 5000),)
            return (Mapping('203.0.113.1', 4000, 'a', 5000),
                    Mapping('203.0.113.1', 4001 if mode == 'symmetric' else 4000, 'b', 5000))
    monkeypatch.setattr(network, 'StunClient', UDP)
    monkeypatch.setattr(network, 'interface_addresses', lambda: tuple(modes))
    monkeypatch.setattr(network, 'default_route_address', lambda: '192.0.2.1')
    return network, modes, live, closed


@pytest.mark.asyncio
async def test_network_preference_retains_sockets_and_safe_logs(fake_networks, caplog):
    from remoteplay.psn.private_logs import private_ps5_logs
    network, modes, live, closed = fake_networks
    with caplog.at_level(logging.INFO), private_ps5_logs():
        async with network.open_networks() as paths:
            assert [p[0].local_address for p in paths] == ['192.0.2.2', '100.64.0.1', '192.0.2.1']
            assert len(live) == 3
    assert not live and len(closed) == 3
    assert 'estaveis=2 simetricas=1' in caplog.text
    assert '192.0.2' not in caplog.text and '203.0.113' not in caplog.text


@pytest.mark.asyncio
async def test_failed_probe_does_not_discard_other_networks(fake_networks):
    network, modes, live, closed = fake_networks
    modes['192.0.2.2'] = 'blocked'
    async with network.open_networks() as paths:
        assert len(paths) == 2
    assert not live


@pytest.mark.asyncio
async def test_network_cancel_closes_all_sockets(fake_networks):
    network, modes, live, closed = fake_networks
    modes.update({key: 'wait' for key in modes})
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(.02):
            async with network.open_networks():
                pytest.fail('não deveria concluir')
    # Primeiro testa só a rota padrão; cancelamento não abre alternativas.
    assert not live and closed == ['192.0.2.1']


@pytest.mark.asyncio
async def test_all_networks_blocked_reports_stun_timeout(fake_networks):
    from remoteplay.psn.negotiation import NegotiationError
    network, modes, live, closed = fake_networks
    modes.update({key: 'blocked' for key in modes})
    with pytest.raises(NegotiationError) as raised:
        async with network.open_networks():
            pass
    assert raised.value.reason == 'stun_timeout' and not live


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['control_udp', 'media_udp'])
async def test_udp_fallback_and_final_stage(monkeypatch, stage):
    from remoteplay.psn import connection, network
    entered, closed, progress = [], [], []
    @asynccontextmanager
    async def networks(**kwargs):
        yield [(SimpleNamespace(nat_kind=kind), ()) for kind in ('stable', 'symmetric')]
    @asynccontextmanager
    async def candidates(*args, **kwargs):
        kind = kwargs['network'][0].nat_kind
        entered.append(kind)
        try:
            yield kwargs['network'][0], {'connRequest': {}}
        finally:
            closed.append(kind)
    async def select(udp, *args):
        raise PunchFailed(reason='symmetric_nat' if udp.nat_kind == 'symmetric' else 'udp_blocked')
    monkeypatch.setattr(network, 'open_networks', networks)
    monkeypatch.setattr(network, 'firewall_diagnostic', lambda: 'somente leitura')
    monkeypatch.setattr(connection, 'open_control_candidates', candidates)
    monkeypatch.setattr(connection, 'select_control_candidate', select)
    with pytest.raises(PunchFailed) as raised:
        async with connection._open_udp_path(None, None, None, 'PS5', None,
                                              SimpleNamespace(request={'connRequest': {}}),
                                              lambda *args: progress.append(args), stage=stage):
            pass
    assert entered == closed == ['stable', 'symmetric']
    assert raised.value.stage == stage and raised.value.reason == 'symmetric_nat'
    assert any(item[0] == 'network_fallback' for item in progress)


@pytest.mark.parametrize('rows, phrase', [
    ([dict(profile='Public', enabled=True, allow=0, block=0)], 'sem regra UDP'),
    ([dict(profile='Private', enabled=True, allow=2, block=1)], 'possível bloqueio'),
    ([dict(profile='Private', enabled=True, allow=1, block=0)], 'conferir restrições'),
    ([dict(profile='Public', enabled=False, allow=0, block=0)], 'desativado'),
    ([], 'não foi possível'),
    ([dict(profile='segredo 192.168.1.2')], 'não foi possível'),
])
def test_firewall_readonly_active_profile(monkeypatch, rows, phrase):
    from remoteplay.psn import network
    monkeypatch.setattr(network.sys, 'platform', 'win32')
    def run(command, **kwargs):
        script = command[-1]
        assert 'Get-NetConnectionProfile' in script and 'ActiveStore' in script
        assert 'Set-Net' not in script and 'New-Net' not in script and 'Remove-Net' not in script
        assert kwargs['env']['LOCAPLAY_FIREWALL_EXE'] == network.sys.executable
        assert kwargs['timeout'] == 6
        return SimpleNamespace(stdout=json.dumps(rows))
    monkeypatch.setattr(network.subprocess, 'run', run)
    text = network.firewall_diagnostic()
    assert phrase in text and '192.168.1.2' not in text


def test_firewall_failure_never_exposes_output(monkeypatch):
    from remoteplay.psn import network
    monkeypatch.setattr(network.sys, 'platform', 'win32')
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired('segredo', 6, output='192.168.1.2')
    monkeypatch.setattr(network.subprocess, 'run', fail)
    assert '192.168' not in network.firewall_diagnostic()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind, nat_type', [('stable', 2), ('symmetric', 3), ('unknown', 0)])
@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
async def test_offer_advertises_observed_nat_and_bound_interface(monkeypatch, kind, nat_type, platform):
    from remoteplay.psn import negotiation as n
    sent = []
    udp = SimpleNamespace(local_address='192.0.2.10', local_port=5000)
    mappings = (Mapping('203.0.113.1', 4000, 'a', 5000),)
    if kind != 'unknown':
        mappings += (Mapping('203.0.113.1', 4001 if kind == 'symmetric' else 4000, 'b', 5000),)
    async def send(*args):
        sent.append(args[-1])
    async def notifications():
        yield n.SESSION_MESSAGE_CREATED, {'body': 'synthetic'}, None
    monkeypatch.setattr(n, 'send_session_message', send)
    monkeypatch.setattr(n, '_parse_session_message', lambda data: {
        'action': 'RESULT', 'reqId': sent[0]['reqId'], 'error': 0})
    peer = SimpleNamespace(session=SimpleNamespace(account_id='synthetic'), duid='synthetic')
    offer = SimpleNamespace(request={'connRequest': {'sid': 42}})
    async with n.open_control_candidates(None, None, peer, platform, notifications(), offer,
                                         network=(udp, mappings)) as (selected, message):
        assert selected is udp
        assert message['connRequest']['natType'] == (nat_type if platform == 'PS5' else 2)
        assert message['connRequest']['candidate'][1]['addr'] == udp.local_address
        assert message['connRequest']['candidate'][1]['port'] == udp.local_port


@pytest.mark.asyncio
async def test_successful_fallback_keeps_socket_until_context_exit(monkeypatch):
    from remoteplay.psn import connection, network
    calls = []
    @asynccontextmanager
    async def networks(**kwargs):
        try:
            yield [(SimpleNamespace(nat_kind=k), ()) for k in ('stable', 'symmetric')]
        finally:
            calls.append('close_networks')
    @asynccontextmanager
    async def candidates(*args, **kwargs):
        udp = kwargs['network'][0]
        try:
            yield udp, {'connRequest': {}}
        finally:
            calls.append('close_' + udp.nat_kind)
    async def select(udp, *args):
        if udp.nat_kind == 'stable':
            raise PunchFailed()
        return {'type': 'STUN'}
    monkeypatch.setattr(network, 'open_networks', networks)
    monkeypatch.setattr(network, 'firewall_diagnostic', lambda: 'somente leitura')
    monkeypatch.setattr(connection, 'open_control_candidates', candidates)
    monkeypatch.setattr(connection, 'select_control_candidate', select)
    async with connection._open_udp_path(None, None, None, 'PS5', None,
                                        SimpleNamespace(request={'connRequest': {}}), lambda *args: None) as result:
        assert result[0].nat_kind == 'symmetric' and result[2] == {'type': 'STUN'}
        assert calls == ['close_stable']
    assert calls == ['close_stable', 'close_symmetric', 'close_networks']


@pytest.mark.asyncio
async def test_bound_stun_socket_uses_requested_interface():
    from remoteplay.remote.stun import StunClient
    async with StunClient(local_address='127.0.0.1') as udp:
        assert udp.transport.get_extra_info('sockname')[0] == '127.0.0.1'
        assert udp.local_port > 0
    assert udp.transport is None


@pytest.mark.asyncio
@pytest.mark.parametrize('candidates', [None, {}, 'invalid', []])
async def test_invalid_candidates_get_structured_diagnostic(candidates):
    import base64
    from remoteplay.remote.control_probe import select_control_candidate
    own = {'localHashedId': base64.b64encode(bytes(20)).decode(), 'sid': 42}
    with pytest.raises(PunchFailed) as raised:
        await select_control_candidate(None, own, dict(own, candidate=candidates))
    assert raised.value.reason == 'invalid_candidates'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['stable', 'unknown'])
async def test_normal_default_route_never_probes_or_switches_to_other_interfaces(fake_networks, monkeypatch, kind):
    network, modes, live, closed = fake_networks
    modes['192.0.2.2'] = kind
    monkeypatch.setattr(network, 'default_route_address', lambda: '192.0.2.2', raising=False)
    async with network.open_networks() as paths:
        assert [path[0].local_address for path in paths] == ['192.0.2.2']
        assert live == ['192.0.2.2']
    assert closed == ['192.0.2.2']


@pytest.mark.asyncio
async def test_default_symmetric_route_is_retained_when_no_proven_better_network(fake_networks, monkeypatch):
    network, modes, live, closed = fake_networks
    modes.clear()
    modes.update({'192.0.2.2': 'symmetric', '192.0.2.1': 'symmetric'})
    monkeypatch.setattr(network, 'default_route_address', lambda: '192.0.2.1', raising=False)
    async with network.open_networks() as paths:
        assert [path[0].local_address for path in paths] == ['192.0.2.1', '192.0.2.2']


@pytest.mark.asyncio
async def test_shared_default_route_prefers_stable_unshared_alternative(fake_networks, monkeypatch):
    network, modes, live, closed = fake_networks
    monkeypatch.setattr(network, 'default_route_address', lambda: '100.64.0.1')
    async with network.open_networks() as paths:
        assert [path[0].local_address for path in paths] == ['192.0.2.2', '100.64.0.1', '192.0.2.1']


def test_default_route_lookup_does_not_send_packets(monkeypatch):
    from remoteplay.psn import network
    calls = []
    class Route:
        def __enter__(self): return self
        def __exit__(self, *args): calls.append('close')
        def connect(self, endpoint): calls.append('connect')
        def getsockname(self): return '192.0.2.2', 5000
    monkeypatch.setattr(network.socket, 'socket', lambda *args: Route())
    assert network.default_route_address() == '192.0.2.2'
    assert calls == ['connect', 'close']
