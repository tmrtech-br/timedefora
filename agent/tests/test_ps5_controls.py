"""MEL-0051: capturas recortadas e comandos simulados; nunca conecta ao console."""
from pathlib import Path
import json
import re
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
    if image.height < 60:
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
    assert boxes == [(600, 40)]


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
        if image.height < 60:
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
    monkeypatch.setattr(server.time, 'sleep', lambda _: None)
    return runtime, state


@pytest.mark.parametrize('button,back', [('dpad_left', 'dpad_right'), ('dpad_right', 'dpad_left')])
def test_ps5_approves_one_cycle_with_noisy_destination_ocr(monkeypatch, button, back):
    runtime, state = setup(monkeypatch, button=button)
    original_focus = vision.focused_name
    def focus(image, platform):
        if state.selected:
            # A segunda ida teria outro OCR do mesmo destino (BUG-0061).
            return 'siege i vati ad' if len(state.calls) == 1 else 'siege lu vati ad'
        return original_focus(image, platform)
    monkeypatch.setattr(vision, 'focused_name', focus)
    runtime._screen_text = lambda image: ['Jogos', 'Mídia', focus(image, 'PS5')]
    result = server._test_controls(AgentConfig('', '', '', control_test_button=button), runtime)
    assert result['ok'], result
    assert state.calls == [button, back]
    assert not state.selected
    assert result['data']['observed_profile'] is None
    assert result['data']['button'] == button
    assert len(result['data']['samples']) == 1
    assert result['data']['samples'][0]['focus_after'] == 'siege i vati ad'
    assert 'duas repetições' not in result['message']


def test_real_idle_tile_animation_does_not_block_focus_proof(monkeypatch):
    runtime, state = setup(monkeypatch, real_idle=True)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert state.calls == ['dpad_right', 'dpad_left']


@pytest.mark.parametrize('returned', [1.22, 0.97, 0.95, 0.94, 2.5])
def test_ps5_accepts_small_return_residue_from_bench(monkeypatch, returned):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    measurements = iter([0.02, 15.1, returned])
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert result['data']['control_result'] == 'passed'
    assert state.calls == ['dpad_right', 'dpad_left']


@pytest.mark.parametrize('changed,returned,returns', [
    (15.1, 15.0, False),  # Another icon, even with substantial movement.
    (15.1, 15.0, True),   # Matching OCR cannot excuse a large residue.
    (15.1, 2.51, True),   # Absolute limit.
    (4.0, 1.0, True),     # Small absolute residue, too large relative to movement.
    (15.1, 0.94, False),  # Small residue cannot excuse a different name.
])
def test_ps5_rejects_unproven_return_residue(monkeypatch, changed, returned, returns):
    from consoleagent import media
    runtime, state = setup(monkeypatch, returns=returns)
    measurements = chain([0.02, changed], repeat(returned))
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert result['data']['samples'][0]['return_motion'] == returned
    assert state.calls == ['dpad_right', 'dpad_left']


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
        if state.tick >= 4 and not state.selected:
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
    assert sample['return_motion_method'] == 'light_text_gt_170'
    assert state.calls == ['dpad_right', 'dpad_left']
    assert sample['return_recaptures'] == (6 if different_title else 0)
    assert measurements[:2] == [{'edges': True}, {'edges': True}]
    assert measurements[2] == {'edges': False, 'light_text': True}
    if different_title:
        assert measurements[3:] == [{'light_text': True}] * 6
    else:
        assert measurements[3:] == []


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
    assert result['data']['samples'][0]['return_motion'] is None
    assert state.calls == ['dpad_right', 'dpad_left']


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


@pytest.mark.parametrize('failed', ['residuo', 'foco', 'menu'])
@pytest.mark.parametrize('size', [(1280, 720), (1920, 1080)])
def test_failed_ps5_return_saves_only_measured_crops(monkeypatch, control_logs, failed, size):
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
    # OCR de cada captura, independente do estado atual do controle.
    def focus(image, platform):
        index = next(i for i, captured in enumerate(captures) if captured is image)
        return 'Store' if index == 2 or (failed == 'foco' and index >= 3) else 'Boas-vindas'
    captures = []
    def tracked_frame():
        capture = frame()
        captures.append(capture.image)
        return capture
    runtime.link.frame = tracked_frame
    monkeypatch.setattr(vision, 'focused_name', focus)
    monkeypatch.setattr(vision, 'ps5_home_screen', lambda image, *args:
                        not (failed == 'menu' and any(image is item for item in captures[3:])))
    measurements = chain([0.0, 16.89], repeat(4.38 if failed == 'residuo' else 0.0))
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['samples'][0]['return_recaptures'] == 6
    folders = list(control_logs.iterdir())
    assert len(folders) == 1
    folder = folders[0]
    assert re.fullmatch(r'control-\d{8}-\d{6}', folder.name)
    assert {p.name for p in folder.iterdir()} == {'antes.png', 'depois.png', 'volta.png', 'info.json'}
    box = tuple(int(value * size[i % 2]) for i, value in enumerate(vision.PS5_CONTROL_REGION))
    for filename, image in [('antes.png', frames[1]), ('depois.png', frames[2]), ('volta.png', frames[-1])]:
        expected = image.crop(box)
        with Image.open(folder / filename) as saved:
            assert saved.size == expected.size
            assert saved.tobytes() == expected.tobytes()
    info = json.loads((folder / 'info.json').read_text(encoding='utf-8'))
    assert info['idle'] == 0.0
    assert info['changed'] == 16.89
    assert info['returned'] == (4.38 if failed == 'residuo' else 0.0)
    assert info['return_motion_method'] == 'light_text_gt_170'
    assert info['focus'] == {'idle': 'boas vindas', 'changed': 'store',
                             'returned': 'store' if failed == 'foco' else 'boas vindas'}
    assert info['failed_conditions'] == [failed]
    assert state.calls == ['dpad_right', 'dpad_left']


@pytest.mark.parametrize('platform,returns,responds', [
    ('PS5', True, True), ('PS5', True, False), ('PS4', True, True), ('PS4', False, True),
])
def test_control_crops_not_saved_without_failed_ps5_return(monkeypatch, control_logs, platform, returns, responds):
    runtime, state = setup(monkeypatch, returns=returns, responds=responds)
    settling_clock(monkeypatch)
    runtime._target.platform = platform
    monkeypatch.setattr(vision, 'ps4_home_screen', lambda *args: True)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'] is (returns and responds)
    assert not control_logs.exists()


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
    assert 'deslocamento repet' in result['message']
    assert result['data']['samples'][0]['return_recaptures'] == 6
    assert attempts == [stage]
    assert state.calls == ['dpad_right', 'dpad_left']


@pytest.mark.parametrize('unsettled', ['residue', 'focus', 'menu'])
def test_ps5_passively_waits_for_return_to_settle(monkeypatch, unsettled):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    measurements = iter([0.25, 16.89, 2.77 if unsettled == 'residue' else 2.5,
                         2.5])
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    original_focus, original_home = vision.focused_name, vision.ps5_home_screen
    monkeypatch.setattr(vision, 'focused_name', lambda image, platform:
                        'PlayStation Store' if unsettled == 'focus' and state.tick == 4
                        else original_focus(image, platform))
    monkeypatch.setattr(vision, 'ps5_home_screen', lambda *args:
                        False if unsettled == 'menu' and state.tick == 4 else original_home(*args))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'], result
    assert [s['return_motion'] for s in result['data']['samples']] == [2.5]
    assert [s['return_recaptures'] for s in result['data']['samples']] == [1]
    assert clock.sleeps.count(0.5) == 1
    assert state.calls == ['dpad_right', 'dpad_left']


def test_ps5_unsettled_return_stops_after_three_seconds(monkeypatch):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    measurements = chain([0.25, 16.89], repeat(2.77))
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    sample = result['data']['samples'][0]
    assert sample['return_motion'] == 2.77
    assert sample['return_recaptures'] == 6
    assert sum(clock.sleeps[3:]) == pytest.approx(3.0)
    assert state.tick == 10
    assert state.calls == ['dpad_right', 'dpad_left']


def test_ps5_return_deadline_includes_recapture_processing(monkeypatch):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    original_frame = runtime.link.frame
    def frame():
        if state.tick >= 4:
            clock.now += 1.0
        return original_frame()
    runtime.link.frame = frame
    measurements = chain([0.25, 16.89], repeat(2.77))
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['samples'][0]['return_recaptures'] == 2
    assert clock.now == pytest.approx(5.7)  # 2.7 s originais + prazo de 3 s.
    assert state.calls == ['dpad_right', 'dpad_left']


@pytest.mark.parametrize('failure', ['exception', 'not_ok', 'no_image'])
def test_ps5_invalid_recapture_is_inconclusive(monkeypatch, failure):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    original_frame = runtime.link.frame
    def frame():
        if state.tick == 4:
            if failure == 'exception':
                raise RuntimeError('capture unavailable')
            return Frame(failure != 'not_ok', 'invalid', image=home() if failure == 'not_ok' else None)
        return original_frame()
    runtime.link.frame = frame
    measurements = iter([0.25, 16.89, 2.77])
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert result['data']['samples'][0]['return_recaptures'] == 1
    assert result['data']['samples'][0]['return_motion'] == (2.77 if failure == 'exception' else None)
    assert clock.sleeps.count(0.5) == 1
    assert state.calls == ['dpad_right', 'dpad_left']


@pytest.mark.parametrize('returned,approved', [(0.5, True), (0.51, False), (0.94, False)])
def test_ps4_keeps_strict_return_residue_limit(monkeypatch, returned, approved):
    from consoleagent import media
    runtime, state = setup(monkeypatch)
    clock = settling_clock(monkeypatch)
    runtime._target.platform = 'PS4'
    runtime._focused_name = lambda image: 'PlayStation Store' if state.selected else 'Boas-vindas'
    monkeypatch.setattr(vision, 'ps4_home_screen', lambda *args: True)
    measurements = iter([0.02, 15.1, returned, 15.1, returned])
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: next(measurements))
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert result['ok'] is approved, result
    assert result['data']['control_result'] == ('passed' if approved else 'inconclusive')
    assert state.calls == ['dpad_right', 'dpad_left'] * (2 if approved else 1)
    assert len(result['data']['samples']) == (2 if approved else 1)
    if approved:
        assert 'duas repetições' in result['message']
    assert 0.5 not in clock.sleeps
    assert all('return_recaptures' not in sample for sample in result['data']['samples'])


@pytest.mark.parametrize('kind', ['game', 'no_row', 'no_tabs', 'Configurações', 'Aviso',
                                  'Selecionar usuário', 'Centro de controle'])
def test_unknown_ps5_screen_never_receives_input(monkeypatch, kind):
    runtime, state = setup(monkeypatch, kind=kind)
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert state.calls == []


@pytest.mark.parametrize('button,back', [('dpad_left', 'dpad_right'), ('dpad_right', 'dpad_left')])
@pytest.mark.parametrize('options', [dict(responds=False), dict(returns=False), dict(failure=True)])
def test_ps5_requires_proven_movement_and_return(monkeypatch, options, button, back):
    runtime, state = setup(monkeypatch, button=button, **options)
    result = server._test_controls(AgentConfig('', '', '', control_test_button=button), runtime)
    assert not result['ok']
    assert result['data']['control_result'] == 'inconclusive'
    assert state.calls == [button, back]


def test_ps4_focus_region_unchanged(monkeypatch):
    sizes = []
    monkeypatch.setattr(vision, 'read_text', lambda image: sizes.append(image.size) or ['Novidades'])
    assert ConsoleRuntime._focused_name(NS(_target=NS(platform='PS4')), home()) == 'Novidades'
    assert sizes == [(832, 94)]


def test_ps5_pixel_motion_without_changed_name_never_approves(monkeypatch):
    runtime, state = setup(monkeypatch)
    original = vision.read_text
    monkeypatch.setattr(vision, 'read_text', lambda image:
                        ['Boas-vindas'] if image.size == (600, 40) else original(image))
    runtime._screen_text = lambda image: ['Jogos', 'Mídia', 'Boas-vindas']
    result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert result['data']['samples'][0]['button_motion'] > 0.5
    assert state.calls == ['dpad_right', 'dpad_left']


@pytest.mark.parametrize('platform', ['PS3', 'PS4'])
def test_request_cannot_override_connected_platform(monkeypatch, platform):
    runtime, state = setup(monkeypatch)
    result = server._test_controls(AgentConfig('', '', ''), runtime, NS(platform=platform))
    assert not result['ok']
    assert state.calls == []


def test_ps5_ocr_failure_never_receives_input(monkeypatch):
    runtime, state = setup(monkeypatch)
    def unavailable(image):
        raise vision.VisionUnavailable('sem OCR')
    monkeypatch.setattr(vision, 'read_text', unavailable)
    result = server._test_controls(AgentConfig('', '', ''), runtime)
    assert not result['ok']
    assert state.calls == []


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


@pytest.mark.parametrize('failed', ['captura', 'ruido', 'foco', 'menu'])
def test_failed_idle_saves_evidence_and_metrics(monkeypatch, control_logs, caplog, failed):
    runtime, state = setup(monkeypatch)
    frames = []
    original_frame = runtime.link.frame
    def frame():
        capture = original_frame()
        if failed == 'captura' and len(frames) == 1:
            return Frame(False, 'sem captura', image=None)
        frames.append(capture.image.copy())
        return capture
    runtime.link.frame = frame
    captures = []
    def tracked_frame():
        capture = frame()
        captures.append(capture.image)
        return capture
    runtime.link.frame = tracked_frame
    monkeypatch.setattr(vision, 'focused_name', lambda image, platform:
                        'Store' if failed == 'foco' and len(captures) > 1 and image is captures[1] else 'Boas-vindas')
    monkeypatch.setattr(vision, 'ps5_home_screen', lambda image, *args:
                        not (failed == 'menu' and len(captures) > 1 and image is captures[1]))
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs:
                        None if failed == 'captura' else (0.75 if failed == 'ruido' else 0.1))
    with caplog.at_level('WARNING', logger='consoleagent'):
        result = server._test_controls(AgentConfig('', '', '', control_test_button='dpad_right'), runtime)
    assert not result['ok']
    assert 'a região da seleção não está estável em repouso' in result['message']
    assert result['data']['control_result'] == 'inconclusive'
    expected_failed = ['captura', 'ruido'] if failed == 'captura' else [failed]
    expected_noise = None if failed == 'captura' else (0.75 if failed == 'ruido' else 0.1)
    assert result['data']['idle_motion'] == expected_noise
    assert result['data']['idle_failed_conditions'] == expected_failed
    assert state.calls == []
    folders = list(control_logs.iterdir())
    assert len(folders) == 1
    folder = folders[0]
    assert re.fullmatch(r'control-\d{8}-\d{6}', folder.name)
    expected_files = {'antes.png', 'info.json'} if failed == 'captura' else {'antes.png', 'repouso.png', 'info.json'}
    assert {p.name for p in folder.iterdir()} == expected_files
    box = tuple(int(value * (1280, 720)[i % 2]) for i, value in enumerate(vision.PS5_CONTROL_REGION))
    expected_crops = [('antes.png', frames[0])] if failed == 'captura' else [('antes.png', frames[0]), ('repouso.png', frames[1])]
    for filename, image in expected_crops:
        expected = image.crop(box)
        with Image.open(folder / filename) as saved:
            assert saved.size == expected.size
            assert saved.tobytes() == expected.tobytes()
    info = json.loads((folder / 'info.json').read_text(encoding='utf-8'))
    assert info['idle'] == expected_noise
    assert info['idle_ok'] is (failed != 'captura')
    assert info['focus'] == {'before': 'boas vindas',
                             'idle': '' if failed == 'captura' else ('store' if failed == 'foco' else 'boas vindas')}
    assert info['failed_conditions'] == expected_failed
    assert info['region'] == list(vision.PS5_CONTROL_REGION)
    assert any('inconclusivo em repouso' in rec.message for rec in caplog.records)


@pytest.mark.parametrize('stage', ['mkdir', 'png', 'json'])
def test_failed_idle_disk_errors_do_not_change_result(monkeypatch, control_logs, stage):
    runtime, state = setup(monkeypatch)
    monkeypatch.setattr(media, 'motion', lambda *args, **kwargs: 0.75)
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
    assert 'a região da seleção não está estável em repouso' in result['message']
    assert result['data']['idle_motion'] == 0.75
    assert result['data']['idle_failed_conditions'] == ['ruido']
    assert attempts == [stage]
    assert state.calls == []
