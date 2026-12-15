"""Fechamento e reconhecimento: imagens sintéticas, sem console ou rede."""
import pytest
from PIL import Image, ImageDraw

from consoleagent import standard_flow as flow, vision
from consoleagent.presence import Presence
from test_ps5_launch import PS5, synthetic_control_reference


def dark_selection(img, box):
    """Níveis medidos no PS5; apenas geometria e gradiente sintéticos."""
    left, top, right, bottom = box
    draw = ImageDraw.Draw(img)
    for y in range(top + 2, bottom - 1):
        shade = round(62 - 25 * (y - top) / (bottom - top))
        draw.line((left + 2, y, right - 2, y), fill=shade)
    draw.rectangle(box, outline=127, width=2)


class Console(PS5):
    def __init__(self, selected='Fechar jogo', stale=False):
        super().__init__(row=['PlayStation Plus', 'PlayStation Store', 'Gran Turismo 7', 'ASTRO BOT'], focus=2)
        self.selected, self.stale = selected, stale
        self.holds = []
        self.codes = {'Gran Turismo 7': 'PPSA11111', 'ASTRO BOT': 'PPSA22222'}

    def image(self):
        if self.kind == 'menu':
            img = Image.new('L', (1280, 720), 26)
            if self.selected is not None:
                dark_selection(img, (240, 83, 780, 135))
            return img
        if self.kind == 'game':
            return Image.new('L', (1280, 720), 50)
        return super().image()

    def ocr(self, img):
        if self.kind == 'menu':
            if img.size != (1280, 720):
                return [self.selected] if self.selected else []
            return ['Fechar jogo', 'Excluir', 'Procurar atualização', 'Gerenciar conteúdo de jogo']
        if self.kind == 'game':
            return [self.name()]
        return super().ocr(img)

    def read(self):
        return Presence(True, self.running, self.name() if self.running else '')

    def press(self, button, hold):
        self.holds.append((button, hold))
        if button == 'ps' and hold >= 1:
            self.calls.append(button)
            self.kind = 'home'
        elif button == 'options':
            self.calls.append(button)
            self.kind = 'menu'
        elif self.kind == 'menu':
            self.calls.append(button)
            if button == 'circle':
                self.kind = 'home'
            elif button == 'cross':
                self.kind = 'home'
                if not self.stale:
                    self.running = ''
        else:
            super().press(button, hold)
            if button == 'cross':
                self.running = self.codes[self.name()]


def close(monkeypatch, console, target='Gran Turismo 7'):
    monkeypatch.setattr(vision, 'read_text', console.ocr)
    return flow.close_ps5_game(console, console, target, console.image,
                               sleep=console.sleep, clock=lambda: console.now, timeout=4)


@pytest.mark.parametrize('selected', ['Excluir', None, 'Desconhecido'])
def test_close_never_confirms_unproven_selection(monkeypatch, selected):
    console = Console(selected)
    console.running, console.kind = 'PPSA11111', 'game'
    with pytest.raises(flow.PS5FlowError, match='foco'):
        close(monkeypatch, console)
    assert 'cross' not in console.calls
    assert console.calls[-1] == 'circle'


def test_close_verified_and_long_ps(monkeypatch):
    console = Console()
    console.running, console.kind = 'PPSA11111', 'game'
    close(monkeypatch, console)
    assert console.calls == ['ps', 'options', 'cross']
    assert console.holds[0][1] >= 1
    assert not console.running


def test_close_requires_presence_to_clear(monkeypatch):
    console = Console(stale=True)
    console.running, console.kind = 'PPSA11111', 'game'
    with pytest.raises(flow.PS5FlowError, match='presença'):
        close(monkeypatch, console)


@pytest.mark.parametrize('kind', ['home', 'game'])
def test_card344_detect_by_name_closes_existing_game_before_launch(monkeypatch, kind):
    console = Console()
    console.running, console.kind = 'PPSA11111', kind
    result = detect(monkeypatch, console, code='')
    assert result.title_id == 'PPSA11111'
    assert result.confirmation_source == 'psn'
    assert console.calls[:3] == ['ps', 'options', 'cross']
    assert console.calls.count('options') == 1
    assert console.cross_names == ['Gran Turismo 7']


def test_card344_detect_by_name_refuses_unconfirmed_close(monkeypatch):
    console = Console(stale=True)
    console.running, console.kind = 'PPSA11111', 'game'
    with pytest.raises(flow.PS5FlowError, match='fechar.*antes de reconhecer'):
        detect(monkeypatch, console, code='')
    assert not console.cross_names


def test_card344_detect_by_name_closed_game_needs_no_close(monkeypatch):
    console = Console()
    result = detect(monkeypatch, console, code='')
    assert result.title_id == 'PPSA11111'
    assert 'options' not in console.calls


def test_close_wrong_home_focus_never_opens_options(monkeypatch):
    console = Console()
    with pytest.raises(flow.PS5FlowError):
        close(monkeypatch, console, 'ASTRO BOT')
    assert console.calls == ['ps']


def detect(monkeypatch, console, code='PPSA22222', **kwargs):
    monkeypatch.setattr(vision, 'read_text', console.ocr)
    kwargs.setdefault('can_close_existing', lambda: True)
    return flow.open_game(console, console, lambda: True, code, platform='PS5',
                          detect=True, expected_name='Gran Turismo 7', screen=console.image,
                          app_presence_enabled=True, app_presence=console,
                          sleep=console.sleep, clock=lambda: console.now, settle=0,
                          launch_timeout=4, screen_timeout=8, **kwargs)


def test_card344_reservation_by_name_never_closes_existing_game(monkeypatch):
    """detect=True também representa by_name; não basta para autorizar fechar."""
    console = Console()
    console.running = 'PPSA11111'
    with pytest.raises(flow.PS5FlowError):
        detect(monkeypatch, console, code='', can_close_existing=lambda: False)
    assert 'options' not in console.calls
    assert console.running == 'PPSA11111'


def test_card344_session_activated_during_close_prevents_confirmation(monkeypatch):
    console = Console()
    console.running = 'PPSA11111'
    # Representa a sessão ativada após abrir Options, antes de confirmar Fechar.
    authorized = lambda: 'options' not in console.calls
    with pytest.raises(flow.PS5FlowError, match='fechar.*antes de reconhecer'):
        detect(monkeypatch, console, code='', can_close_existing=authorized)
    assert console.calls == ['ps', 'options']
    assert console.running == 'PPSA11111'


def test_detect_closes_wrong_then_returns_real_name(monkeypatch):
    console = Console()
    result = detect(monkeypatch, console)
    assert (result.title_id, result.title_name) == ('PPSA22222', 'ASTRO BOT')
    assert console.cross_names == ['Gran Turismo 7', 'ASTRO BOT']
    assert console.calls.count('options') == 1
    assert [p['title_id'] for p in result.seen] == ['PPSA11111', 'PPSA22222']


def test_detect_missing_code_reports_seen_and_limit(monkeypatch):
    console = Console()
    with pytest.raises(flow.FlowError) as error:
        detect(monkeypatch, console, 'PPSA99999', max_tiles=1)
    assert error.value.seen == [{'title_id': 'PPSA11111', 'title_name': 'Gran Turismo 7'}]
    assert console.cross_names == ['Gran Turismo 7']
    assert not console.running


def test_detect_prefers_similar_name(monkeypatch):
    console = Console()
    console.row[2:4] = ['ASTRO BOT', 'Gran Turismo 7']
    result = detect(monkeypatch, console, 'PPSA11111')
    assert result.title_name == 'Gran Turismo 7'
    assert console.cross_names == ['Gran Turismo 7']


def test_detect_closes_control_center_first(monkeypatch):
    console = Console()
    console.kind = 'control'
    assert detect(monkeypatch, console).title_id == 'PPSA22222'
    assert console.calls[0] == 'circle'


def test_close_waits_for_home_after_presence_clears(monkeypatch):
    console = Console()
    original_image = console.image
    console.image = lambda: Image.new('L', (1280, 720)) if (
        'cross' in console.calls and console.now < 9) else original_image()
    close(monkeypatch, console)
    assert console.now >= 9


@pytest.mark.parametrize('presence', [None, Presence(False), Presence(True, '', 'Gran Turismo 7'),
                                    Presence(True, 'PPSA33333', 'Outro jogo')])
def test_close_unknown_or_other_presence_is_not_success(monkeypatch, presence):
    console = Console()
    console.read = lambda: presence
    with pytest.raises(flow.PS5FlowError, match='presença'):
        close(monkeypatch, console)
    assert console.calls.count('cross') == 1


def test_detect_does_not_continue_after_failed_close(monkeypatch):
    console = Console(selected='Excluir')
    with pytest.raises(flow.FlowError) as error:
        detect(monkeypatch, console)
    assert error.value.seen[0]['title_id'] == 'PPSA11111'
    assert console.cross_names == ['Gran Turismo 7']
    assert console.calls.count('cross') == 1


def test_detect_disabled_key_keeps_existing_name_flow(monkeypatch):
    console = Console()
    monkeypatch.setattr(vision, 'read_text', console.ocr)
    result = flow.open_game(console, console, lambda: True, 'PPSA22222', platform='PS5',
                            detect=True, expected_name='Gran Turismo 7', screen=console.image,
                            sleep=console.sleep, clock=lambda: console.now, settle=0,
                            app_presence_enabled=False,
                            app_presence=object())
    assert result.title_id == 'PPSA11111'
    assert console.cross_names == ['Gran Turismo 7']


@pytest.mark.parametrize('shape', ['no_highlight', 'outline', 'ambiguous', 'missing_context'])
def test_vision_refuses_unproven_highlight(monkeypatch, shape):
    img = Image.new('L', (1280, 720), 20)
    draw = ImageDraw.Draw(img)
    if shape == 'outline':
        draw.rectangle((200, 250, 599, 295), outline=240, width=2)
    elif shape != 'no_highlight':
        draw.rectangle((200, 250, 599, 295), fill=240)
    if shape == 'ambiguous':
        draw.rectangle((200, 350, 599, 395), fill=240)
    def ocr(image):
        if image.size == (1280, 720):
            return ['Fechar jogo'] if shape == 'missing_context' else ['Fechar jogo', 'Excluir', 'Procurar atualização']
        return ['Fechar jogo']
    monkeypatch.setattr(vision, 'read_text', ocr)
    assert vision.ps5_close_focused(img) is False


def test_detect_skips_ps5_system_apps_without_spending_game_limit(monkeypatch):
    console = Console()
    console.row = ['PlayStation Plus', 'PlayStation Store', 'Galeria de mídia', 'Game Library',
                   'Explore', 'Gran Turismo 7']
    console.focus = 0
    assert detect(monkeypatch, console, 'PPSA11111', max_tiles=1).title_id == 'PPSA11111'
    assert console.cross_names == ['Gran Turismo 7']


@pytest.mark.parametrize('selected,count,expected', [('Fechar jogo', 1, True),
    ('Excluir', 1, False), ('Fechar jogo', 0, False), ('Fechar jogo', 2, False)])
@pytest.mark.parametrize('origin', [(240, 83), (370, 270)])
def test_dark_menu_focus(monkeypatch, selected, count, expected, origin):
    img = Image.new('L', (1280, 720), 27)
    x, y = origin
    for offset in range(count):
        dark_selection(img, (x, y + offset * 100, x + 540, y + 52 + offset * 100))
    monkeypatch.setattr(vision, 'read_text', lambda image:
        ['Fechar jogo', 'Excluir', 'Procurar atualização', 'Gerenciar conteúdo de jogo']
        if image.size == img.size else [selected])
    assert vision.ps5_close_focused(img) is expected


def test_recompressed_border_echo_is_one_selection(monkeypatch):
    img = Image.new('L', (1280, 720), 26)
    dark_selection(img, (240, 83, 780, 135))
    # Eco próximo à borda, como na imagem recomprimida; mesmo retângulo.
    ImageDraw.Draw(img).line((242, 88, 778, 88), fill=85)
    monkeypatch.setattr(vision, 'read_text', lambda image:
        ['Fechar jogo', 'Excluir', 'Procurar atualização'] if image.size == img.size else ['Fechar jogo'])
    assert vision.ps5_close_focused(img) is True


@pytest.mark.parametrize('operation,phase', [('close', 'entry'), ('close', 'home'),
    ('detect', 'entry'), ('detect_running', 'entry'), ('detect', 'home')])
@pytest.mark.parametrize('duration', [6, 20, None])
def test_connection_notice_in_close_and_code_detect(monkeypatch, operation, phase, duration):
    console = Console()
    if operation in ('close', 'detect_running'):
        console.running, console.kind = 'PPSA11111', 'game'
    original_ocr = console.ocr
    polls = []

    def ocr(image):
        lines = original_ocr(image)
        if image.size != (1280, 720) or (phase == 'home' and not console.calls):
            return lines
        if not polls or duration is None or console.now - polls[0][0] < duration:
            polls.append((console.now, list(console.calls)))
            return lines + ['jogador_teste se conectou pelo Uso remoto.']
        return lines

    console.ocr = ocr
    if duration is None:
        with pytest.raises(flow.PS5FlowError, match='aviso.*Uso remoto.*20'):
            close(monkeypatch, console) if operation == 'close' else detect(monkeypatch, console)
    else:
        result = close(monkeypatch, console) if operation == 'close' else detect(monkeypatch, console)
        if operation != 'close':
            assert result.title_id == 'PPSA22222'
    assert polls
    assert all(calls == polls[0][1] for _, calls in polls)
    if phase == 'entry':
        assert polls[0][1] == []


class SlowHome(Console):
    """Depois do PS longo o jogo ainda ocupa a tela por `delay` segundos."""
    delay = 5

    def press(self, button, hold):
        if button == 'ps' and hold >= 1:
            self.holds.append((button, hold))
            self.calls.append(button)
            self.ps_at, self.kind = self.now, 'leaving'
            return
        super().press(button, hold)

    def image(self):
        if self.kind == 'leaving':
            if self.now >= self.ps_at + self.delay:
                self.kind = 'home'
            else:
                return Image.new('L', (1280, 720), 50)
        return super().image()

    def ocr(self, img):
        if self.kind == 'leaving':
            return [self.name()]
        return super().ocr(img)


def test_close_waits_for_slow_home_after_long_ps(monkeypatch):
    console = SlowHome()
    console.running, console.kind = 'PPSA11111', 'game'
    close(monkeypatch, console)
    assert console.calls == ['ps', 'options', 'cross']          # um único PS, sem toques extras
    assert not console.running


def test_close_gives_up_if_home_never_appears_without_extra_buttons(monkeypatch):
    console = SlowHome()
    console.delay = 999
    console.running, console.kind = 'PPSA11111', 'game'
    with pytest.raises(flow.PS5FlowError, match='tela inicial'):
        close(monkeypatch, console)
    assert console.calls == ['ps']
