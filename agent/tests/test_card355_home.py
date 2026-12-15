"""OCR curto divergente permite reconhecer a home, nunca abrir outro título."""
from consoleagent import vision
from PIL import Image
from pathlib import Path


def home():
    fixtures = Path(__file__).parent / 'fixtures' / 'ps5'
    image = Image.new('L', (1280, 720))
    with Image.open(fixtures / 'home_row_0.png') as row:
        image.paste(row, (0, 75))
    return image


def test_short_title_ocr_disagreement_keeps_home(monkeypatch):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_home_screen(home(), 'Fortnite', ['Jogos', 'Mídia', 'Foftnite'])
    assert not vision.ps5_title_matches('Fortnite', 'Grand Theft Auto VI')


def test_disagreement_does_not_accept_different_title_or_missing_geometry(monkeypatch):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert not vision.ps5_home_screen(home(), 'Fortnite', ['GTA VI'])
    assert not vision.ps5_home_screen(home(), 'F1 2025', ['F1 2026'])
    assert not vision.ps5_home_screen(home(), 'Fortnite', ['Fortnite', 'Confirmar'])
