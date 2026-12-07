"""Prova de controle com quadros sintéticos; sem console, serviços ou banco."""
from contextlib import contextmanager
from types import SimpleNamespace as NS

import numpy as np
import pytest
from PIL import Image

from consoleagent import server, vision
from consoleagent.config import AgentConfig
from consoleagent.media import Frame


@pytest.fixture(autouse=True)
def control_logs(monkeypatch, tmp_path):
    root = tmp_path / 'control-logs'
    monkeypatch.setattr(server, 'CONTROL_LOG_ROOT', root)
    return root


def picture(kind='still', tick=0, selected=False):
    arr = np.full((360, 640), 35, dtype=np.uint8)
    arr[90:150, 40:120] = 130
    arr[90:150, 150:230] = 180
    x = 150 if selected else 40
    arr[85:90, x:x + 80] = 255
    arr[150:155, x:x + 80] = 255
    # Listras: dão contorno suficiente para a mudança passar do piso do PS4, como numa tela real.
    for offset in range(0, 80, 8):
        arr[160:190, x + offset:x + offset + 4] = 255
    if kind == 'clock':
        arr[5:50, 500:630] = (tick * 40) % 255
    if kind == 'animation':
        arr = np.clip(arr.astype(int) + tick * 8, 0, 255).astype('uint8')
    return Frame(True, 'quadro simulado', image=Image.fromarray(arr))


def runtime(monkeypatch, kind='still', responds=False, fail_after=False):
    state = NS(selected=False, tick=0, calls=[], reads=0)
    def frame():
        state.reads += 1
        if fail_after and state.selected:
            raise RuntimeError('captura indisponível')
        state.tick += 1
        return picture(kind, state.tick, state.selected)
    def press(button, duration):
        state.calls.append(button)
        if responds:
            state.selected = button == 'dpad_right'
    r = NS(streaming=True, session_id=None, link=NS(frame=frame), ensure_pad=lambda: NS(press=press),
           _focused_name=lambda image: 'Jogo B' if np.asarray(image)[85, 150] > 240 else 'Jogo A',
           _screen_text=lambda image: ['Jogo A', 'Jogo B', 'Iniciar'])
    monkeypatch.setattr(server.time, 'sleep', lambda _: None)
    monkeypatch.setattr(vision, 'read_text', lambda image: ['PERFIL-B'])
    return r, state


@pytest.mark.parametrize('kind', ['still', 'clock', 'animation'])
def test_unrelated_motion_never_approves(monkeypatch, kind):
    r, state = runtime(monkeypatch, kind)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert result['ok'] is False
    assert result['data']['control_result'] == 'inconclusive'
    assert 'novamente' in result['message'].lower()
    assert 'menu' not in result['message'].lower()
    assert result['data']['observed_profile'] == 'PERFIL-B'
    assert not state.selected


@pytest.mark.parametrize('kind', ['still', 'clock', 'animation'])
def test_repeated_selection_movement_and_return_approves(monkeypatch, kind):
    r, state = runtime(monkeypatch, kind, responds=True)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert result['ok'] is True
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_left'] * 2
    assert not state.selected


def test_ps4_approves_without_menu_text_or_focus_name(monkeypatch):
    r, state = runtime(monkeypatch, responds=True)
    r._screen_text = lambda image: ['Cena de jogo']
    r._focused_name = lambda image: ''
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert result['ok'] is True
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_left'] * 2


def test_ps4_approves_with_idle_noise_and_return_within_25_percent(monkeypatch):
    from consoleagent import media
    r, state = runtime(monkeypatch, responds=True)
    measurements = iter([0.65, 15.76, 2.81, 15.76, 2.81])
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert result['ok'] is True, result
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_left'] * 2
    assert len(result['data']['samples']) == 2


@pytest.mark.parametrize('noise,changed,returned,expected_fail', [
    (0.2, 2.9, 0.1, 'sem_mudanca'),       # abaixo do piso PS4 (3.0)
    (2.0, 5.5, 0.1, 'sem_mudanca'),       # apenas animacao de fundo (changed <= noise * 3)
    (0.65, 15.76, 3.95, 'nao_voltou'),    # retorno > 25% de changed (3.94)
])
def test_ps4_rejects_insufficient_change_or_return_and_saves_evidence(
    monkeypatch, control_logs, noise, changed, returned, expected_fail
):
    import json
    from consoleagent import media
    r, state = runtime(monkeypatch, responds=True)
    measurements = iter([noise, changed, returned])
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert result['ok'] is False
    assert result['data']['control_result'] == 'inconclusive'
    assert state.calls == ['dpad_right', 'dpad_left']
    folders = list(control_logs.iterdir())
    assert len(folders) == 1
    info = json.loads((folders[0] / 'info.json').read_text(encoding='utf-8'))
    assert info['noise'] == noise
    assert info['changed'] == changed
    assert info['returned'] == returned
    assert expected_fail in info['failed_conditions']
    assert {'antes.png', 'depois.png', 'volta.png', 'info.json'} <= {p.name for p in folders[0].iterdir()}


def test_non_reversible_button_is_inconclusive_without_input(monkeypatch):
    r, state = runtime(monkeypatch)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='cross'), r)
    assert not result['ok'] and result['data']['control_result'] == 'inconclusive'
    assert state.calls == []


def test_unconfirmed_return_never_approves(monkeypatch):
    r, state = runtime(monkeypatch, responds=True)
    def press(button, duration):
        state.calls.append(button)
        state.selected = True  # comando de retorno perdido
    r.ensure_pad = lambda: NS(press=press)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert not result['ok'] and result['data']['control_result'] == 'inconclusive'
    assert state.calls == ['dpad_right', 'dpad_left']


def test_single_success_is_not_enough(monkeypatch):
    r, state = runtime(monkeypatch, responds=True)
    def press(button, duration):
        state.calls.append(button)
        state.selected = button == 'dpad_right' and len(state.calls) == 1
    r.ensure_pad = lambda: NS(press=press)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert not result['ok'] and result['data']['control_result'] == 'inconclusive'
    assert state.calls == ['dpad_right', 'dpad_left'] * 2


def test_invalid_frame_never_receives_input(monkeypatch):
    r, state = runtime(monkeypatch)
    r.link.frame = lambda: Frame(False, 'sem vídeo')
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert not result['ok'] and result['data']['control_result'] == 'inconclusive'
    assert state.calls == []


def test_animation_measurement_does_not_change_video_audio_motion():
    from consoleagent.media import motion
    first, second = picture('animation', 1), picture('animation', 2)
    assert motion(first, second) > 0.5  # medição original de imagem/áudio preservada
    assert motion(first, second, (0.04, 0.20, 0.98, 0.60), edges=True) < 0.5


def test_capture_failure_still_returns_button(monkeypatch):
    r, state = runtime(monkeypatch, responds=True, fail_after=True)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert result['ok'] is False
    assert result['data']['control_result'] == 'inconclusive'
    assert state.calls == ['dpad_right', 'dpad_left']
    assert not state.selected


def test_profile_ocr_unavailable_does_not_block_control(monkeypatch):
    r, _ = runtime(monkeypatch, responds=True)
    def unavailable(image):
        raise vision.VisionUnavailable('OCR indisponível')
    monkeypatch.setattr(vision, 'read_text', unavailable)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), r)
    assert result['ok'] is True
    assert result['data']['observed_profile'] is None


@pytest.mark.parametrize('reported_ok', [True, False])
def test_backend_consumes_inconclusive_without_validation(monkeypatch, reported_ok):
    # Importação direta fora de backend/tests evita fixtures que criam/apagam banco.
    from app.routers import admin
    from app.gamebridge.contract import AdapterResult
    cfg = dict(id='cfg', version=1, network_route='internet_psn', psn_account_id=None,
               video_validated_at=True, audio_validated_at=True, heartbeat_validated_at=True,
               control_validated_at=None, validated_at=None, connection_status='online')
    writes, inserted = [], []
    class Conn:
        def execute(self, sql, params=None):
            writes.append(sql)
    @contextmanager
    def tx(*args):
        yield Conn()
    monkeypatch.setattr(admin, 'tx', tx)
    monkeypatch.setattr(admin, 'one', lambda conn, sql, args: cfg)
    monkeypatch.setattr(admin, '_require_running_diagnostic', lambda *args: None)
    monkeypatch.setattr(admin, 'console_ref', lambda *args: NS(method='console_agent'))
    monkeypatch.setattr(admin, 'insert', lambda conn, table, row: inserted.append(row))
    monkeypatch.setattr(admin, 'get_adapter', lambda _: NS(simulated=False, test_controls=lambda ref:
        AdapterResult(reported_ok, False, 'Inconclusivo: abra o menu e teste novamente.',
                      data={'control_result': 'inconclusive', 'observed_profile': 'PERFIL-B'})))
    result = admin._run_test('console', 'controls', None, NS(user_id='owner'), run_id='run')
    assert result['result'] == 'inconclusive'  # prevalece mesmo com ok contraditório
    assert inserted[0]['result'] == 'not_available'  # contrato SQL existente
    assert inserted[0]['metrics'].obj['control_result'] == 'inconclusive'
    assert any('control_validated_at=null, validated_at=null' in sql for sql in writes)
    assert not any('set validated_at=%s' in sql or 'set control_validated_at=%s' in sql for sql in writes)


def test_control_request_allows_time_for_repeated_observation(monkeypatch):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    adapter = AgentDelegatingAdapter()
    calls = []
    def call(ref, action, **kwargs):
        calls.append(kwargs)
        return {'ok': False, 'data': {'control_result': 'inconclusive'}}
    monkeypatch.setattr(adapter, '_call', call)
    adapter.test_controls(None)
    assert calls[0].get('timeout', adapter.timeout) >= 30
