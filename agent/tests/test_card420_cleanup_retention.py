"""Card 420: diagnóstico do recibo de limpeza retido. Só dublês; nenhum console."""
import asyncio
import logging
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from consoleagent.cleanup_retention import CleanupRetention
from test_operational_lease import agent  # noqa: F401 (fixture com agente e link falsos)

STATE = dict(concessao='viva', sessao_ativa=False, transmitindo=False, trabalho_vivo=False,
             controle='sem_conexao', pc_close='pendente', descarte='concluido')


def retained(caplog):
    return [r.getMessage() for r in caplog.records if 'limpeza.recibo_retido' in r.getMessage()]


def released(caplog):
    return [r.getMessage() for r in caplog.records if 'limpeza.recibo_liberado' in r.getMessage()]


def test_throttles_repeats_and_reports_duration(caplog):
    caplog.set_level(logging.INFO)
    now = [100.0]
    tracker = CleanupRetention(clock=lambda: now[0])
    for stage in ('video', 'expiracao_local', 'video', 'expiracao_local'):
        tracker.report('console-abcdef', 1, stage, STATE)
    assert len(retained(caplog)) == 2  # caminhos alternados não repetem a linha
    now[0] += 59
    tracker.report('console-abcdef', 1, 'video', STATE)
    assert len(retained(caplog)) == 2
    now[0] += 2
    tracker.report('console-abcdef', 1, 'video', STATE)
    assert 'retido_s=61' in retained(caplog)[-1] and len(retained(caplog)) == 3
    tracker.delivered('console-abcdef', 1)
    tracker.delivered('console-abcdef', 1)
    assert len(released(caplog)) == 1 and 'retido_s=61' in released(caplog)[0]
    assert 'console=console- ' in released(caplog)[0]


def test_new_generation_restarts_and_clean_delivery_is_silent(caplog):
    caplog.set_level(logging.INFO)
    now = [0.0]
    tracker = CleanupRetention(clock=lambda: now[0])
    tracker.delivered('c', 1)
    assert not caplog.records
    tracker.report('c', 1, 'video', STATE)
    now[0] += 30
    tracker.report('c', 2, 'video', STATE)
    assert 'geracao=2' in retained(caplog)[-1] and 'retido_s=0' in retained(caplog)[-1]


def test_pending_pc_close_is_logged_once_and_release_reports(agent, monkeypatch, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    wait_for = asyncio.wait_for

    async def shortened(awaitable, timeout):
        return await wait_for(awaitable, .02 if timeout == 5 else .05 if timeout == 20 else timeout)

    monkeypatch.setattr(asyncio, 'wait_for', shortened)
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    done = threading.Event()

    async def close():
        while not done.is_set():
            await asyncio.sleep(.001)

    transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
    pc = Mock(close=AsyncMock(side_effect=close), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
    app.state.webrtc.peers['console'] = dict(session_id='segredo-sessao', pc=pc, video=None, audio=None)
    try:
        for _ in range(3):
            response = command('disconnect').json()
            assert not response['ok'] and 'operational_cleanup' not in response['data']
            assert 'console' in guard.slots  # retenção preservada
        lines = retained(caplog)
        assert lines and all('pc_close=pendente' in line for line in lines)
        # A primeira tentativa pega o descarte ainda em curso; a seguinte já concluído.
        assert len(lines) <= 2
        text = '\n'.join(lines)
        assert 'segredo' not in text and 'sony:' not in text and old['binding'] not in text
    finally:
        done.set()
    deadline = time.monotonic() + 2
    while app.state.webrtc._closing and time.monotonic() < deadline:
        time.sleep(.005)
    cleaned = command('disconnect').json()
    assert cleaned['ok'] and cleaned['data']['operational_cleanup']['generation'] == old['generation']
    assert len(released(caplog)) == 1


def test_clean_disconnect_logs_nothing(agent, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    assert command('disconnect').json()['ok']
    assert not retained(caplog) and not released(caplog)


def test_failed_stop_reports_active_session_and_diagnostic_never_breaks(agent, monkeypatch, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    app, guard, link, old, body, command = agent
    assert command('stream/status').status_code == 200
    app.state.runtimes['console'].session_id, link._on = 'jogador', True
    assert not command('disconnect').json()['ok']  # FlakyPsnLink falha no primeiro stop
    line = retained(caplog)[-1]
    assert 'etapa=comando' in line and 'sessao_ativa=True' in line and 'jogador' not in line
    app.state.runtimes['console'].session_id = None
    assert command('disconnect').json()['ok']

    def broken(*_):
        raise RuntimeError('diagnóstico quebrado')

    monkeypatch.setattr(app.state.webrtc, 'cleanup_state', broken)
    successor = {**body, 'operational_lease': {**old, 'generation': 2}}
    assert command('stream/status', successor).status_code == 200
    app.state.runtimes['console'].session_id = 'jogador'
    other = {**successor, 'session_id': 'outra'}
    response = command('stream/stop', other)
    assert response.status_code == 200 and 'console' in guard.slots
    app.state.runtimes['console'].session_id = None
