"""Testes unitários de higienização e limites de avatar (AUD-0013)."""
from io import BytesIO

import pytest
from PIL import Image

from app.core.errors import AppError
from app.routers.me import _clean_avatar


def _make_png(width: int, height: int, mode: str = 'RGB') -> bytes:
    buf = BytesIO()
    Image.new(mode, (width, height)).save(buf, format='PNG')
    return buf.getvalue()


def test_clean_avatar_valid_png_100x100():
    raw = _make_png(100, 100)
    out = _clean_avatar(raw, 'png')
    assert out.startswith(b'\x89PNG\r\n\x1a\n')
    with Image.open(BytesIO(out)) as img:
        assert img.format == 'PNG'
        assert img.size == (100, 100)


def test_clean_avatar_rejects_width_over_4096():
    raw = _make_png(5000, 10, mode='1')
    with pytest.raises(AppError) as exc:
        _clean_avatar(raw, 'png')
    assert exc.value.status == 400
    assert exc.value.code == 'image_too_large'


def test_clean_avatar_rejects_height_over_4096():
    raw = _make_png(10, 5000, mode='1')
    with pytest.raises(AppError) as exc:
        _clean_avatar(raw, 'png')
    assert exc.value.status == 400
    assert exc.value.code == 'image_too_large'


def test_clean_avatar_rejects_pixels_over_16m():
    raw = _make_png(4001, 4000, mode='1')
    with pytest.raises(AppError) as exc:
        _clean_avatar(raw, 'png')
    assert exc.value.status == 400
    assert exc.value.code == 'image_too_large'


def test_clean_avatar_resizes_2000x2000_to_max_1024():
    raw = _make_png(2000, 2000)
    out = _clean_avatar(raw, 'png')
    with Image.open(BytesIO(out)) as img:
        assert img.format == 'PNG'
        assert max(img.size) <= 1024
        assert img.size == (1024, 1024)


def test_clean_avatar_rejects_invalid_bytes():
    with pytest.raises(AppError) as exc:
        _clean_avatar(b'not-a-valid-image', 'png')
    assert exc.value.status == 400
    assert exc.value.code == 'invalid_image'
