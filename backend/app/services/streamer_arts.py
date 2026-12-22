"""Card 499: artes de divulgação do streamer, geradas no servidor com o cupom preenchido."""
from __future__ import annotations

import io
import zipfile
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ASSETS = Path(__file__).resolve().parent.parent / 'assets'
BG, PANEL = (11, 9, 24), (20, 17, 39)
TEXT, MUTED = (244, 240, 255), (169, 162, 195)
PURPLE, CYAN = (177, 60, 255), (41, 214, 240)
SITE = 'timedefora.com.br'
TAGLINE = 'Jogue em console de verdade, pela internet'

# nome do arquivo -> (rótulo, largura, altura, área útil onde o texto fica). O banner respeita a área segura
# central do YouTube (1546x423 em 2560x1440), que também cobre os cortes de Twitch e Kick.
KINDS: dict[str, tuple[str, int, int, tuple[int, int]]] = {
    'rodape': ('Rodapé da transmissão', 1920, 150, (1860, 126)),
    'tela-cheia': ('Tela cheia', 1920, 1080, (1640, 920)),
    'banner-canal': ('Banner do canal', 2560, 1440, (1500, 410)),
    'vertical': ('Vertical (stories, shorts)', 1080, 1920, (940, 1500)),
    'quadrado': ('Quadrado (feed)', 1080, 1080, (940, 940)),
}


@lru_cache(maxsize=64)
def _font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(ASSETS / 'fonts' / f'Poppins-{weight}.ttf'), size)


def _fit(draw, text: str, weight: str, size: int, width: int) -> ImageFont.FreeTypeFont:
    font = _font(weight, size)
    while size > 10 and draw.textlength(text, font=font) > width:
        size -= 2
        font = _font(weight, size)
    return font


def _background(width: int, height: int) -> Image.Image:
    # Brilhos desenhados em miniatura e ampliados: mesmo visual, sem desfoque caro em tela grande.
    small = (max(2, width // 10), max(2, height // 10))
    base = Image.new('RGB', small, BG)
    glow = base.copy()
    draw = ImageDraw.Draw(glow)
    w, h = small
    r = max(w, h) // 3
    draw.ellipse((-r, -r, r, r), fill=(92, 28, 150))
    draw.ellipse((w - r, h - r, w + r, h + r), fill=(14, 90, 120))
    glow = glow.filter(ImageFilter.GaussianBlur(max(2, r // 2)))
    return glow.resize((width, height), Image.Resampling.BICUBIC)


def _logo(size: int) -> Image.Image:
    with Image.open(ASSETS / 'brand' / 'brand-icon.png') as icon:
        return icon.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)


def _center(draw, cx: int, y: int, text: str, font, fill) -> None:
    draw.text((cx, y), text, font=font, fill=fill, anchor='ma')


def _code_box(draw, box: tuple[int, int, int, int], code: str, size: int) -> None:
    x0, y0, x1, y1 = box
    radius = max(8, (y1 - y0) // 5)
    draw.rounded_rectangle(box, radius=radius, fill=PANEL, outline=PURPLE, width=max(3, (y1 - y0) // 24))
    font = _fit(draw, code, 'ExtraBold', size, x1 - x0 - radius * 2)
    draw.text(((x0 + x1) // 2, (y0 + y1) // 2), code, font=font, fill=TEXT, anchor='mm')


def _footer(image: Image.Image, code: str, discount: str, valid: str) -> None:
    draw = ImageDraw.Draw(image)
    width, height = image.size
    draw.rectangle((0, 0, width, 4), fill=PURPLE)
    image.paste(_logo(112), (30, 21), _logo(112))
    draw.text((162, 30), 'TIME DE FORA', font=_font('ExtraBold', 40), fill=TEXT)
    draw.text((162, 86), SITE, font=_font('Medium', 30), fill=CYAN)
    draw.text((560, 75), 'Use o cupom', font=_font('Medium', 36), fill=MUTED, anchor='lm')
    _code_box(draw, (810, 22, 1350, 128), code, 62)
    text = discount.upper()
    draw.text((1400, 58 if valid else 75), text, font=_fit(draw, text, 'ExtraBold', 54, 490), fill=CYAN, anchor='lm')
    if valid:
        draw.text((1400, 110), valid, font=_fit(draw, valid, 'Medium', 28, 490), fill=MUTED, anchor='lm')


def _banner(image: Image.Image, area: tuple[int, int], code: str, discount: str, valid: str) -> None:
    draw = ImageDraw.Draw(image)
    w, h = area
    x, y = (image.width - w) // 2, (image.height - h) // 2
    left = w * 46 // 100
    cx = x + left // 2
    logo = _logo(170)
    image.paste(logo, (cx - 85, y + 20), logo)
    _center(draw, cx, y + 205, 'TIME DE FORA', _fit(draw, 'TIME DE FORA', 'ExtraBold', 76, left), TEXT)
    _center(draw, cx, y + 310, TAGLINE, _fit(draw, TAGLINE, 'Medium', 34, left), MUTED)
    right = w - left - 60
    rx = x + left + 60 + right // 2
    draw.line((x + left + 30, y + 30, x + left + 30, y + h - 30), fill=PURPLE, width=4)
    _center(draw, rx, y + 8, 'CUPOM', _font('Medium', 36), MUTED)
    _code_box(draw, (rx - right // 2, y + 62, rx + right // 2, y + 212), code, 100)
    _center(draw, rx, y + 232, discount.upper(), _fit(draw, discount.upper(), 'ExtraBold', 70, right), CYAN)
    footer = f'{valid} · {SITE}' if valid else SITE
    _center(draw, rx, y + 345, footer, _fit(draw, footer, 'Medium', 34, right), TEXT)


def _stack(image: Image.Image, area: tuple[int, int], code: str, discount: str, valid: str) -> None:
    draw = ImageDraw.Draw(image)
    w, h = area
    cx = image.width // 2
    narrow = image.width <= 1080
    # Alturas de referência de cada bloco; a escala acompanha a área útil do formato.
    scale = min(h / 940, w / (940 if narrow else 1400))
    scale = min(scale, 1.15)

    def s(value: int) -> int:
        return int(value * scale)

    y = (image.height - s(900)) // 2
    logo = _logo(s(210))
    image.paste(logo, (cx - logo.width // 2, y), logo)
    _center(draw, cx, y + s(225), 'TIME DE FORA', _fit(draw, 'TIME DE FORA', 'ExtraBold', s(96), w), TEXT)
    _center(draw, cx, y + s(345), TAGLINE, _fit(draw, TAGLINE, 'Medium', s(40), w), MUTED)
    _center(draw, cx, y + s(440), 'USE O CUPOM', _font('Medium', s(40)), MUTED)
    half = min(w, s(900)) // 2
    _code_box(draw, (cx - half, y + s(505), cx + half, y + s(675)), code, s(120))
    _center(draw, cx, y + s(700), discount.upper(), _fit(draw, discount.upper(), 'ExtraBold', s(90), w), CYAN)
    if valid:
        _center(draw, cx, y + s(815), valid, _fit(draw, valid, 'Medium', s(34), w), MUTED)
    _center(draw, cx, y + s(865), SITE, _fit(draw, SITE, 'Bold', s(44), w), TEXT)


def render(kind: str, code: str, discount: str, valid: str = '') -> bytes:
    _, width, height, area = KINDS[kind]
    image = _background(width, height)
    if kind == 'rodape':
        _footer(image, code, discount, valid)
    elif kind == 'banner-canal':
        _banner(image, area, code, discount, valid)
    else:
        _stack(image, area, code, discount, valid)
    out = io.BytesIO()
    image.save(out, 'PNG', optimize=False, compress_level=6)
    return out.getvalue()


def filename(kind: str, code: str) -> str:
    _, width, height, _ = KINDS[kind]
    return f'timedefora-{code.lower()}-{kind}-{width}x{height}.png'


def pack(code: str, discount: str, valid: str = '') -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for kind in KINDS:
            archive.writestr(filename(kind, code), render(kind, code, discount, valid))
    return out.getvalue()
