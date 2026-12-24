"""Card 520: título curto perdido pelo OCR do foco (só dados sintéticos)."""
from PIL import Image

from consoleagent import vision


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
