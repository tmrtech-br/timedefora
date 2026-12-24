"""Card 520: título curto perdido pelo OCR e sufixo de edição do catálogo (só dados sintéticos)."""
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
