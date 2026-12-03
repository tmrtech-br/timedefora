"""Fim da fileira PS5: geometria sintética, sem capturas/dados do console."""
import pytest
from PIL import ImageDraw

from consoleagent import vision
from consoleagent.standard_flow import PS5FlowError
from test_ps5_launch import PS5, capture, run, synthetic_control_reference


APPS = [
    ('Galeria de mídia', 3), ('Share Factory Studio', 2),
    ('Remote Play', 1), ('Biblioteca de jogos', 0),
    ('Media Gallery', 3), ('SHAREfactory Studio', 2), ('Game Library', 0),
]
CASE_LINES = [
    'Jogos', 'Mídia', 'Galeria de mídia',
    'A tela inicial para todas as suas', 'capturas de tela e videoclipes',
    'Exiba e gerencie suas mídias salvas.', 'Abrir',
    'Acesse suas capturas recentes no PS App',
    'para facilitar a exibição e o', 'compartilhamento.',
    'Digitalize o código QR para baixar o PS App',
]


def row_end(remaining):
    image = capture(8)
    image.paste(8, (240, 75, 850, 160))
    draw = ImageDraw.Draw(image)
    # Dois itens anteriores: um parcial na borda e outro inteiro.
    for left, width in [(0, 25), (33, 65)] + [
            (x, 65) for x in (240, 316, 392)[:remaining]]:
        draw.rectangle((left, 85, left + width - 1, 154), fill=40)
        for offset in range(0, width, 8):
            draw.line((left + offset, 90, left + offset, 150), fill=200, width=3)
    return image


@pytest.mark.parametrize('focus,remaining', APPS)
def test_end_apps_keep_home_classification(monkeypatch, focus, remaining):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    lines = CASE_LINES if focus == 'Galeria de mídia' else ['Jogos', 'Mídia', focus]
    assert vision.ps5_screen(row_end(remaining), focus, lines) == 'home'


def test_absent_fc26_scans_all_end_apps_without_cross(monkeypatch):
    names = [name for name, _ in APPS[:4]]
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', 'ASTRO BOT', *names])
    original_image, original_ocr = ps5.image, ps5.ocr
    ps5.image = lambda: row_end(3 - names.index(ps5.name())) if ps5.name() in names else original_image()
    ps5.ocr = lambda image: CASE_LINES if (
        image.size == (1280, 720) and ps5.name() == names[0]) else original_ocr(image)
    with pytest.raises(PS5FlowError, match='PS5: jogo "EA Sports FC 26" não encontrado na fileira'):
        run(monkeypatch, ps5, target='EA Sports FC 26')
    assert ps5.name() == names[-1]
    assert not ps5.cross_names
    assert set(ps5.calls) <= {'dpad_left', 'dpad_right'}


@pytest.mark.parametrize('focus,remaining', APPS)
def test_end_apps_never_authorize_cross_even_as_target(monkeypatch, focus, remaining):
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', focus])
    with pytest.raises(PS5FlowError):
        run(monkeypatch, ps5, target=focus)
    assert ps5.calls == []


@pytest.mark.parametrize('defect', ['tabs', 'selection', 'left_row', 'title', 'unknown_title'])
@pytest.mark.parametrize('remaining', [0, 1, 2, 3])
def test_tail_still_requires_known_app_and_home_evidence(monkeypatch, defect, remaining):
    monkeypatch.setattr(vision, 'read_text', lambda image: [] if defect == 'tabs' else ['Jogos', 'Mídia'])
    image = row_end(remaining)
    if defect == 'selection':
        image.paste(8, (100, 75, 235, 205))
    elif defect == 'left_row':
        image.paste(8, (0, 75, 100, 160))
    focus = 'Outro jogo' if defect == 'unknown_title' else 'Galeria de mídia'
    lines = ['Título diferente'] if defect == 'title' else [focus]
    assert vision.ps5_screen(image, focus, lines) == 'other'


@pytest.mark.parametrize('warning', vision.PS5_HOME_BLOCKED)
def test_end_apps_never_hide_warning(monkeypatch, warning):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(row_end(3), 'Galeria de mídia', [*CASE_LINES, warning]) == 'other'


def test_unknown_screen_on_end_app_stops_scan_without_cross(monkeypatch):
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', 'Galeria de mídia'])
    original = ps5.press

    def press(button, hold):
        original(button, hold)
        if button == 'dpad_right' and ps5.name() == 'Galeria de mídia':
            ps5.kind = 'unknown'

    ps5.press = press
    with pytest.raises(PS5FlowError, match='tela não reconhecida'):
        run(monkeypatch, ps5, target='EA Sports FC 26')
    assert ps5.calls[-1] == 'dpad_right'
    assert not ps5.cross_names
