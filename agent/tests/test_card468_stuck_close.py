"""Card 468: close() do WebRTC que nunca termina. Só dublês; nenhum console, vigia ou serviço real."""
import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent.restart_guard import AdmissionGate, RestartRecovery, RestartVigia, is_admission
from consoleagent.webrtc import WebRtcHub, WebRtcUnavailable
from test_operational_lease import agent  # noqa: F401 (fixture com agente e link falsos)


def fake_peer(release: asyncio.Event):
    """pc.close() preso até release; o descarte dos transportes conclui, como na ocorrência de 21/12."""
    transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
    pc = Mock(close=AsyncMock(side_effect=release.wait), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport, stop=AsyncMock()),
        receiver=SimpleNamespace(transport=transport))]
    return pc


@pytest.fixture
def fast(monkeypatch):
    wait_for = asyncio.wait_for

    async def shortened(awaitable, timeout):
        return await wait_for(awaitable, .02 if timeout == 5 else .2 if timeout == 20 else timeout)

    monkeypatch.setattr(asyncio, 'wait_for', shortened)
    monkeypatch.setattr(WebRtcHub, 'STUCK_SECONDS', .05)


@pytest.mark.asyncio
async def test_never_ending_close_is_bounded_and_keeps_resources(fast, caplog):
    hub = WebRtcHub()
    hub.on_stuck = Mock()
    release = asyncio.Event()
    encoder, slot = Mock(), Mock()
    hub.peers['console-a'] = dict(session_id='s', pc=fake_peer(release), video=None, audio=None,
                                  n12_encoders=[encoder], n12_slot=slot)
    await hub.close('console-a')
    await asyncio.sleep(.15)
    assert hub.stuck() == ['console-a']
    hub.on_stuck.assert_called_once()
    line = next(r.getMessage() for r in caplog.records if 'fechamento_preso' in r.getMessage())
    assert 'espera=' in line and 'sem_tarefa' not in line.split('espera_interna=')[0]
    encoder.reset.assert_not_called()       # encoder pode ter thread viva
    slot.release.assert_not_called()
    started = asyncio.get_running_loop().time()
    with pytest.raises(RuntimeError, match='preso'):
        await hub.confirm_closed('console-a')
    assert asyncio.get_running_loop().time() - started < .1
    with pytest.raises(WebRtcUnavailable) as refused:
        await hub.answer('console-b', 's2', {'sdp': ''}, Mock(n12_auto_video=None))
    assert refused.value.code == 'agent_restart_pending'

    release.set()                            # término atrasado libera normalmente
    await asyncio.sleep(.05)
    assert hub.stuck() == []
    await hub.confirm_closed('console-a')
    # dispose() só solta referências; quem codifica em thread segura o próprio encoder.
    slot.release.assert_called_once()


@pytest.mark.asyncio
async def test_normal_close_never_triggers(fast):
    hub = WebRtcHub()
    hub.on_stuck = Mock()
    release = asyncio.Event()
    release.set()
    hub.peers['c'] = dict(session_id='s', pc=fake_peer(release), video=None, audio=None)
    await hub.confirm_closed('c')
    await asyncio.sleep(.1)
    hub.on_stuck.assert_not_called()
    assert hub.stuck() == []


def test_admission_in_flight_and_idleness_use_the_same_lock():
    gate = AdmissionGate()
    assert gate.enter(True)                  # admitido antes do bloqueio
    gate.block()
    assert not gate.quiet(lambda: True)      # ainda em andamento: não é ocioso
    assert not gate.enter(True)
    gate.leave()
    entered = threading.Event()
    racer = threading.Thread(target=lambda: gate.enter(True) and entered.set())

    def idle():
        racer.start()                        # admissão chega durante a checagem
        racer.join(.05)
        return True

    assert gate.quiet(idle)
    racer.join(1)
    assert not entered.is_set() and gate.inflight == 0


def test_only_cleanup_and_current_session_commands_pass_while_blocked():
    for action in ('console/prepare', 'connect', 'stream/start', 'stream/webrtc', 'pair', 'script/test',
                   'test/controls', 'screen/snapshot', 'discover', 'acao-nova'):
        assert is_admission(action, {}), action
    for action in ('stream/stop', 'disconnect', 'input/revoke', 'input', 'health', 'stream/status'):
        assert not is_admission(action, {}), action
    assert not is_admission('connect', {'poll_only': True})


class Vigia(RestartVigia):
    def __init__(self, home):
        super().__init__(home, eligible=True)
        self.alerts = []

    def alert(self, state):
        self.alerts.append(state)
        super().alert(state)


def recovery(vigia, *, stuck=lambda: ['c'], idle=lambda: True):
    gate = AdmissionGate()
    flow = RestartRecovery(gate, stuck, idle, vigia)
    flow.POLL_SECONDS, flow.PICKUP_SECONDS, flow.RESULT_SECONDS = .005, .03, .2
    return gate, flow


@pytest.mark.asyncio
async def test_absent_vigia_keeps_block_and_alert(tmp_path):
    (tmp_path / 'pedidos-reinicio').mkdir()  # pasta existe, mas ninguém consome o pedido
    vigia = Vigia(tmp_path)
    gate, flow = recovery(vigia)
    flow.start()
    await flow.task
    assert flow.state == 'vigia_ausente' and gate.blocked
    assert not vigia.request_path.exists()   # pedido velho não fica para depois
    alert = json.loads(vigia.alert_path.read_text(encoding='utf-8'))
    assert alert['estado'] == 'vigia_ausente' and 'reinicie' in alert['texto']
    first = flow.task
    flow.start()
    assert flow.task is first                # não repete o pedido


@pytest.mark.asyncio
async def test_requests_only_when_idle_and_reports_failure(tmp_path):
    (tmp_path / 'pedidos-reinicio').mkdir()
    vigia = Vigia(tmp_path)
    idle = [False]
    gate, flow = recovery(vigia, idle=lambda: idle[0])
    flow.start()
    await asyncio.sleep(.05)
    assert gate.blocked and not vigia.request_path.exists() and flow.state == 'aguardando_ociosidade'
    idle[0] = True
    while not vigia.request_path.exists():
        await asyncio.sleep(.002)
    assert vigia.request_path.read_bytes() == b''
    ticks = vigia.request()
    vigia.request_path.unlink()              # o vigia apaga antes de agir
    vigia.result_path.write_text(json.dumps({'pedido_ticks': ticks, 'ok': False, 'motivo': 'erro'}))
    await flow.task
    assert flow.state == 'reinicio_falhou' and gate.blocked


@pytest.mark.asyncio
async def test_late_close_before_request_lifts_the_block(tmp_path):
    vigia = Vigia(tmp_path)
    stuck = [['c']]
    gate, flow = recovery(vigia, stuck=lambda: stuck[0], idle=lambda: False)
    flow.start()
    await asyncio.sleep(.02)
    stuck[0] = []
    await flow.task
    assert not gate.blocked and flow.state is None and not vigia.alert_path.exists()


def test_instance_outside_installed_venv_cannot_request(tmp_path, monkeypatch):
    (tmp_path / 'pedidos-reinicio').mkdir()
    monkeypatch.setenv('PAINEL_HOME', str(tmp_path))
    vigia = RestartVigia.default()
    assert not vigia.eligible and vigia.request() is None
    assert not (tmp_path / 'pedidos-reinicio' / 'agente.pedido').exists()


def test_http_refuses_admissions_and_keeps_cleanup(agent):  # noqa: F811
    app, guard, link, old, body, command = agent
    app.state.admission.block()
    refused = command('stream/start').json()
    assert not refused['ok'] and refused['data']['code'] == 'agent_restart_pending'
    status = command('stream/status')
    assert status.status_code == 200 and 'code' not in status.json()['data']
    assert app.state.admission.inflight == 0


def test_panel_shows_the_alert(tmp_path, monkeypatch):
    from painel import services
    monkeypatch.setattr(services, 'HOME', Path(tmp_path))
    assert services.agent_alert() is None
    RestartVigia(tmp_path, eligible=True).alert('vigia_ausente')
    shown = services.agent_alert()
    assert shown['nivel'] == 'erro' and 'reinicie o ConsoleAgent' in shown['texto']
