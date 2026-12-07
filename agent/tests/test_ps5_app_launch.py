"""Etapa 2: somente cenas sintéticas e presença dublada."""
from types import SimpleNamespace as NS

import pytest
from PIL import Image, ImageDraw

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.standard_flow import PS5FlowError
from test_ps5_launch import PS5, run, synthetic_control_reference


class App:
    def __init__(self, ps5, before=None, after=None, reason='not_linked'):
        self.ps5, self.before, self.after = ps5, before, after
        self.unavailable_reason = reason

    def read(self):
        return self.after if self.ps5.running else self.before


def scene(monkeypatch, lines=('GRAN TURISM',), delay=0):
    ps5 = PS5()
    original_image, original_ocr = ps5.image, ps5.ocr
    def image():
        if not ps5.running:
            return original_image()
        img = Image.new('L', (1280, 720), 40)
        ImageDraw.Draw(img).rectangle((80, 200, 400, 350), fill=150)
        return img
    def ocr(img):
        if ps5.running:
            return list(lines) if ps5.now >= delay else []
        return original_ocr(img)
    ps5.image, ps5.ocr = image, ocr
    return ps5


def launch(monkeypatch, ps5, app, **kwargs):
    return run(monkeypatch, ps5, app_presence_enabled=True, app_presence=app,
               screen_timeout=40, **kwargs)


def test_app_fresh_title_confirms_without_further_buttons(monkeypatch):
    ps5 = scene(monkeypatch, lines=())
    result = launch(monkeypatch, ps5, App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')))
    assert result.confirmation_source == 'psn'
    assert result.fallback_reason == ''
    assert ps5.calls[ps5.calls.index('cross'):] == ['cross']


@pytest.mark.parametrize('reason', ['not_linked', 'link_expired', 'http_503', 'invalid_response'])
@pytest.mark.parametrize('text', ['GRAN URISMO', 'GRAN TURISM'])
def test_unavailable_uses_positive_screen_and_registered_code(monkeypatch, reason, text):
    ps5 = scene(monkeypatch, lines=[text], delay=30)
    result = launch(monkeypatch, ps5, App(ps5, reason=reason))
    assert result.title_id == 'PPSA01317'
    assert result.confirmation_source == 'tela'
    assert result.fallback_reason == 'app_unavailable'
    assert ps5.now >= 30


@pytest.mark.parametrize('before,reason', [(Presence(False), 'app_offline'), (Presence(True), 'app_no_title'),
    (Presence(True, 'PPSA01317', 'Gran Turismo 7'), 'app_preexisting_title')])
def test_offline_timeout_or_preexisting_title_uses_screen(monkeypatch, before, reason, caplog):
    ps5 = scene(monkeypatch)
    with caplog.at_level('INFO'):
        result = launch(monkeypatch, ps5, App(ps5, before, before))
    assert result.fallback_reason == reason
    assert result.confirmation_source == 'tela'
    assert reason in caplog.text
    if reason == 'app_preexisting_title':
        assert 'conta pode estar em uso em outro console' in caplog.text


def test_other_app_title_fails_without_screen_fallback(monkeypatch):
    ps5 = scene(monkeypatch)
    with pytest.raises(PS5FlowError, match='outro jogo'):
        launch(monkeypatch, ps5, App(ps5, Presence(True), Presence(True, 'PPSA99999', 'Outro jogo')))
    assert ps5.calls[ps5.calls.index('cross'):] == ['cross']


@pytest.mark.parametrize('lines', [[], ['Gran Turismo 6'], ['O aplicativo será fechado', 'GRAN TURISM']])
def test_screen_needs_positive_title_without_warning(monkeypatch, lines):
    ps5 = scene(monkeypatch, lines=lines)
    with pytest.raises(PS5FlowError, match='confirmada'):
        launch(monkeypatch, ps5, App(ps5))


def test_detect_without_app_preserves_frame_and_requests_manual_code(monkeypatch):
    ps5 = scene(monkeypatch)
    with pytest.raises(PS5FlowError, match='código manualmente') as error:
        launch(monkeypatch, ps5, App(ps5), detect=True)
    assert error.value.image is not None
    assert error.value.confirmation_source == 'tela'


@pytest.mark.parametrize('app_enabled', [False, True])
def test_intro_circle_only_in_fallback(monkeypatch, app_enabled):
    ps5 = scene(monkeypatch, lines=['Sony Interactive Entertainment'])
    app = App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')) if app_enabled else App(ps5)
    if app_enabled:
        launch(monkeypatch, ps5, app)
    else:
        with pytest.raises(PS5FlowError):
            launch(monkeypatch, ps5, app)
    assert ps5.calls.count('circle') == (0 if app_enabled else 1)


def test_config_defaults_and_validation(tmp_path):
    import json
    from consoleagent.config import AgentConfig, ConfigError, load
    assert AgentConfig('a', 'b', 'c').ps5_app_presence_enabled is False
    assert AgentConfig('a', 'b', 'c').ps5_screen_timeout_seconds == 120
    for update in [{'ps5_app_presence_enabled': 'false'}, {'ps5_screen_timeout_seconds': 0},
                   {'ps5_screen_timeout_seconds': float('inf')}, {'ps5_screen_timeout_seconds': True}]:
        path = tmp_path / 'config.json'
        path.write_text(json.dumps(dict(api_url='a', agent_token='b', api_to_agent_token='c', **update)))
        with pytest.raises(ConfigError):
            load(path)


@pytest.mark.parametrize('kind', ['home', 'control'])
@pytest.mark.parametrize('use_app', [False, True])
def test_home_or_control_title_after_cross_never_confirms(monkeypatch, kind, use_app):
    ps5 = PS5()
    original = ps5.press
    def press(button, hold):
        original(button, hold)
        if button == 'cross':
            ps5.kind = kind
    ps5.press = press
    app = App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')) if use_app else App(ps5)
    with pytest.raises(PS5FlowError):
        launch(monkeypatch, ps5, app)
    assert ps5.calls[ps5.calls.index('cross'):] == ['cross']


@pytest.mark.parametrize('use_app', [False, True])
def test_animated_image_confirms_with_consecutive_evidence(monkeypatch, use_app):
    ps5 = scene(monkeypatch)
    original = ps5.image
    count = [0]
    def image():
        img = original()
        if ps5.running:
            count[0] += 1
            ImageDraw.Draw(img).rectangle((500, 200, 1000, 600), fill=255 if count[0] % 2 else 0)
        return img
    ps5.image = image
    app = App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')) if use_app else App(ps5)
    result = launch(monkeypatch, ps5, app)
    assert result.confirmation_source == ('psn' if use_app else 'tela')
    assert count[0] >= 2


@pytest.mark.parametrize('warning', vision.PS5_HOME_BLOCKED)
@pytest.mark.parametrize('use_app', [False, True])
def test_system_warning_never_confirms_or_receives_circle(monkeypatch, warning, use_app):
    ps5 = scene(monkeypatch, lines=['GRAN TURISM', 'Sony Interactive Entertainment', warning])
    app = App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')) if use_app else App(ps5)
    with pytest.raises(PS5FlowError):
        launch(monkeypatch, ps5, app)
    assert ps5.calls[ps5.calls.index('cross'):] == ['cross']


def test_existing_reference_can_confirm_without_title_ocr(monkeypatch):
    import numpy as np
    ps5 = scene(monkeypatch, lines=[])
    rng = np.random.default_rng(59)
    image = Image.fromarray(rng.integers(30, 210, (720, 1280), dtype=np.uint8))
    original = ps5.image
    ps5.image = lambda: image.copy() if ps5.running else original()
    ref = vision.Reference('menu', np.asarray(image.crop((200, 200, 400, 400)), dtype='float32'), 1280)
    result = launch(monkeypatch, ps5, App(ps5), game_references=[ref])
    assert result.confirmation_source == 'tela'


def test_baseline_read_revalidates_focus_before_cross(monkeypatch):
    ps5 = scene(monkeypatch)
    app = App(ps5)
    def read():
        ps5.focus = 1
        return Presence(True)
    app.read = read
    with pytest.raises(PS5FlowError, match='foco mudou'):
        launch(monkeypatch, ps5, app)
    assert 'cross' not in ps5.calls


def test_app_mode_does_not_need_legacy_state(monkeypatch):
    ps5 = scene(monkeypatch)
    ps5.available = False
    ps5.read = lambda: pytest.fail('presença legada não deve ser consultada')
    assert launch(monkeypatch, ps5, App(ps5)).confirmation_source == 'tela'


def test_disabled_key_does_not_read_app(monkeypatch):
    ps5 = PS5()
    app = NS(read=lambda: pytest.fail('chave desligada'))
    result = run(monkeypatch, ps5, app_presence_enabled=False, app_presence=app)
    assert result.title_id == 'PPSA01317'
    assert not result.confirmation_source


def test_ps4_ignores_app_option(monkeypatch):
    from consoleagent.standard_flow import open_game
    state = NS(available=True, read=lambda: Presence(True, 'CUSA05904', 'Synthetic Game'))
    app = NS(read=lambda: pytest.fail('PS4 não consulta PS App'))
    result = open_game(NS(), state, lambda: True, 'CUSA05904', sleep=lambda _: None,
                       app_presence_enabled=True, app_presence=app)
    assert result.title_id == 'CUSA05904'
    assert not result.confirmation_source


@pytest.mark.parametrize('detect', [False, True])
def test_runtime_wires_app_and_preserves_job_metadata(monkeypatch, detect):
    from consoleagent import standard_flow, presence_app
    from consoleagent.runtime import ConsoleRuntime, Fail
    from consoleagent.standard_flow import FlowResult
    seen = []
    monkeypatch.setattr(presence_app, 'AppPresence', lambda account: seen.append(account) or 'app-double')
    def opened(*args, **kwargs):
        assert kwargs['app_presence'] == 'app-double'
        assert kwargs['screen_timeout'] == 120
        if detect:
            error = PS5FlowError('Informe o código manualmente.', Image.new('L', (1280, 720), 40))
            error.confirmation_source, error.fallback_reason = 'tela', 'app_unavailable'
            raise error
        return FlowResult('PPSA01317', 'Gran Turismo 7', 'menu PS5', 3, 'ok', [], 'tela', 'app_unavailable')
    monkeypatch.setattr(standard_flow, 'open_game', opened)
    runtime = NS(d=NS(discover=None), cfg=NS(screen_guard_enabled=False, game_settle_seconds=0,
                 ps5_app_presence_enabled=True, ps5_screen_timeout_seconds=120),
                 ensure_pad=lambda: None, woke=False, _sleep=lambda _: None, _focused_name=lambda: '',
                 _screen_text=lambda: [], link=NS(frame=lambda: NS(ok=True, image=None)))
    target = NS(platform='PS5', local_host='', direct=False, psn_account_id='synthetic-record')
    job = NS()
    if detect:
        with pytest.raises(Fail, match='código manualmente'):
            ConsoleRuntime._standard_open(runtime, target, job, {'detect': True}, 'GT7')
        assert job.data['screenshot']
        assert 'title_id' not in job.data
    else:
        ConsoleRuntime._standard_open(runtime, target, job, {}, 'GT7')
        assert job.data['title_id'] == 'PPSA01317'
    assert seen == ['synthetic-record']
    assert job.data['confirmation_source'] == 'tela'
    assert job.data['fallback_reason'] == 'app_unavailable'
    assert 'synthetic-record' not in str(job.data)


def test_intro_skip_then_positive_menu_confirms_with_one_circle(monkeypatch):
    ps5 = scene(monkeypatch, lines=['Sony Interactive Entertainment'])
    original_press, original_ocr = ps5.press, ps5.ocr
    skipped = [False]
    def press(button, hold):
        original_press(button, hold)
        if button == 'circle':
            skipped[0] = True
    ps5.press = press
    ps5.ocr = lambda img: ['GRAN URISMO'] if skipped[0] else original_ocr(img)
    assert launch(monkeypatch, ps5, App(ps5)).confirmation_source == 'tela'
    assert ps5.calls[ps5.calls.index('cross'):] == ['cross', 'circle']


def test_fresh_app_detect_uses_real_code(monkeypatch):
    ps5 = scene(monkeypatch, lines=[])
    result = launch(monkeypatch, ps5, App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')), detect=True)
    assert result.title_id == 'PPSA01317'
    assert result.confirmation_source == 'psn'


@pytest.mark.parametrize('bad', [NS(online=True, title_id='PPSA01317'), Presence(None),
                                     Presence(True, 'unexpected raw response')])
def test_malformed_app_response_uses_screen(monkeypatch, bad):
    ps5 = scene(monkeypatch)
    assert launch(monkeypatch, ps5, App(ps5, bad, bad)).fallback_reason == 'app_unavailable'


@pytest.mark.parametrize('value,wanted,expected', [('GRAN URISMO', 'Gran Turismo 7', True),
    ('GRAN TURISM', 'Gran Turismo 7', True), ('Gran Turismo 6', 'Gran Turismo 7', False),
    ('Gran Turismo 7 Prologue', 'Gran Turismo 7', False), ('Turismo', 'Gran Turismo 7', False),
    ('Stray', 'Stray', True), ('FIFA 23', 'FIFA 23', True), ('FIFA 24', 'FIFA 23', False)])
def test_screen_title_matcher(value, wanted, expected):
    assert vision.ps5_game_title_matches([value], wanted) is expected


@pytest.mark.parametrize('arrival', [23, 24, 25])
def test_app_title_at_deadline_has_separate_screen_budget(monkeypatch, arrival):
    from consoleagent.standard_flow import _ps5_confirm
    ps5 = scene(monkeypatch, lines=[])
    ps5.running, ps5.kind = 'PPSA01317', 'game'
    monkeypatch.setattr(vision, 'read_text', ps5.ocr)
    app = NS(read=lambda: Presence(True, 'PPSA01317', 'Gran Turismo 7')
             if ps5.now >= arrival else Presence(True))
    result = _ps5_confirm(ps5, app, Presence(True), lambda: True, 'PPSA01317', 'Gran Turismo 7',
                          ps5.image, ps5.sleep, lambda: ps5.now, lambda _: None,
                          3, 8, 25, 40, False, [])
    assert result.confirmation_source == 'psn'
    assert arrival + 8 <= ps5.now <= arrival + 10
    assert not ps5.calls


def test_safe_mode_rejects_app_open_before_cross(monkeypatch):
    ps5 = scene(monkeypatch)
    app = App(ps5, Presence(True, 'PPSA01317', 'Gran Turismo 7'))
    with pytest.raises(PS5FlowError, match='Inconclusivo'):
        launch(monkeypatch, ps5, app, safe_screen=True, verify_profile=lambda: True)
    assert 'cross' not in ps5.calls


@pytest.mark.parametrize('lines', [[], ['GRAN TURISM']])
@pytest.mark.parametrize('use_app', [False, True])
def test_safe_mode_keeps_strict_game_screen_requirement(monkeypatch, lines, use_app):
    ps5 = scene(monkeypatch, lines=lines)
    app = App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')) if use_app else App(ps5)
    with pytest.raises(PS5FlowError):
        launch(monkeypatch, ps5, app, safe_screen=True, verify_profile=lambda: True)


@pytest.mark.parametrize('use_app', [False, True])
def test_safe_mode_rechecks_profile_after_cross(monkeypatch, use_app):
    ps5 = scene(monkeypatch, lines=['Gran Turismo 7'])
    app = App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')) if use_app else App(ps5)
    with pytest.raises(PS5FlowError):
        launch(monkeypatch, ps5, app, safe_screen=True, verify_profile=lambda: not ps5.running)


@pytest.mark.parametrize('use_app', [False, True])
def test_safe_mode_confirms_exact_game_and_profile(monkeypatch, use_app):
    ps5 = scene(monkeypatch, lines=['Gran Turismo 7'])
    app = App(ps5, Presence(True), Presence(True, 'PPSA01317', 'Gran Turismo 7')) if use_app else App(ps5)
    result = launch(monkeypatch, ps5, app, safe_screen=True, verify_profile=lambda: True)
    assert result.confirmation_source == ('psn' if use_app else 'tela')


@pytest.mark.parametrize('interruption', ['title', 'frame', 'black', 'warning'])
def test_screen_confirmation_needs_consecutive_valid_readings(monkeypatch, interruption):
    from consoleagent.standard_flow import _ps5_confirm
    ps5 = scene(monkeypatch)
    ps5.running, ps5.kind = 'PPSA01317', 'game'
    original_image = ps5.image
    def image():
        if ps5.now == 2 and interruption == 'black':
            return Image.new('L', (1280, 720))
        return original_image()
    def ocr(img):
        if ps5.now == 2 and interruption in ('title', 'warning'):
            return [] if interruption == 'title' else ['GRAN TURISM', 'Confirmar']
        return ['GRAN TURISM']
    monkeypatch.setattr(vision, 'read_text', ocr)
    result = _ps5_confirm(ps5, None, None, lambda: not (ps5.now == 2 and interruption == 'frame'),
                          'PPSA01317', 'Gran Turismo 7', image, ps5.sleep, lambda: ps5.now,
                          lambda _: None, 3, 0, 25, 40, False, [])
    assert result.confirmation_source == 'tela'
    assert ps5.now == 6


def test_app_animated_video_keeps_evidence_for_entire_settle(monkeypatch):
    from consoleagent.standard_flow import _ps5_confirm
    ps5 = scene(monkeypatch, lines=['Sony Interactive Entertainment'])
    ps5.running, ps5.kind = 'PPSA01317', 'game'
    original_image = ps5.image
    def image():
        img = original_image()
        ImageDraw.Draw(img).rectangle((500, 200, 1000, 600), fill=255 if ps5.now % 4 else 0)
        return img
    monkeypatch.setattr(vision, 'read_text', ps5.ocr)
    app = App(ps5, after=Presence(True, 'PPSA01317', 'Gran Turismo 7'))
    result = _ps5_confirm(ps5, app, Presence(True), lambda: True, 'PPSA01317', 'Gran Turismo 7',
                          image, ps5.sleep, lambda: ps5.now, lambda _: None,
                          3, 8, 25, 40, False, [])
    assert result.confirmation_source == 'psn'
    assert ps5.now == 8
    assert not ps5.calls
