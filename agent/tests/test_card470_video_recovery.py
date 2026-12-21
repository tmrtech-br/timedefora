"""Card 470: close do aioice sem connection_lost e vídeo da sessão admitida com fechamento preso. Só dublês."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent.webrtc import WebRtcHub, WebRtcUnavailable, _require
from test_operational_lease import agent  # noqa: F401 (fixture com agente e link falsos)

ANSWER = ({'type': 'answer', 'sdp': 'resposta'}, 'ok')


@pytest.mark.asyncio
@pytest.mark.parametrize('abortable', [True, False])
async def test_aioice_close_without_connection_lost_finishes(monkeypatch, abortable):
    _require()
    from aioice.ice import StunProtocol
    receiver = Mock()
    protocol = StunProtocol(receiver)
    # Sem abort: é o TurnTransport, cujo socket real fica no protocolo interno.
    transport = Mock(spec=['close', 'abort'] if abortable else ['close', '_TurnTransport__inner_protocol'])
    protocol.connection_made(transport)
    await asyncio.wait_for(protocol.close(), 10)       # antes da correção: nunca termina
    transport.close.assert_called_once()
    (transport.abort if abortable
     else transport._TurnTransport__inner_protocol.transport.abort).assert_called_once()
    protocol.connection_lost(None)                     # aviso atrasado é ignorado
    receiver.protocol_lost.assert_called_once_with(protocol)


@pytest.mark.asyncio
async def test_aioice_normal_close_does_not_abort():
    _require()
    from aioice.ice import StunProtocol
    protocol = StunProtocol(Mock())
    transport = Mock()
    transport.close.side_effect = lambda: asyncio.get_running_loop().call_soon(protocol.connection_lost, None)
    protocol.connection_made(transport)
    await protocol.close()
    transport.abort.assert_not_called()


def test_aioice_patch_refuses_unaudited_version(monkeypatch):
    import aioice
    from consoleagent import aioice_compat
    monkeypatch.setattr(aioice, '__version__', '0.0.0')
    with pytest.raises(RuntimeError, match='0.15.1'):
        aioice_compat.ensure_bounded_close()


def stuck_entry(session_id='player'):
    return {'session_id': session_id, 'close_stuck': True}


@pytest.mark.asyncio
async def test_hub_accepts_only_the_admitted_session_and_limits_accumulation():
    hub = WebRtcHub()
    hub._answer = AsyncMock(return_value=ANSWER)
    link = Mock(n12_auto_video=None)
    hub._closing['console'] = [stuck_entry()]
    with pytest.raises(WebRtcUnavailable) as refused:
        await hub.answer('console', 'player', {'sdp': ''}, link)
    assert refused.value.code == 'agent_restart_pending'
    assert await hub.answer('console', 'player', {'sdp': ''}, link, admitted=True) == ANSWER

    hub._closing['console'] = [stuck_entry(), stuck_entry()]
    hub.peers['console'] = {'session_id': 'player'}      # a oferta nova ainda fecharia este
    assert await hub.answer('console', 'player', {'sdp': ''}, link, admitted=True) == ANSWER
    hub._closing['other'] = [stuck_entry('x')]           # o limite é do processo inteiro
    with pytest.raises(WebRtcUnavailable) as refused:
        await hub.answer('console', 'player', {'sdp': ''}, link, admitted=True)
    assert refused.value.code == 'agent_restart_pending'
    assert hub.peers['console'] == {'session_id': 'player'}  # recusa não fecha o par atual


@pytest.mark.asyncio
async def test_budget_keeps_cost_of_stuck_peer_and_never_waits_for_it():
    from consoleagent.resource_budget import BudgetPolicy, ResourceBudget, Resources
    one = Resources(1, 1, 1, 1)
    budget = ResourceBudget(BudgetPolicy(Resources(2, 2, 2, 2), one, Resources(0, 0, 0, 0), 2, 2, 1))
    budget.pressure(cpu=.1, gpu=.1, memory=.1)
    hub = WebRtcHub(resource_budget=budget)
    hub._answer = AsyncMock(return_value=ANSWER)
    link = Mock(n12_auto_video=None)
    hub._closing['console'] = [stuck_entry() | {'resource_lease': budget.admit()}]
    hub.peers['console'] = {'session_id': 'player', 'resource_lease': budget.admit()}
    with pytest.raises(WebRtcUnavailable, match='Orçamento'):
        await hub.answer('console', 'player', {'sdp': ''}, link, admitted=True)
    assert budget.snapshot()['sessions'] == 2
    hub.peers.pop('console')['resource_lease'].release()
    assert await hub.answer('console', 'player', {'sdp': ''}, link, admitted=True) == ANSWER


def test_blocked_agent_serves_video_only_to_the_admitted_session(agent):  # noqa: F811
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    r = app.state.runtimes['console']
    r.session_id, link._on = 'player', True
    r.media_allowed = lambda *_: True
    hub = app.state.webrtc
    hub._answer = AsyncMock(return_value=ANSWER)
    hub._closing['console'] = [stuck_entry()]
    app.state.admission.block()

    def offer(session_id, console='console'):
        return command('stream/webrtc', {**body, 'session_id': session_id,
                                         'offer': {'type': 'offer', 'sdp': ''}}, console).json()

    accepted = offer('player')
    assert accepted['ok'], accepted
    assert accepted['data']['answer']['sdp'] == 'resposta'
    for refused in (offer('intruso'), offer(''), offer('player', 'outro-console')):
        assert not refused['ok'] and refused['data']['code'] == 'agent_restart_pending'
    assert command('stream/start', {**body, 'session_id': 'player'}).json()['data']['code'] == 'agent_restart_pending'
    hub._answer.assert_awaited_once()
    r.revoke()                                            # sessão encerrada perde a exceção
    assert offer('player')['data']['code'] == 'agent_restart_pending'
    hub._answer.assert_awaited_once()
