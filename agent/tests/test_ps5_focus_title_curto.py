"""Card 520: título curto perdido pelo OCR e sufixo de edição do catálogo (sem perfil nem avatar)."""
from pathlib import Path

import pytest
from PIL import Image

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.standard_flow import FlowError
from test_ps5_launch import PS5, run, synthetic_control_reference  # noqa: F401


def test_short_focus_title_is_read_from_enlarged_crop(monkeypatch):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Fortnite'] if image.width == 1200 else [])
    assert vision.focused_name(Image.new('L', (1280, 720)), 'PS5') == 'Fortnite'


def test_focus_title_falls_back_to_original_crop(monkeypatch):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['ASTRO BOT'] if image.width == 600 else [])
    assert vision.focused_name(Image.new('L', (1280, 720)), 'PS5') == 'ASTRO BOT'


def test_ps4_focus_is_not_enlarged(monkeypatch):
    widths = []
    monkeypatch.setattr(vision, 'read_text', lambda image: widths.append(image.width) or [])
    vision.focused_name(Image.new('L', (1280, 720)), 'PS4')
    assert len(widths) == 1


CONSOLE = "Tom Clancy's Rainbow Six® Siege"
CATALOG = "Tom Clancy's Rainbow Six Siege"


class Siege(PS5):
    def __init__(self, tile=CONSOLE):
        super().__init__(row=['PlayStation Plus', 'PlayStation Store', tile])

    def read(self):
        return Presence(True, self.running, CONSOLE if self.running else '', 'psn')


@pytest.mark.parametrize('edition', ['Deluxe', 'Ultimate', 'Gold'])
def test_recognition_without_code_accepts_name_without_edition(monkeypatch, edition):
    ps5 = Siege()
    result = run(monkeypatch, ps5, detect=True, target=f'{CATALOG} {edition} Edition')
    assert ps5.cross_names == [CONSOLE]
    assert result.title_id == 'PPSA01317'


@pytest.mark.parametrize('tile,target', [
    ("Tom Clancy's Rainbow Six® Extraction", CATALOG + ' Deluxe Edition'),
    ("Tom Clancy's Rainbow Six® Siege X", CATALOG + ' Deluxe Edition'),
    (CONSOLE, CATALOG + ' Year 9 Edition'),
])
def test_edition_stripping_is_not_fuzzy(monkeypatch, tile, target):
    ps5 = Siege(tile)
    with pytest.raises(FlowError, match='não encontrado'):
        run(monkeypatch, ps5, detect=True, target=target)
    assert not ps5.cross_names


def test_launch_with_code_keeps_full_name(monkeypatch):
    ps5 = Siege()
    with pytest.raises(FlowError, match='não encontrado'):
        run(monkeypatch, ps5, target=CATALOG + ' Deluxe Edition')
    assert not ps5.cross_names


# Leituras medidas com o OCR do Windows nas faixas reais (tests/fixtures/ps5/focus_*.png).
R6 = "Tom Clancy's Rainbow Six® Siege"
MEDIDAS = [
    ('focus_r6_selo', R6, "Tom Clancy's Rainbow Six@ Siegezll vati$lãd", "Tom Clancy's Rainbow Six@ Siege']) valias"),
    ('focus_fortnite', 'Fortnite', 'Fortnite', 'Fortnite ICl /'),
    ('focus_fortnite_vazio', 'Fortnite', '', 'Fortnite'),
    ('focus_fortnite_cortado', 'Fortnite', 'ortnite', 'Fortnite'),
]


def screen_with_strip(name):
    """Tela 720p sintética com a faixa real do título (sem perfil nem avatar) na região do foco."""
    image = Image.new('L', (1280, 720))
    with Image.open(Path(__file__).parent / 'fixtures' / 'ps5' / f'{name}.png') as strip:
        image.paste(strip, (230, 160))
    return image


@pytest.mark.parametrize('name,title,one,two', MEDIDAS)
def test_enlarged_reading_never_replaces_a_good_one(monkeypatch, name, title, one, two):
    monkeypatch.setattr(vision, 'read_text', lambda image: [one if image.width == 600 else two])
    assert vision.ps5_title_matches(vision.focused_name(screen_with_strip(name), 'PS5'), title)


@pytest.mark.parametrize('name,title,one,two', MEDIDAS)
def test_real_strip_with_windows_ocr(name, title, one, two):
    image = screen_with_strip(name)
    try:
        vision.read_text(image)
    except Exception as error:  # CI Linux: não há OCR do Windows
        pytest.skip(f'OCR do Windows indisponível: {type(error).__name__}')
    assert vision.ps5_title_matches(vision.focused_name(image, 'PS5'), title)
