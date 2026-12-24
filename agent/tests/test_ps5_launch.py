"""BUG-0059: cenas e referência sintéticas em memória, sem capturas de console."""
from types import SimpleNamespace as NS

import pytest
from PIL import Image, ImageDraw

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.standard_flow import FlowError, open_game

def control_bar():
    """Símbolos geométricos próprios; nenhuma imagem ou arte externa."""
    image = Image.new('L', (570, 50), 16)
    draw = ImageDraw.Draw(image)
    for i, x in enumerate(range(0, 570, 75)):
        draw.rectangle((x + 8, 12, x + 30, 34), outline=220, width=2)
        draw.line((x + 10, 15 + i, x + 28, 31 - i), fill=220, width=3)
        draw.rectangle((x + 12 + i, 7, x + 14 + i, 10), fill=160)
    return image


@pytest.fixture(autouse=True)
def synthetic_control_reference(monkeypatch):
    # Exercita correlação/posições com uma referência também sintética.
    # O asset de produção aprovado permanece intacto e não é copiado para cenas.
    original = Image.open
    def open_image(path, *args, **kwargs):
        if str(path).replace('\\', '/').endswith('/consoleagent/assets/ps5_control_icons.png'):
            return control_bar()
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Image, 'open', open_image)


def capture(index):
    image = Image.new('L', (1280, 720), index % 8)
    draw = ImageDraw.Draw(image)
    draw.text((45, 25), 'Jogos    Midia', fill=230)
    draw.rectangle((111, 80, 230, 200), outline=240, width=3)
    for i, x in enumerate((240, 316, 392, 468, 544, 620, 696)):
        draw.rectangle((x, 88, x + 65, 153), fill=40 + index + i)
        # Textura geométrica sem capas ou logos; varia entre os 22 cenários.
        for offset in range(0, 60, 8):
            draw.line((x + offset, 90, x + offset, 150), fill=200 - i * 5, width=3)
    draw.text((240, 175), 'Item selecionado', fill=240)
    if index <= 7 or 15 <= index <= 21:
        image.paste(control_bar(), (250, 655))
    return image


@pytest.mark.parametrize('index', range(1, 23))
def test_synthetic_screen_classification(monkeypatch, index):
    focus = 'Boas-vindas' if index <= 8 else 'PlayStation Store' if index == 9 else 'PlayStation Plus'
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    expected = 'control' if index <= 7 or 15 <= index <= 21 else 'home'
    assert vision.ps5_screen(capture(index), focus, [focus]) == expected


class PS5:
    available = True

    def __init__(self, kind='home', row=None, focus=2):
        self.kind, self.focus = kind, focus
        self.row = row or ['PlayStation Plus', 'PlayStation Store', 'Boas-vindas', 'Gran Turismo@ 7', 'ASTRO BOT']
        self.calls, self.cross_names = [], []
        self.running, self.now = '', 0
        self.stuck = False
        self.opened_id = 'PPSA01317'

    def image(self):
        if self.kind in ('unknown', 'game', 'dialog'):
            return Image.new('L', (1280, 720))
        return capture(1 if self.kind == 'control' else 8)

    def name(self):
        return self.row[self.focus]

    def ocr(self, image):
        if image.size == (220, 40):
            return ['Jogos', 'Mídia']
        if image.size in ((600, 40), (1200, 80)):
            return [self.name()]
        if self.kind == 'dialog':
            return ['O aplicativo será fechado', 'Confirmar', self.name()]
        return ['Jogos', 'Mídia', self.name()] if self.kind in ('home', 'control') else []

    def press(self, button, hold):
        self.calls.append(button)
        if button == 'ps':
            self.kind = 'home' if self.kind == 'control' else 'control'
        elif button == 'circle' and self.kind == 'control':
            self.kind = 'home'
        elif self.kind == 'home':
            if button == 'dpad_left' and not self.stuck:
                self.focus = max(0, self.focus - 1)
            elif button == 'dpad_right' and not self.stuck:
                self.focus = min(len(self.row) - 1, self.focus + 1)
            elif button == 'cross':
                self.cross_names.append(self.name())
                self.running, self.kind = self.opened_id, 'game'

    def sleep(self, seconds):
        self.now += seconds

    def read(self):
        return Presence(True, self.running, 'Gran Turismo 7' if self.running else '', 'psn')


def run(monkeypatch, ps5, **kwargs):
    monkeypatch.setattr(vision, 'read_text', ps5.ocr)
    title = kwargs.pop('target', 'Gran Turismo 7')
    return open_game(ps5, ps5, lambda: True, '' if kwargs.get('detect') else 'PPSA01317',
                     platform='PS5', screen=ps5.image, read_name=lambda: ps5.name(),
                     read_screen=lambda: ps5.ocr(ps5.image()), title_name=title,
                     expected_name=title, sleep=ps5.sleep, clock=lambda: ps5.now,
                     settle=0, launch_timeout=4, **kwargs)


@pytest.mark.parametrize('after_cross,use_app', [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize('duration', [6, 20, None])
def test_remote_connection_notice_waits_without_input(monkeypatch, after_cross, use_app, duration):
    ps5 = PS5()
    original_ocr = ps5.ocr
    polls = []

    def ocr(image):
        lines = original_ocr(image)
        if image.size != (1280, 720) or bool(ps5.running) != after_cross:
            return lines
        if not polls or duration is None or ps5.now - polls[0][0] < duration:
            polls.append((ps5.now, list(ps5.calls)))
            return lines + ['jogador_teste se conectou pelo Uso', 'remOtO.']
        return lines

    ps5.ocr = ocr
    options = {}
    if use_app:
        from test_ps5_app_launch import App
        options = dict(app_presence_enabled=True, app_presence=App(
            ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')))
    if duration is None:
        with pytest.raises(FlowError, match='aviso.*Uso remoto.*20'):
            run(monkeypatch, ps5, **options)
        assert ps5.now - polls[0][0] == pytest.approx(20)
    else:
        assert run(monkeypatch, ps5, **options).title_id == 'PPSA01317'
    assert polls
    assert all(calls == polls[0][1] for _, calls in polls)
    assert all(b[0] - a[0] == pytest.approx(2) for a, b in zip(polls, polls[1:]))
    if after_cross:
        assert ps5.calls[ps5.calls.index('cross'):] == ['cross']
    elif duration is None:
        assert ps5.calls == []


@pytest.mark.parametrize('warning', [
    'Confirmar', 'Outro usuario esta usando o Uso remoto', 'Uso remoto desconectado',
    'jogador_teste se desconectou do Uso remoto.',
])
def test_remote_connection_notice_with_other_block_never_waits_or_presses(monkeypatch, warning):
    ps5 = PS5()
    original = ps5.ocr
    ps5.ocr = lambda image: original(image) + ([
        'jogador_teste se conectou pelo Uso', 'remOtO.', warning,
    ] if image.size == (1280, 720) else [])
    with pytest.raises(FlowError, match='reconhecida'):
        run(monkeypatch, ps5)
    assert ps5.calls == []
    assert ps5.now == 0


@pytest.mark.parametrize('lines', [
    ['jogador_teste se conectou pelo Uso remoto.'],
    ['jogador_teste se conectou pelo Uso', 'remOtO.'],
])
def test_remote_notice_does_not_relax_home_classification(monkeypatch, lines):
    ps5 = PS5()
    monkeypatch.setattr(vision, 'read_text', ps5.ocr)
    assert vision.ps5_remote_connection_notice(ps5.name(), lines)
    assert vision.ps5_screen(ps5.image(), ps5.name(), [ps5.name(), *lines]) == 'other'
    assert not vision.ps4_home_screen('Jogo ficticio', ['Jogo ficticio', 'Iniciar', ' '.join(lines)])


@pytest.mark.parametrize('notice', [
    'Outro usuario se conectou pelo Uso remoto.',
    'jogador_teste se desconectou do Uso remoto.',
    'Uso remoto desconectado.',
])
def test_other_remote_notices_never_wait_or_press(monkeypatch, notice):
    ps5 = PS5()
    original = ps5.ocr
    ps5.ocr = lambda image: original(image) + ([notice] if image.size == (1280, 720) else [])
    with pytest.raises(FlowError, match='reconhecida'):
        run(monkeypatch, ps5)
    assert ps5.calls == []
    assert ps5.now == 0


@pytest.mark.parametrize('kind', ['home', 'control'])
@pytest.mark.parametrize('detect', [False, True])
def test_launch_and_detect_only_matching_title(monkeypatch, kind, detect):
    ps5 = PS5(kind)
    result = run(monkeypatch, ps5, detect=detect)
    assert result.title_id == 'PPSA01317'
    assert ps5.cross_names == ['Gran Turismo@ 7']
    assert 'ps' not in ps5.calls
    assert ps5.calls[:1] == (['circle'] if kind == 'control' else ['dpad_left'])
    assert 'dpad_right' in ps5.calls
    assert ps5.calls.count('cross') == 1


@pytest.mark.parametrize('kind', ['unknown', 'game', 'dialog'])
def test_other_screen_never_receives_input(monkeypatch, kind):
    ps5 = PS5(kind)
    with pytest.raises(FlowError, match='reconhecida'):
        run(monkeypatch, ps5)
    assert ps5.calls == []


@pytest.mark.parametrize('row', [
    ['PlayStation Plus', 'PlayStation Store', 'Boas-vindas', 'Gran Turismo 6'],
    ['PlayStation Plus', 'PlayStation Store', 'Boas-vindas', 'Gran Turismo 7 Prologue'],
    ['PlayStation Plus', 'PlayStation Store', 'Boas-vindas', 'Gran Turismo'],
])
def test_missing_game_never_opens_other_item(monkeypatch, row):
    ps5 = PS5(row=row)
    with pytest.raises(FlowError, match='não encontrado'):
        run(monkeypatch, ps5)
    assert not ps5.cross_names
    assert 'ps' not in ps5.calls


def test_lost_input_never_launches_wrong_tile(monkeypatch):
    ps5 = PS5(focus=0)
    ps5.stuck = True
    with pytest.raises(FlowError):
        run(monkeypatch, ps5)
    assert not ps5.cross_names


def test_stuck_target_does_not_prove_start_of_row(monkeypatch):
    ps5 = PS5(focus=3)
    ps5.stuck = True
    with pytest.raises(FlowError, match='começo'):
        run(monkeypatch, ps5)
    assert not ps5.cross_names


@pytest.mark.parametrize('target', ['Store', 'PS Plus', 'PlayStation Store', 'PlayStation Plus', 'Boas-vindas'])
def test_apps_cannot_be_configured_as_launch_target(monkeypatch, target):
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', target])
    with pytest.raises(FlowError):
        run(monkeypatch, ps5, target=target)
    assert not ps5.cross_names


def test_unconfirmed_launch_never_presses_cross_twice(monkeypatch):
    ps5 = PS5()
    ps5.opened_id = ''
    with pytest.raises(FlowError, match='confirmada'):
        run(monkeypatch, ps5)
    assert ps5.calls.count('cross') == 1


def test_control_must_close_before_navigation(monkeypatch):
    ps5 = PS5('control')
    ps5.press = lambda button, hold: ps5.calls.append(button)
    with pytest.raises(FlowError, match='reconhecida'):
        run(monkeypatch, ps5)
    assert ps5.calls == ['circle']


def test_unknown_screen_during_scan_stops_without_cross(monkeypatch):
    ps5 = PS5()
    original = ps5.press
    def press(button, hold):
        original(button, hold)
        if button == 'dpad_right':
            ps5.kind = 'dialog'
    ps5.press = press
    with pytest.raises(FlowError, match='reconhecida'):
        run(monkeypatch, ps5)
    assert not ps5.cross_names
    assert ps5.calls[-1] == 'dpad_right'


def test_focus_changes_during_presence_read_never_launches(monkeypatch):
    ps5 = PS5()
    original = ps5.read
    def read():
        ps5.focus = 1
        return original()
    ps5.read = read
    with pytest.raises(FlowError, match='foco mudou'):
        run(monkeypatch, ps5)
    assert not ps5.cross_names


@pytest.mark.parametrize('kind', ['home', 'control'])
def test_safe_profile_failure_never_receives_input(monkeypatch, kind):
    ps5 = PS5(kind)
    with pytest.raises(FlowError, match='perfil'):
        run(monkeypatch, ps5, safe_screen=True, verify_profile=lambda: False)
    assert ps5.calls == []


def test_safe_launch_requires_game_screen_even_when_presence_matches(monkeypatch):
    ps5 = PS5()
    original = ps5.press
    def press(button, hold):
        original(button, hold)
        if button == 'cross':
            ps5.kind = 'dialog'
    ps5.press = press
    with pytest.raises(FlowError, match='confirmada'):
        run(monkeypatch, ps5, safe_screen=True, verify_profile=lambda: True)
    assert ps5.calls.count('cross') == 1


def test_stale_presence_does_not_prove_launch_from_home(monkeypatch):
    ps5 = PS5()
    ps5.running = 'PPSA01317'
    original = ps5.press
    def press(button, hold):
        if button == 'cross':
            ps5.calls.append(button)  # comando perdido, presença ainda informa o jogo em segundo plano
        else:
            original(button, hold)
    ps5.press = press
    with pytest.raises(FlowError, match='confirmada'):
        run(monkeypatch, ps5)
    assert ps5.calls.count('cross') == 1


@pytest.mark.parametrize('detect', [False, True])
def test_wrong_console_title_is_not_success(monkeypatch, detect):
    ps5 = PS5()
    ps5.read = lambda: Presence(True, 'PPSA99999', 'Gran Turismo 6', 'psn') if ps5.running else Presence(True)
    with pytest.raises(FlowError, match='confirmada'):
        run(monkeypatch, ps5, detect=detect)
    assert ps5.calls.count('cross') == 1


@pytest.mark.parametrize('size', [(640, 360), (1920, 1080)])
def test_control_signature_scales(monkeypatch, size):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(1).resize(size), 'Boas-vindas', ['Boas-vindas']) == 'control'


def test_ocr_unavailable_never_receives_input(monkeypatch):
    ps5 = PS5()
    def unavailable(image):
        raise vision.VisionUnavailable('OCR indisponível')
    monkeypatch.setattr(vision, 'read_text', unavailable)
    with pytest.raises(FlowError, match='OCR indisponível'):
        open_game(ps5, ps5, lambda: True, 'PPSA01317', platform='PS5', screen=ps5.image,
                  title_name='Gran Turismo 7')
    assert not ps5.calls


def test_runtime_selects_platform_for_detect_and_launch(monkeypatch):
    from consoleagent import standard_flow
    from consoleagent.runtime import ConsoleRuntime
    observed = []
    def opened(*args, **kwargs):
        observed.append(kwargs)
        return NS(title_id='PPSA01317', title_name='Gran Turismo 7', path='menu PS5', tile=3, message='ok', seen=[])
    monkeypatch.setattr(standard_flow, 'open_game', opened)
    runtime = NS(d=NS(discover=None), cfg=NS(screen_guard_enabled=False, game_settle_seconds=0),
                 ensure_pad=lambda: None, woke=False, _sleep=lambda _: None, _focused_name=lambda: '',
                 _screen_text=lambda: [], link=NS(frame=lambda: NS(ok=True, image=None)), _evidence=lambda: None)
    target = NS(platform='PS5', local_host='', direct=False, psn_account_id='')
    for detect in (False, True):
        ConsoleRuntime._standard_open(runtime, target, NS(), {'title': 'Gran Turismo 7', 'detect': detect}, 'GT7')
    assert [item.get('platform') for item in observed] == ['PS5', 'PS5']


def test_runtime_ps5_rejects_invalid_frame_with_cached_image(monkeypatch):
    from consoleagent import standard_flow
    from consoleagent.runtime import ConsoleRuntime
    observed = []
    def opened(*args, **kwargs):
        observed.append(kwargs['screen']())
        raise FlowError('sem vídeo')
    monkeypatch.setattr(standard_flow, 'open_game', opened)
    runtime = NS(d=NS(discover=None), cfg=NS(screen_guard_enabled=False, game_settle_seconds=0),
                 ensure_pad=lambda: None, woke=False, _sleep=lambda _: None, _focused_name=lambda: '',
                 _screen_text=lambda: [], link=NS(frame=lambda: NS(ok=False, image=capture(8))))
    target = NS(platform='PS5', local_host='', direct=False, psn_account_id='')
    from consoleagent.runtime import Fail
    with pytest.raises(Fail, match='sem vídeo'):
        ConsoleRuntime._standard_open(runtime, target, NS(), {'title': 'Gran Turismo 7'}, 'GT7')
    assert observed == [None]


@pytest.mark.parametrize('focus,line,expected', [
    ('Synthetic Galactic Adventure Deluxe | Avalia', 'Synthetic Galactic Adventure Deluxe | Avaliação', 'home'),
    ('Synthetic Galactic Adventure Deluxe | Avalia', 'Synthetic Galactic Adventure Deluxe | Aval 0 1', 'home'),
    ('Synthetic Galactic Adventure Deluxe | Avaliação', 'Synthetic Galactic Adventure Deluxe', 'home'),
    ('Synthetic Galactic Adventure Deluxe', 'Synthetic Galactic Adventure Deluxe | Avaliação', 'home'),
    ('Synthetic Galactic Adventure Deluxe', 'Unrelated Racing Championship', 'other'),
    ('Synthetic Galactic Adventure 7', 'Synthetic Galactic Adventure 8', 'other'),
    ('Synthetic Galactic Adventure', 'Synthetic Galactic Adversary', 'other'),
    ('Jogo', 'Jogo de aventura', 'other'),
    ('', 'Synthetic Galactic Adventure', 'other'),
])
def test_home_title_ocr_tail_agreement(monkeypatch, focus, line, expected):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), focus, ['Jogos', 'Mídia', line]) == expected


@pytest.mark.parametrize('warning', vision.PS5_HOME_BLOCKED)
def test_truncated_title_never_overrides_warning(monkeypatch, warning):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), 'Synthetic Galactic Adventure Deluxe',
                             ['Synthetic Galactic Adventure Deluxe | Avaliação', warning]) == 'other'


@pytest.mark.parametrize('warning', vision.PS5_HOME_BLOCKED)
def test_warning_in_focus_cannot_disappear_with_truncation(monkeypatch, warning):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    title = 'Synthetic Galactic Adventure Deluxe'
    assert vision.ps5_screen(capture(8), title + ' ' + warning, [title]) == 'other'


@pytest.mark.parametrize('missing', ['tabs', 'outline', 'tiles'])
def test_truncated_title_still_requires_home_geometry(monkeypatch, missing):
    monkeypatch.setattr(vision, 'read_text', lambda image: [] if missing == 'tabs' else ['Jogos', 'Mídia'])
    image = capture(8)
    draw = ImageDraw.Draw(image)
    if missing == 'outline':
        draw.rectangle((100, 70, 235, 210), fill=0)
    if missing == 'tiles':
        draw.rectangle((240, 85, 800, 155), fill=0)
    assert vision.ps5_screen(image, 'Synthetic Galactic Adventure Deluxe',
                             ['Synthetic Galactic Adventure Deluxe | Avaliação']) == 'other'


@pytest.mark.parametrize('target_is_long', [False, True])
def test_long_title_mismatch_never_receives_cross(monkeypatch, target_is_long):
    full = 'Synthetic Galactic Adventure Deluxe | Avaliação'
    short = 'Synthetic Galactic Adventure Deluxe'
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', full if not target_is_long else short])
    original = ps5.ocr
    def ocr(image):
        if image.size == (1280, 720) and ps5.focus == 2:
            return ['Jogos', 'Mídia', short if not target_is_long else full]
        return original(image)
    ps5.ocr = ocr
    with pytest.raises(FlowError, match='não encontrado'):
        run(monkeypatch, ps5, target=full if target_is_long else short)
    assert not ps5.cross_names


@pytest.mark.parametrize('guard,force', [(False, True), (True, True), (False, False)])
def test_runtime_unknown_screen_logs_reason_and_traces_exact_frame(monkeypatch, tmp_path, caplog, guard, force):
    from dataclasses import replace
    from pathlib import Path
    from test_job_isolation import runtime, target
    from consoleagent import runtime as module
    from consoleagent.runtime import ConsoleRuntime, Job

    rt, _ = runtime(monkeypatch)
    rt.cfg = replace(rt.cfg, screen_guard_enabled=guard)
    ps5 = PS5('unknown')
    image = ps5.image()
    # O quadro posterior difere: o diagnóstico precisa salvar o quadro recusado.
    frames = iter([NS(ok=True, image=image), NS(ok=True, image=capture(8))])
    monkeypatch.setattr(rt.link, 'frame', lambda: next(frames))
    monkeypatch.setattr(rt, '_bringup', lambda *args: 'conectado')
    monkeypatch.setattr(rt, '_open_game', lambda t, j, g: ConsoleRuntime._standard_open(rt, t, j, g, 'Synthetic Game'))
    monkeypatch.setattr(rt, 'ensure_pad', lambda: ps5)
    monkeypatch.setattr(rt, '_release_after_failure', lambda: None)
    monkeypatch.setattr(rt, '_end_panel_test', lambda: None)
    monkeypatch.setattr(rt, '_schedule_idle_release', lambda j: None)
    monkeypatch.setattr(vision, 'read_text', ps5.ocr)
    monkeypatch.setattr(module, '__file__', str(tmp_path / 'consoleagent' / 'runtime.py'))
    job = Job('prepare', 'synthetic', protected=True)
    ConsoleRuntime._run(rt, replace(target(), platform='PS5'), job,
                        {'title': 'Synthetic Game', 'title_id': 'PPSA01317', 'force': force})
    assert job.state == 'failed'
    assert 'PS5: tela não reconhecida' in caplog.text
    assert not ps5.calls
    files = list(Path(tmp_path).rglob('*.png'))
    assert len(files) == (1 if force and not guard else 0)
    if files:
        assert 'unrecognized' in files[0].name
        with Image.open(files[0]) as saved:
            assert saved.tobytes() == image.tobytes()


def test_runtime_untrusted_failure_does_not_log_contents(monkeypatch, caplog):
    from test_job_isolation import runtime, target
    from consoleagent.runtime import ConsoleRuntime, Job, Fail
    rt, _ = runtime(monkeypatch)
    def failed(*args):
        raise Fail('synthetic-private-profile synthetic-secret raw OCR')
    monkeypatch.setattr(rt, '_bringup', failed)
    monkeypatch.setattr(rt, '_release_after_failure', lambda: None)
    monkeypatch.setattr(rt, '_schedule_idle_release', lambda j: None)
    ConsoleRuntime._run(rt, target(), Job('prepare', 'synthetic', protected=True), {})
    assert 'preparação falhou' in caplog.text
    assert 'synthetic-private-profile' not in caplog.text
    assert 'synthetic-secret' not in caplog.text
    assert 'raw OCR' not in caplog.text
