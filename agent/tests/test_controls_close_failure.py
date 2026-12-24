"""Teste de controles: falha ao encerrar a conexão não pode apagar o resultado medido.

Tudo local: nenhum console, rede ou conta real.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import pytest

from consoleagent.links import LinkError, PsnLink
from test_card318_panel_idle import panel  # noqa: F401 (fixture)

WARNING = 'A conexão não encerrou a tempo.'
SLOW = 'A conexão demorou a encerrar.'


def _measured(monkeypatch, ok, message, control_result):
    from consoleagent import server
    monkeypatch.setattr(server, '_test_controls', lambda *args: server._result(
        ok, message, 'streaming', {'control_result': control_result}))


def _failing_stop(monkeypatch, link, failures):
    calls, stop = [], link.stop

    def flaky():
        calls.append(1)
        if len(calls) <= failures:
            raise LinkError('Encerramento da conexão PSN anterior não confirmado.')
        stop()

    monkeypatch.setattr(link, 'stop', flaky)
    return calls


@pytest.mark.parametrize('ok,message,control_result', [
    (True, 'Controle aprovado.', 'passed'),
    (False, 'Controle inconclusivo: sem mudança.', 'inconclusive'),
])
def test_close_failure_keeps_measured_result_and_adds_warning(panel, monkeypatch, ok, message, control_result):
    rt, link, call, timers, clock = panel
    _measured(monkeypatch, ok, message, control_result)
    calls = _failing_stop(monkeypatch, link, failures=99)
    monkeypatch.setattr(rt.d, 'sleep', lambda seconds: None)

    response = call('test/controls')

    assert response['ok'] is ok
    assert response['message'] == f'{message} {WARNING}'
    assert response['data'] == {'control_result': control_result, 'close_warning': True}
    assert len(calls) == 2  # retentativa limitada
    # Conexão não é dada como encerrada: a limpeza em segundo plano continua agendada.
    assert link.running and rt._idle_release_timer is timers[-1]
    assert not rt.panel_controls_completed


def test_close_succeeding_only_on_retry_approves_with_warning(panel, monkeypatch, caplog):
    """Card 516: a 1ª tentativa travou; a 2ª concluir não pode esconder o travamento."""
    rt, link, call, timers, clock = panel
    _measured(monkeypatch, True, 'Controle aprovado.', 'passed')
    calls, stop = [], link.stop

    def stuck_once():
        calls.append(1)
        if len(calls) == 1:
            error = LinkError('Encerramento da conexão PSN anterior não confirmado.')
            error.stuck_step = 'canal_controle'
            raise error
        stop()

    monkeypatch.setattr(link, 'stop', stuck_once)
    pauses = []
    monkeypatch.setattr(rt.d, 'sleep', pauses.append)

    with caplog.at_level(logging.WARNING):
        response = call('test/controls')

    assert response['ok'] and response['message'] == f'Controle aprovado. {SLOW}'
    assert response['data'] == {'control_result': 'passed', 'close_warning': True}
    assert len(calls) == 2 and pauses == [1.0]
    assert not link.running and rt._idle_release_timer is None and rt.panel_controls_completed
    text = caplog.text
    assert 'tentativa=1/2' in text and 'tentativa=2/2' in text and text.count('etapa=canal_controle') == 2


def test_close_on_first_attempt_has_no_warning(panel, monkeypatch):
    rt, link, call, timers, clock = panel
    _measured(monkeypatch, True, 'Controle aprovado.', 'passed')
    response = call('test/controls')
    assert response['ok'] and response['message'] == 'Controle aprovado.'
    assert 'close_warning' not in response['data']


def test_real_stop_reports_the_stuck_step_and_second_attempt_concludes(monkeypatch):
    """PsnLink.stop de verdade: a etapa presa estoura o prazo e é cancelada; a repetição volta OK."""
    link = PsnLink()
    real_run = link._run
    monkeypatch.setattr(link, '_run', lambda coro, seconds: real_run(coro, .2))

    async def stuck():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            link._close_trace.enter('canal_controle')
            await asyncio.sleep(60)

    async def open_connection():
        link._connection = asyncio.create_task(stuck())
        await asyncio.sleep(0)

    real_run(open_connection(), 2)
    with pytest.raises(LinkError) as failure:
        link.stop()
    assert failure.value.stuck_step == 'canal_controle'
    link.stop()


def test_close_trace_points_at_the_step_that_hangs(monkeypatch):
    from remoteplay.psn import close_trace, connection

    hang = asyncio.Event

    @asynccontextmanager
    async def context(value=None):
        yield value

    class Control:
        identifier = 'fake'

        def __init__(self, *args):
            pass

        async def switch_to_media(self):
            pass

        async def close(self):
            await hang().wait()

    def returning(value):
        async def fn(*args, **kwargs):
            return value
        return fn

    offer = NS(request={'connRequest': {'candidate': []}}, custom_data=None)
    message = {'connRequest': {'candidate': [{'type': 'LOCAL', 'addr': 'x'}]}}
    peer = NS(duid='d', session=NS(account_id='a'))
    monkeypatch.setattr(connection, 'open_remote_peer', lambda *a, **k: context((peer, None)))
    monkeypatch.setattr(connection, '_open_udp_path', lambda *a, **k: context((None, message, {})))
    monkeypatch.setattr(connection, 'open_control_rudp', lambda *a, **k: context((None, None)))
    monkeypatch.setattr(connection, 'open_ps4_media', lambda *a, **k: context(NS()))
    monkeypatch.setattr(connection, 'confirm_control_offer', returning(offer))
    monkeypatch.setattr(connection, 'wait_for_media_offer', returning(offer))
    monkeypatch.setattr(connection, 'accept_control_candidate', returning(None))
    monkeypatch.setattr(connection, 'register_ps4', returning(NS(mac='m')))
    monkeypatch.setattr(connection, 'initialize_ps4_session', returning(b''))
    monkeypatch.setattr(connection, 'authenticate_ps4_control', returning((b'', b'')))
    monkeypatch.setattr(connection, 'Ps4Control', Control)
    receiver = NS(latest_video=NS(width=1, height=1))
    trace = close_trace.CloseTrace()

    async def scenario():
        close_trace.current.set(trace)
        leave = asyncio.Event()

        async def run():
            async with connection.open_psn_connection(None, 'token', receiver, lambda *a: None):
                await leave.wait()

        task = asyncio.create_task(run())
        await asyncio.sleep(0.01)
        leave.set()
        await asyncio.sleep(0.01)
        step = trace.pending()[0]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return step

    assert asyncio.run(scenario()) == 'canal_controle'


def test_psn_stop_timeout_logs_step_and_time_without_secrets(monkeypatch, caplog):
    link = PsnLink()
    link._connection = object()

    def timeout(coro, seconds):
        coro.close()
        raise TimeoutError('token=segredo')

    monkeypatch.setattr(link, '_run', timeout)
    link._close_trace.enter('canal_controle')
    with caplog.at_level(logging.WARNING, logger='consoleagent.psn_close'), pytest.raises(LinkError):
        link.stop()
    text = caplog.text
    assert 'etapa=canal_controle' in text and 'tempo_ms=' in text and 'erro=TimeoutError' in text
    assert 'segredo' not in text


def test_backend_waits_for_measurement_plus_both_close_attempts(monkeypatch):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    adapter, calls = AgentDelegatingAdapter(), []
    monkeypatch.setattr(adapter, '_call', lambda ref, action, **kwargs: calls.append(kwargs) or {'ok': True})
    adapter.test_controls(None)
    # Medição (~15s) + duas tentativas de 8s + pausa.
    assert calls[0]['timeout'] >= 40
