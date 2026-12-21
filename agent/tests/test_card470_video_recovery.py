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

    hub._closing['console'] = [stuck_entry()]
    hub.peers['console'] = {'session_id': 'player'}      # a oferta nova fecharia este e, se falhar, o novo
    assert await hub.answer('console', 'player', {'sdp': ''}, link, admitted=True) == ANSWER
    hub._closing['other'] = [stuck_entry('x'), stuck_entry('y')]  # o limite é do processo inteiro
    with pytest.raises(WebRtcUnavailable) as refused:
        await hub.answer('console', 'player', {'sdp': ''}, link, admitted=True)
    assert refused.value.code == 'agent_restart_pending'
    assert hub.peers['console'] == {'session_id': 'player'}  # recusa não fecha o par atual


@pytest.mark.asyncio
@pytest.mark.parametrize('playing,accepted', [(True, 1), (False, 2)])
@pytest.mark.parametrize('fails', [False, True])
async def test_limit_holds_with_consoles_readmitting_in_parallel(playing, accepted, fails):
    hub = WebRtcHub()
    hub._closing['preso'] = [stuck_entry('x')]
    consoles = [f'console-{i}' for i in range(4)]
    if playing:
        hub.peers.update({c: {'session_id': c} for c in consoles})

    async def negotiate(console_id, session_id, *args, **kwargs):
        await asyncio.sleep(0)                            # as outras negociações entram aqui
        if console_id in hub.peers:                       # o par anterior trava ao fechar
            hub.peers.pop(console_id)
            hub._closing.setdefault(console_id, []).append(stuck_entry(session_id))
        hub.peers[console_id] = {'session_id': session_id}
        await asyncio.sleep(.01)
        if fails:
            raise RuntimeError('negociação falhou')
        return ANSWER

    async def close(console_id, session_id=None):         # o par recém-criado também trava
        hub._closing.setdefault(console_id, []).append(hub.peers.pop(console_id))
        hub._closing[console_id][-1]['close_stuck'] = True

    hub._answer, hub.close = negotiate, close
    link = Mock(n12_auto_video=None)
    results = await asyncio.gather(*(hub.answer(c, c, {'sdp': ''}, link, admitted=True) for c in consoles),
                                   return_exceptions=True)
    refused = [r for r in results if isinstance(r, WebRtcUnavailable)]
    assert len(results) - len(refused) == accepted
    assert sum(len(rows) for rows in hub._closing.values()) <= hub.MAX_STUCK_CLOSES
    assert hub._reserved_closes == 0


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
