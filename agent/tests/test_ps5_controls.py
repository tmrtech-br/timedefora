"""MEL-0051: capturas recortadas e comandos simulados; nunca conecta ao console."""
from pathlib import Path
import json
import re
import threading
import time
from itertools import chain, repeat
from types import SimpleNamespace as NS

import pytest
from PIL import Image, ImageDraw

from consoleagent import media, server, vision
from consoleagent.config import AgentConfig
from consoleagent.media import Frame
from consoleagent.runtime import ConsoleRuntime

FIXTURES = Path(__file__).parent / 'fixtures' / 'ps5'


@pytest.fixture(autouse=True)
def control_logs(monkeypatch, tmp_path):
    root = tmp_path / 'control-logs'
    monkeypatch.setattr(server, 'CONTROL_LOG_ROOT', root)
    return root


def home(index=0):
    image = Image.new('L', (1280, 720))
    with Image.open(FIXTURES / f'home_row_{index}.png') as row:
        image.paste(row, (0, 75))
    with Image.open(FIXTURES / 'tabs.png') as tabs:
        image.paste(tabs, (45, 25))
    return image


def ocr(image):
    # OCR determinístico para CI Linux; geometria/pixels vêm dos recortes reais.
    if image.height <= 80:  # foco do PS5 chega ampliado 2x (card 520)
        return ['Jogos', 'Mídia'] if image.width < 300 else ['Boas-vindas']
    return ['Jogos', 'Mídia', 'Boas-vindas']


@pytest.mark.parametrize('index', range(6))
def test_real_home_signature(monkeypatch, index):
    monkeypatch.setattr(vision, 'read_text', ocr)
    assert vision.ps5_home_screen(home(index), 'Boas-vindas', ocr(home(index)))


def test_runtime_uses_ps5_focus_crop(monkeypatch):
    boxes = []
    def read(image):
        boxes.append(image.size)
        return ['Boas-vindas']
    monkeypatch.setattr(vision, 'read_text', read)
    runtime = NS(_target=NS(platform='PS5'))
    assert ConsoleRuntime._focused_name(runtime, home()) == 'Boas-vindas'
    assert boxes == [(600, 40), (1200, 80)]  # original e ampliada 2x (card 520)


def setup(monkeypatch, *, responds=True, returns=True, kind='home', failure=False, real_idle=False,
          button='dpad_right'):
    state = NS(selected=False, calls=[], tick=0)
    outbound = button
    def frame():
        if failure and state.selected:
            raise RuntimeError('captura indisponível')
        image = home(state.tick % 6 if real_idle else 0)
        draw = ImageDraw.Draw(image)
        if state.selected:
            draw.rectangle((230, 160, 830, 200), fill=0)
            draw.text((240, 170), 'PlayStation Store', fill=255)
        # Movimento fora da seleção: não pode provar controle.
        state.tick += 1
        draw.rectangle((900, 300, 1279, 719), fill=state.tick * 10 % 255)
        draw.text((1150, 20), str(state.tick), fill=255)
        if kind == 'game':
            draw.rectangle((0, 0, 850, 205), fill=0)
        if kind == 'no_row':
            draw.rectangle((0, 75, 850, 159), fill=0)
        if kind == 'no_tabs':
            draw.rectangle((0, 0, 300, 74), fill=0)
        return Frame(True, 'simulado', image=image)
    def read(image):
        if image.height <= 80:  # foco do PS5 chega ampliado 2x (card 520)
            if image.width < 300:
                return ['Jogos', 'Mídia'] if image.getbbox() else []
            return ['PlayStation Store' if state.selected else 'Boas-vindas']
        return ['Jogos', 'Mídia', 'PlayStation Store' if state.selected else 'Boas-vindas']
    def press(button, duration):
        state.calls.append(button)
        if responds:
            state.selected = button == outbound or not returns
    runtime = NS(streaming=True, session_id=None, _target=NS(platform='PS5'), link=NS(frame=frame),
                 ensure_pad=lambda: NS(press=press))
    runtime._focused_name = lambda image: ConsoleRuntime._focused_name(runtime, image)
    runtime._screen_text = lambda image: read(image) + ([kind] if kind != 'home' else [])
    monkeypatch.setattr(vision, 'read_text', read)
    # Substitui apenas a referência do servidor; o módulo time real permanece intacto.
    monkeypatch.setattr(server, 'time', NS(sleep=lambda _: None, monotonic=time.monotonic))
    return runtime, state


@pytest.mark.parametrize('button,back', [('dpad_left', 'dpad_right'), ('dpad_right', 'dpad_left')])
def test_ps5_approves_one_cycle_without_ocr_or_focus_name(monkeypatch, button, back):
    runtime, state = setup(monkeypatch, button=button)
    monkeypatch.setattr(vision, 'focused_name', lambda *args: (_ for _ in ()).throw(AssertionError('não deve ler foco')))
    runtime._screen_text = lambda image: (_ for _ in ()).throw(AssertionError('não deve ler menu'))
    result = server._test_controls(AgentConfig('', '', '', control_test_button=button), runtime)
    assert result['ok'], result
    assert state.calls == [button, button, back]
    assert not state.selected
    assert result['data']['observed_profile'] is None
    assert result['data']['button'] == button
    assert len(result['data']['samples']) == 1
    assert 'duas repetições' not in result['message']


def test_real_idle_tile_animation_does_not_block_focus_proof(monkeypatch):
    runtime, state = setup(monkeypatch, real_idle=True)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('returned', [1.22, 0.97, 0.95, 0.94, 2.5])
def test_ps5_accepts_small_return_residue_from_bench(monkeypatch, returned):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    measurements = bench(0.02, 15.1, returned)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('changed,returned', [
    (15.1, 15.0),
    (15.1, 3.78),   # > 25% de 15.1 (3.775)
    (4.0, 1.01),    # > 25% de 4.0 (1.0)
])
def test_ps5_rejects_unproven_return_residue(monkeypatch, changed, returned):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    measurements = bench(0.02, changed, *[returned] * 7)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert result['data']['samples'][0]['return_motion'] == returned
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('noise,changed,returned,expected_fail', [
    (0.05, 0.5, 0.0, 'sem_mudanca'),    # nao excede piso PS5 (0.5)
    (0.5, 1.5, 0.0, 'sem_mudanca'),     # apenas animacao de fundo (changed <= noise * 3)
    (0.2, 10.0, 2.51, 'nao_voltou'),    # retorno > 25% de changed
])
def test_ps5_rejects_insufficient_change_or_return(monkeypatch, noise, changed, returned, expected_fail):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    settling_clock(monkeypatch)
    measurements = (bench(noise, changed, *[returned] * 7) if expected_fail == 'nao_voltou'
                    else chain([noise, changed], repeat(returned)))
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert state.calls == (['dpad_right', 'dpad_right', 'dpad_left'] if expected_fail == 'nao_voltou'
                           else ['dpad_right', 'dpad_left', 'dpad_left', 'dpad_right'])


def test_ps5_high_idle_noise_does_not_fail_alone_and_scales_threshold(monkeypatch):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    measurements = bench(0.75, 2.26, 0.2)  # 2.26 > 0.75 * 3 (2.25)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


def bench(noise, changed, *returned):
    """Medidas: ruído, 1º aperto, 2º aperto na ponta (olhado 2x), oposto que anda e volta."""
    return chain([noise, changed, 0.0, 0.0, 9.0], returned)


def settling_clock(monkeypatch):
    clock = NS(now=0.0, sleeps=[])
    def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds
    monkeypatch.setattr(server.time, 'sleep', sleep)
    monkeypatch.setattr(server.time, 'monotonic', lambda: clock.now)
    return clock


@pytest.mark.parametrize('different_title', [False, True])
def test_ps5_return_ignores_dark_background_but_requires_same_title(monkeypatch, different_title):
    runtime, state = setup(monkeypatch)
    settling_clock(monkeypatch)
    measurements = []
    original_motion = media.motion
    def measure(*args, **kwargs):
        measurements.append(kwargs)
        return original_motion(*args, **kwargs)
    monkeypatch.setattr(media, 'motion', measure)
    original_frame = runtime.link.frame
    def frame():
        capture = original_frame()
        if state.tick >= 7 and not state.selected:
            image = capture.image
            # Preserve light text, change only the dark artwork within the measured crop.
            box = tuple(int(v * image.size[i % 2]) for i, v in enumerate(vision.PS5_CONTROL_REGION))
            crop = image.crop(box)
            pixels = crop.load()
            for y in range(crop.height):
                for x in range(crop.width):
                    if pixels[x, y] <= 170:
                        pixels[x, y] = 160 if (x + y) % 2 else 20
            if different_title:
                crop = Image.new('L', crop.size, 20)
                ImageDraw.Draw(crop).rectangle((0, 0, crop.width // 3, crop.height - 1), fill=255)
            image.paste(crop, box[:2])
        return capture
    runtime.link.frame = frame
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'] is (not different_title), result
    sample = result['data']['samples'][0]
    assert sample['return_motion_method'] == 'light_text_thin_strokes'
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']
    assert sample['return_recaptures'] == (6 if different_title else 0)
    assert all(c == {'light_text': True, 'strokes': True} for c in measurements)
    assert len(measurements) == (12 if different_title else 6)


@pytest.mark.parametrize('background', [0, 170, 255])
def test_ps5_empty_initial_text_mask_never_approves(monkeypatch, background):
    runtime, state = setup(monkeypatch)
    settling_clock(monkeypatch)
    original_frame = runtime.link.frame
    def frame():
        capture = original_frame()
        if not state.selected:
            image = capture.image
            box = tuple(int(v * image.size[i % 2]) for i, v in enumerate(vision.PS5_CONTROL_REGION))
            ImageDraw.Draw(image).rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=background)
        return capture
    runtime.link.frame = frame
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok'], result
    assert 'sem o título' in result['message']
    assert state.calls == []


def test_light_text_motion_threshold_and_missing_text():
    first = Image.new('L', (100, 40), 170)
    ImageDraw.Draw(first).rectangle((10, 10, 19, 19), fill=171)
    second = first.point(lambda value: 255 if value > 170 else 0)
    assert media.motion(Frame(True, '', image=first), Frame(True, '', image=second),
                        light_text=True) == 0.0
    for value in [0, 170, 255]:
        blank = Frame(True, '', image=Image.new('L', first.size, value))
        assert media.motion(blank, blank, light_text=True) is None
    sparse = Image.new('L', first.size, 0)
    sparse.putpixel((10, 10), 255)
    capture = Frame(True, '', image=sparse)
    assert media.motion(capture, capture, light_text=True) is None


@pytest.mark.parametrize('size', [(1280, 720), (1920, 1080)])
def test_failed_ps5_return_saves_only_measured_crops(monkeypatch, control_logs, size):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    settling_clock(monkeypatch)
    frames = []
    original_frame = runtime.link.frame
    def frame():
        capture = original_frame()
        capture.image = capture.image.resize(size)
        frames.append(capture.image.copy())
        return capture
    runtime.link.frame = frame
    measurements = chain([0.0, 16.89, 0.0, 0.0, 9.0], repeat(4.38))
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['samples'][0]['return_recaptures'] == 6
    folders = list(control_logs.iterdir())
    assert len(folders) == 1
    folder = folders[0]
    assert re.fullmatch(r'control-\d{8}-\d{6}', folder.name)
    assert {p.name for p in folder.iterdir()} == {'antes_repouso.png', 'antes.png', 'depois.png', 'volta.png', 'info.json'}
    box = tuple(int(value * size[i % 2]) for i, value in enumerate(vision.PS5_CONTROL_REGION))
    for filename, image in [('antes_repouso.png', frames[0]), ('antes.png', frames[1]), ('depois.png', frames[2]), ('volta.png', frames[-1])]:
        expected = image.crop(box)
        with Image.open(folder / filename) as saved:
            assert saved.size == expected.size
            assert saved.tobytes() == expected.tobytes()
    info = json.loads((folder / 'info.json').read_text(encoding='utf-8'))
    assert info['noise'] == 0.0
    assert info['changed'] == 16.89
    assert info['returned'] == 4.38
    assert info['return_motion_method'] == 'light_text_thin_strokes'
    assert info['failed_conditions'] == ['nao_voltou']
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('platform,returns,responds', [
    ('PS5', True, True), ('PS5', True, False), ('PS4', True, True), ('PS4', False, True),
])
def test_control_crops_saved_only_on_failure_for_ps4_and_ps5(monkeypatch, control_logs, platform, returns, responds):
    runtime, state = setup(monkeypatch, returns=returns, responds=responds)
    settling_clock(monkeypatch)
    runtime._target.platform = platform
    if platform == 'PS4':
        # A tela sintética é a do PS5; no recorte do PS4 as medidas são fornecidas.
        from consoleagent import media
        cycle = [15.76, 0.08 if returns else 5.0]
        measurements = iter([0.04, *cycle, *cycle])
        monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    passed = returns and responds
    assert result['ok'] is passed
    if passed:
        assert not control_logs.exists()
    else:
        folders = list(control_logs.iterdir())
        assert len(folders) == 1
        assert {'antes.png', 'depois.png', 'volta.png', 'info.json'} <= {p.name for p in folders[0].iterdir()}


@pytest.mark.parametrize('stage', ['mkdir', 'png', 'json'])
def test_control_crop_disk_errors_do_not_change_result(monkeypatch, control_logs, stage):
    runtime, state = setup(monkeypatch, returns=False)
    settling_clock(monkeypatch)
    attempts = []
    def disk_error(*args, **kwargs):
        attempts.append(stage)
        raise OSError('disco indisponivel')
    if stage == 'mkdir':
        monkeypatch.setattr(Path, 'mkdir', disk_error)
    elif stage == 'png':
        monkeypatch.setattr(Image.Image, 'save', disk_error)
    else:
        monkeypatch.setattr(Path, 'write_text', disk_error)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert 'novamente' in result['message'].lower()
    assert result['data']['samples'][0]['return_recaptures'] == 6
    assert attempts == [stage]
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left', 'dpad_left']


def test_ps5_passively_waits_for_return_to_settle(monkeypatch):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    measurements = bench(0.25, 16.89, 4.38, 2.5)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert [s['return_motion'] for s in result['data']['samples']] == [2.5]
    assert [s['return_recaptures'] for s in result['data']['samples']] == [1]
    assert clock.sleeps.count(0.5) == 1
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


def test_ps5_settling_ignores_sleep_in_unrelated_thread(monkeypatch):
    runtime, state = setup(monkeypatch)
    settling_clock(monkeypatch)
    original_frame = runtime.link.frame
    def frame():
        if state.tick == 7:
            worker = threading.Thread(target=lambda: time.sleep(0.5))
            worker.start()
            worker.join()
        return original_frame()
    runtime.link.frame = frame
    measurements = bench(0.25, 16.89, *[4.38] * 7)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['samples'][0]['return_recaptures'] == 6
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


def test_ps5_unsettled_return_stops_after_three_seconds(monkeypatch):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    measurements = bench(0.25, 16.89, *[4.38] * 7)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    sample = result['data']['samples'][0]
    assert sample['return_motion'] == 4.38
    assert sample['return_recaptures'] == 6
    assert sum(clock.sleeps[5:]) == pytest.approx(3.0)
    assert state.tick == 13
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


def test_ps5_return_deadline_includes_recapture_processing(monkeypatch):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    original_frame = runtime.link.frame
    def frame():
        if state.tick >= 7:
            clock.now += 1.0
        return original_frame()
    runtime.link.frame = frame
    measurements = bench(0.25, 16.89, *[4.38] * 7)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['samples'][0]['return_recaptures'] == 2
    assert clock.now == pytest.approx(7.5)  # 4.5 s originais + prazo de 3 s.
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('failure', ['exception', 'not_ok', 'no_image'])
def test_ps5_invalid_recapture_is_inconclusive(monkeypatch, failure):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    original_frame = runtime.link.frame
    def frame():
        if state.tick == 7:
            if failure == 'exception':
                raise RuntimeError('capture unavailable')
            return Frame(failure != 'not_ok', 'invalid', image=home() if failure == 'not_ok' else None)
        return original_frame()
    runtime.link.frame = frame
    measurements = bench(0.25, 16.89, 4.38)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert result['data']['samples'][0]['return_recaptures'] == 1
    assert result['data']['samples'][0]['return_motion'] == (4.38 if failure == 'exception' else None)
    assert clock.sleeps.count(0.5) == 1
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('returned,approved', [(3.77, True), (3.78, False)])
def test_ps4_uses_25_percent_return_limit_with_edges(monkeypatch, returned, approved):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    runtime._target.platform = 'PS4'
    measurements = iter([0.02, 15.1, returned, 15.1, returned])
    motion_calls = []
    def fake_motion(*args, **kwargs):
        motion_calls.append(kwargs)
        return next(measurements)
    monkeypatch.setattr(media, 'motion', fake_motion)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'] is approved, result
    assert result['data']['control_result'] == ('passed' if approved else 'inconclusive')
    assert state.calls == ['dpad_right', 'dpad_left'] * (2 if approved else 1)
    assert len(result['data']['samples']) == (2 if approved else 1)
    if approved:
        assert 'duas repetições' in result['message']
    assert all(c == {'edges': True} or c == {'edges': True, 'light_text': False} for c in motion_calls)
    assert 0.5 not in clock.sleeps
    assert all('return_recaptures' not in sample for sample in result['data']['samples'])


def test_ps5_approves_regardless_of_screen_text(monkeypatch):
    runtime, state = setup(monkeypatch)
    runtime._screen_text = lambda image: ['Cena de jogo']
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('button,back', [('dpad_left', 'dpad_right'), ('dpad_right', 'dpad_left')])
@pytest.mark.parametrize('options', [dict(responds=False), dict(returns=False), dict(failure=True)])
def test_ps5_requires_proven_movement_and_return(monkeypatch, options, button, back):
    runtime, state = setup(monkeypatch, button=button, **options)
    result = server._test_controls(AgentConfig('', '', '', control_test_button=button), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert state.calls == {'responds': [button, back, back, button],  # sem efeito: cada aperto é desfeito
                            'returns': [button, button, back, back],
                            'failure': [button, back]}[next(iter(options))]


def test_ps4_focus_region_unchanged(monkeypatch):
    sizes = []
    monkeypatch.setattr(vision, 'read_text', lambda image: sizes.append(image.size) or ['Novidades'])
    assert ConsoleRuntime._focused_name(NS(_target=NS(platform='PS4')), home()) == 'Novidades'
    assert sizes == [(832, 94)]


def test_ps5_pixel_motion_without_changed_name_approves(monkeypatch):
    runtime, state = setup(monkeypatch)
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Boas-vindas'])
    runtime._screen_text = lambda image: ['Jogos', 'Mídia', 'Boas-vindas']
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert result['data']['samples'][0]['button_motion'] > 0.5
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('platform', ['PS3', 'PS4'])
def test_request_cannot_override_connected_platform(monkeypatch, platform):
    runtime, state = setup(monkeypatch)
    result = server._test_controls(AgentConfig('', '', ''), runtime, NS(platform=platform))
    assert not result['ok']
    assert state.calls == []


def test_ps5_ocr_failure_does_not_block_control(monkeypatch):
    runtime, state = setup(monkeypatch)
    def unavailable(image):
        raise vision.VisionUnavailable('sem OCR')
    monkeypatch.setattr(vision, 'read_text', unavailable)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


def test_ps5_non_reversible_button_never_receives_input(monkeypatch):
    runtime, state = setup(monkeypatch)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='cross'), runtime)
    assert not result['ok']
    assert state.calls == []


@pytest.mark.parametrize('size', [(640, 360), (1920, 1080)])
def test_ps5_signature_scales_with_video(monkeypatch, size):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_home_screen(home().resize(size), 'Boas-vindas', ['Boas-vindas'])


@pytest.mark.parametrize('box', [(100, 75, 240, 160), (240, 75, 850, 160)])
def test_ps5_needs_selection_outline_and_tile_row(monkeypatch, box):
    image = home()
    ImageDraw.Draw(image).rectangle(box, fill=0)
    monkeypatch.setattr(vision, 'read_text', ocr)
    assert not vision.ps5_home_screen(image, 'Boas-vindas', ocr(image))


def test_failed_idle_capture_saves_evidence_and_metrics(monkeypatch, control_logs, caplog):
    runtime, state = setup(monkeypatch)
    frames = []
    original_frame = runtime.link.frame
    def frame():
        capture = original_frame()
        if len(frames) == 1:
            return Frame(False, 'sem captura', image=None)
        frames.append(capture.image.copy())
        return capture
    runtime.link.frame = frame
    with caplog.at_level('WARNING', logger='consoleagent'):
        result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert 'não foi possível capturar a imagem de repouso' in result['message']
    assert result['data']['control_result'] == 'inconclusive'
    assert result['data']['idle_motion'] is None
    assert state.calls == []
    folders = list(control_logs.iterdir())
    assert len(folders) == 1
    folder = folders[0]
    assert re.fullmatch(r'control-\d{8}-\d{6}', folder.name)
    assert {p.name for p in folder.iterdir()} == {'antes.png', 'info.json'}
    box = tuple(int(value * (1280, 720)[i % 2]) for i, value in enumerate(vision.PS5_CONTROL_REGION))
    expected = frames[0].crop(box)
    with Image.open(folder / 'antes.png') as saved:
        assert saved.size == expected.size
        assert saved.tobytes() == expected.tobytes()
    info = json.loads((folder / 'info.json').read_text(encoding='utf-8'))
    assert info['noise'] is None
    assert info['changed'] is None
    assert info['returned'] is None
    assert info['failed_conditions'] == ['captura']
    assert info['region'] == list(vision.PS5_CONTROL_REGION)
    assert any('inconclusivo antes do comando' in rec.message for rec in caplog.records)


@pytest.mark.parametrize('lines', [
    ['Pressione o botão PS', 'para assumir o controle.'],
    ['Quem está usando este controle?', 'Pressione o botão PS para usar este controle.'],
    ['Press the PS button to use this controller.'],
])
def test_ps5_ps_button_prompt_before_commands_is_inconclusive(monkeypatch, lines):
    runtime, state = setup(monkeypatch)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: 15.0)
    monkeypatch.setattr(vision, 'read_text', lambda image: lines)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['state'] == 'streaming'
    assert result['data']['control_result'] == 'inconclusive'
    assert 'botão PS' in result['message']
    assert state.calls == []


@pytest.mark.parametrize('prompt_at', ['after', 'restored'])
def test_ps5_ps_button_prompt_after_commands_is_inconclusive(monkeypatch, prompt_at):
    runtime, state = setup(monkeypatch)
    measurements = bench(0.02, 15.1, 0.0)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    calls = {'n': 0}

    def read(image):
        calls['n'] += 1
        target_call = 2 if prompt_at == 'after' else 4
        if calls['n'] == target_call:
            return ['Pressione o botão PS para usar este controle.']
        return ['Jogos', 'Mídia', 'Boas-vindas']

    monkeypatch.setattr(vision, 'read_text', read)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['state'] == 'streaming'
    assert result['data']['control_result'] == 'inconclusive'
    assert 'botão PS' in result['message']
    assert state.calls == (['dpad_right', 'dpad_left'] if prompt_at == 'after'
                           else ['dpad_right', 'dpad_right', 'dpad_left'])


def test_ps5_ocr_unexpected_error_keeps_current_behavior(monkeypatch):
    runtime, state = setup(monkeypatch)
    monkeypatch.setattr(vision, 'read_text', lambda image: (_ for _ in ()).throw(RuntimeError('falha OCR')))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_right', 'dpad_left']


@pytest.mark.parametrize('stage', ['mkdir', 'png', 'json'])
def test_failed_idle_disk_errors_do_not_change_result(monkeypatch, control_logs, stage):
    runtime, state = setup(monkeypatch)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: None)
    attempts = []
    def disk_error(*args, **kwargs):
        attempts.append(stage)
        raise OSError('disco indisponivel')
    if stage == 'mkdir':
        monkeypatch.setattr(Path, 'mkdir', disk_error)
    elif stage == 'png':
        monkeypatch.setattr(Image.Image, 'save', disk_error)
    else:
        monkeypatch.setattr(Path, 'write_text', disk_error)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert 'tela está escura' in result['message']
    assert result['data']['idle_motion'] is None
    assert attempts == [stage]
    assert state.calls == []


def row(monkeypatch, start, *, size=6, lost=(), titles=None, fail_reads=(), lag_reads=()):
    """Fileira de títulos com pontas; ``lost`` são os apertos (1, 2, ...) que não chegam."""
    state = NS(index=start, previous=start, calls=[], reads=0)
    titles = titles or ['PlayStation Store', 'Boas-vindas', 'Jogo A', 'Jogo B', 'Galeria de midia',
                        'Biblioteca de jogos']

    def frame():
        state.reads += 1
        if state.reads in fail_reads:
            return Frame(False, 'sem captura')
        image = Image.new('L', (1280, 720), 20)
        shown = state.previous if state.reads in lag_reads else state.index
        ImageDraw.Draw(image).text((240, 170), titles[shown], fill=255)
        return Frame(True, 'simulado', image=image)

    def press(button, duration):
        state.calls.append(button)
        state.previous = state.index
        if len(state.calls) not in lost:
            step = -1 if button == 'dpad_left' else 1
            state.index = max(0, min(size - 1, state.index + step))

    runtime = NS(streaming=True, session_id=None, _target=NS(platform='PS5'), link=NS(frame=frame),
                 ensure_pad=lambda: NS(press=press))
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos'])
    settling_clock(monkeypatch)
    monkeypatch.setattr(server, 'time', NS(sleep=lambda _: None, monotonic=time.monotonic))
    return runtime, state


LEFT, RIGHT = 'dpad_left', 'dpad_right'


@pytest.mark.parametrize('start,calls', [
    (5, [LEFT, LEFT, RIGHT, RIGHT]),        # Biblioteca de jogos: anda dois e volta dois
    (1, [LEFT, LEFT, RIGHT]),               # um passo até a ponta: volta só um
    (0, [LEFT, RIGHT, LEFT, RIGHT, RIGHT, LEFT, LEFT]),  # na ponta: mede para o outro lado
])
def test_ps5_two_presses_always_end_on_initial_item(monkeypatch, start, calls):
    runtime, state = row(monkeypatch, start)
    result = server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert result['ok'], result
    assert state.calls == calls
    assert state.index == start


def test_ps5_lost_commands_never_approve(monkeypatch):
    runtime, state = row(monkeypatch, 5, lost=range(1, 9))
    result = server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert not result['ok']
    assert state.calls == [LEFT, RIGHT, RIGHT, LEFT]
    assert 'mudança suficiente' in result['message']
    assert 'Biblioteca de jogos' in result['message']


def recorded(name):
    """Recorte real de 30/12 colado de volta na posição medida do quadro 1280x720."""
    image = Image.new('L', (1280, 720))
    with Image.open(FIXTURES / 'controls_20261230' / f'{name}.png') as crop:
        image.paste(crop.convert('L'), (230, 160))
    return Frame(True, 'recorte real', image=image)


def title_motion(first, second):
    return media.motion(recorded(first), recorded(second), vision.PS5_CONTROL_REGION,
                        light_text=True, strokes=True)


def test_real_animated_background_passes_change_and_return():
    changed = title_motion('boas_vindas_antes', 'boas_vindas_depois')
    returned = title_motion('boas_vindas_antes', 'boas_vindas_volta')
    assert changed > 3.5
    assert returned <= changed * server.CONTROL_RETURN_MAX_RATIO


def test_real_screens_without_title_never_count_as_movement():
    assert title_motion('tela_escura_antes', 'tela_escura_depois') is None
    assert title_motion('sem_titulo_antes', 'sem_titulo_depois') < server.PS5_CONTROL_CHANGE_FLOOR


def test_real_dark_screen_gets_dark_screen_message_without_input(monkeypatch):
    runtime, state = row(monkeypatch, 5)
    runtime.link.frame = lambda: recorded('tela_escura_antes')
    result = server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert not result['ok']
    assert 'tela está escura' in result['message']
    assert state.calls == []


# Leituras da fileira: 1 antes, 2 repouso, 3 depois do 1º aperto, 4 depois do 2º.
SAME_AB = ['PlayStation Store', 'Boas-vindas', 'Jogo A', 'FIFA', 'FIFA', 'Biblioteca de jogos']


@pytest.mark.parametrize('start,titles', [
    (5, ['PlayStation Store', 'Boas-vindas', 'Jogo A', 'FIFA', 'FIFA', 'Biblioteca de jogos']),  # 2º aperto
    (4, SAME_AB),                                                                                # 1º aperto
])
def test_ps5_undetected_move_is_undone(monkeypatch, start, titles):
    runtime, state = row(monkeypatch, start, titles=titles)
    server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert state.index == start, state.calls


@pytest.mark.parametrize('start,read', [(0, 3), (5, 3), (1, 4), (5, 4)])
def test_ps5_capture_failure_keeps_initial_item(monkeypatch, start, read):
    runtime, state = row(monkeypatch, start, fail_reads={read})
    result = server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert not result['ok']
    assert state.index == start, state.calls


@pytest.mark.parametrize('start', [0, 1, 5])
def test_ps5_one_late_frame_keeps_initial_item(monkeypatch, start):
    runtime, state = row(monkeypatch, start, lag_reads={3})
    result = server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert result['ok'], result
    assert state.index == start, state.calls


def test_ps5_time_budget_stops_new_presses_but_returns(monkeypatch):
    runtime, state = row(monkeypatch, 5)
    clock = NS(now=0.0)
    monkeypatch.setattr(server, 'time', NS(sleep=lambda s: None, monotonic=lambda: clock.now))
    ensure = runtime.ensure_pad().press

    def slow(button, duration):
        clock.now += server.CONTROL_TEST_MOVE_BUDGET_SECONDS
        ensure(button, duration)

    runtime.ensure_pad = lambda: NS(press=slow)
    server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert state.calls == [LEFT, RIGHT]
    assert state.index == 5


def test_real_art_without_title_still_receives_commands_but_never_approves(monkeypatch):
    """Limite conhecido (rodada 21:21): a arte passa do mínimo de pixels da máscara."""
    runtime, state = row(monkeypatch, 5)
    runtime.link.frame = lambda: recorded('sem_titulo_antes')
    result = server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert not result['ok']
    assert state.calls == [LEFT, RIGHT, RIGHT, LEFT]
    assert 'mudança suficiente' in result['message']


def test_ps5_bright_background_hides_title_and_sends_nothing(monkeypatch):
    """Limite conhecido: fundo muito claro apaga o título; falso reprovado, nunca falso aprovado."""
    runtime, state = row(monkeypatch, 5)
    image = Image.new('L', (1280, 720), 230)
    ImageDraw.Draw(image).text((240, 170), 'Biblioteca de jogos', fill=255)
    runtime.link.frame = lambda: Frame(True, 'fundo claro', image=image)
    result = server._test_controls(AgentConfig('', '', '', control_test_button=LEFT), runtime)
    assert not result['ok']
    assert 'clara demais' in result['message']
    assert state.calls == []
