"""BUG-0042: somente console simulado, sem navegador, banco ou equipamento."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent import vision


@pytest.mark.parametrize('lines,valid,expected', [
    (['Ocorreu um erro no uso remoto'], True, 'erro_confirmado'),
    (['Sem sinal'], True, 'erro_confirmado'),
    ([], False, 'inconclusivo'),
    (['Ghost Recon Wildlands'], True, 'ok'),
    (['Carregando'], True, 'ok'),
    ([], True, 'ok'),
    (['Objetivo atualizado', 'Municao 30'], True, 'ok'),
])
def test_agent_capture_verdict(monkeypatch, lines, valid, expected):
    from consoleagent.console_error_guard import inspect_console
    monkeypatch.setattr(vision, 'read_text', lambda image: lines)
    frame = SimpleNamespace(ok=valid, image=Image.new('RGB', (80, 80), 'gray'))
    result = inspect_console(frame, 'Ghost Recon Wildlands')
    assert result['result'] == expected
    assert 'screenshot' not in result


@pytest.mark.parametrize('lines', [
    ['Conecte um controle'],
    ['Ghost Recon Wildlands', 'Nao e possivel usar esse recurso'],
    ['Ocorreu um erro no uso'],
    ['Remote Play connection'],
])
def test_only_suspected_error_sends_synthetic_screenshot(monkeypatch, lines):
    import base64
    import io
    from consoleagent.console_error_guard import inspect_console
    monkeypatch.setattr(vision, 'read_text', lambda image: lines)
    frame = SimpleNamespace(ok=True, image=Image.new('RGB', (1280, 720), 'gray'))
    result = inspect_console(frame, 'Ghost Recon Wildlands')
    assert result['result'] == 'inconclusivo'
    with Image.open(io.BytesIO(base64.b64decode(result['screenshot']))) as image:
        assert image.size == (640, 360)


@pytest.mark.parametrize('valid,image', [
    (False, None), (True, None),
    (False, Image.new('RGB', (80, 80), 'black')),
    (False, Image.new('RGB', (80, 80), 'gray')),
])
def test_unavailable_or_black_capture_never_pauses_or_sends_image(monkeypatch, valid, image):
    from consoleagent.console_error_guard import inspect_console
    read = Mock(side_effect=AssertionError('captura local invalida'))
    monkeypatch.setattr(vision, 'read_text', read)
    assert inspect_console(SimpleNamespace(ok=valid, image=image), '') == {'result': 'inconclusivo'}
    read.assert_not_called()


def test_ocr_failure_is_inconclusive(monkeypatch):
    from consoleagent.console_error_guard import inspect_console
    monkeypatch.setattr(vision, 'read_text', Mock(side_effect=RuntimeError('OCR indisponível')))
    assert inspect_console(SimpleNamespace(ok=True, image=Image.new('RGB', (80, 80))), '') == {'result': 'inconclusivo'}


def test_flag_off_does_not_capture():
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import ConsoleRuntime, Deps
    link = SimpleNamespace(frame=Mock(side_effect=AssertionError('captura desabilitada')))
    runtime = ConsoleRuntime(AgentConfig('fake', 'fake', 'fake'), Deps(link))
    runtime._poll_console_error()
    link.frame.assert_not_called()


def test_clock_and_history_use_only_local_observation(monkeypatch):
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import ConsoleRuntime, Deps
    from consoleagent import runtime as runtime_module
    now = [100.0]
    monkeypatch.setattr(runtime_module.time, 'monotonic', lambda: now[0])
    lines = [['Sem sinal']]
    monkeypatch.setattr(vision, 'read_text', lambda image: lines[0])
    link = SimpleNamespace(frame=lambda: SimpleNamespace(ok=True, image=Image.new('RGB', (80, 80))))
    r = ConsoleRuntime(AgentConfig('fake', 'fake', 'fake', console_error_guard_enabled=True), Deps(link))
    r.session_id = 's'
    r._console_error_title = 'Ghost Recon Wildlands'
    r._poll_console_error()
    now[0] += 3
    assert r._console_error_status(now[0])['seconds'] == 3
    lines[0] = ['Carregando']
    r._poll_console_error()
    recovered = r._console_error_status(now[0])
    assert recovered['result'] == 'ok' and recovered['seconds'] == 0
    assert 'screenshot' not in recovered
    assert recovered['outages'][0]['ended_seconds_ago'] == 0
    now[0] += 2
    lines[0] = ['Ghost Recon Wildlands']
    r._poll_console_error()
    status = r._console_error_status(now[0])
    assert status['result'] == 'ok' and status['seconds'] == 0
    assert status['outages'][0]['started_seconds_ago'] == 5
    assert status['outages'][0]['ended_seconds_ago'] == 2
    now[0] += 6
    assert r._console_error_status(now[0])['result'] == 'inconclusivo'
    r.revoke('s')
    assert r._console_error is None


def test_capture_exception_never_confirms_error(monkeypatch):
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import ConsoleRuntime, Deps
    r = ConsoleRuntime(AgentConfig('fake', 'fake', 'fake', console_error_guard_enabled=True),
                       Deps(SimpleNamespace(frame=Mock(side_effect=RuntimeError('capture failed')))))
    r.session_id = 's'
    r._poll_console_error()
    assert r._console_error['result'] == 'inconclusivo'
    assert 'screenshot' not in r._console_error


def test_capability_requires_local_opt_in():
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app
    client = TestClient(create_app(AgentConfig('fake', 'fake', 'fake', console_error_guard_enabled=True)))
    assert 'console_error_guard' in client.get('/').json()['capabilities']


def test_cached_frame_after_video_stops_is_not_ok(monkeypatch):
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import ConsoleRuntime, Deps
    from consoleagent import runtime as runtime_module
    monkeypatch.setattr(runtime_module.time, 'monotonic', lambda: 100)
    link = SimpleNamespace(running=True, last_video_at=90,
                           frame=Mock(side_effect=AssertionError('quadro antigo não pode confirmar jogo')))
    instance = ConsoleRuntime(AgentConfig('fake', 'fake', 'fake', console_error_guard_enabled=True), Deps(link))
    instance.session_id = 's'
    instance._poll_console_error()
    assert instance._console_error['result'] == 'erro_confirmado'
    link.frame.assert_not_called()
