"""Gera o arquivo .ico multi-tamanho do Painel Time de Fora em agent/painel/assets/painel.ico.

Reproduz a logo do cartucho Time de Fora (frontend/src/lib/brand-icon.tsx) nos tamanhos
16, 24, 32, 48, 64, 128 e 256 px para barra de tarefas, atalho e pesquisa do Windows.
"""
from __future__ import annotations

from pathlib import Path

SIZES = [16, 24, 32, 48, 64, 128, 256]
DEFAULT_OUT = Path(__file__).resolve().parent / 'painel' / 'assets' / 'painel.ico'

BG_COLOR = (11, 9, 24, 255)      # #0b0918
FG_COLOR = (215, 91, 255, 255)   # #d75bff


def render_brand_image(size: int = 512):
    """Renderiza a logo do cartucho Time de Fora em RGBA usando Pillow."""
    from PIL import Image, ImageDraw

    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    s = size / 48.0

    # Fundo arredondado (#0b0918, rx=10 no viewBox 48x48)
    draw.rounded_rectangle([0, 0, size - 1, size - 1], radius=10 * s, fill=BG_COLOR)

    # Contorno do cartucho: M14 6h20a3 3 0 0 1 3 3v25h-3v6H14v-6h-3V9a3 3 0 0 1 3-3Z
    w_outer = max(1, round(2.6 * s))
    cartridge_pts = [
        (14 * s, 6 * s), (34 * s, 6 * s), (37 * s, 9 * s), (37 * s, 34 * s),
        (34 * s, 34 * s), (34 * s, 40 * s), (14 * s, 40 * s), (14 * s, 34 * s),
        (11 * s, 34 * s), (11 * s, 9 * s), (14 * s, 6 * s),
    ]
    draw.line(cartridge_pts, fill=FG_COLOR, width=w_outer, joint='curve')

    # Linha superior: M16 11h16
    w_thin = max(1, round(1.8 * s))
    draw.line([(16 * s, 11 * s), (32 * s, 11 * s)], fill=FG_COLOR, width=w_thin)

    # Tela/etiqueta interna: rect x=15 y=16 w=18 h=13
    w_mid = max(1, round(2.0 * s))
    draw.rounded_rectangle([15 * s, 16 * s, 33 * s, 29 * s], radius=1.5 * s, outline=FG_COLOR, width=w_mid)

    # Direcional (cruz): M19.5 20.5v4 M17.5 22.5h4
    draw.line([(19.5 * s, 20.5 * s), (19.5 * s, 24.5 * s)], fill=FG_COLOR, width=w_thin)
    draw.line([(17.5 * s, 22.5 * s), (21.5 * s, 22.5 * s)], fill=FG_COLOR, width=w_thin)

    # Botões: (27, 21.5) e (29.5, 24), r=1
    for cx, cy in ((27 * s, 21.5 * s), (29.5 * s, 24 * s)):
        r = max(1.0, 1.2 * s)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=FG_COLOR)

    return img


def gerar_icone(out_path: Path = DEFAULT_OUT) -> Path:
    """Gera o arquivo .ico multi-tamanho no caminho informado."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base = render_brand_image(512)
    base.save(out_path, format='ICO', sizes=[(sz, sz) for sz in SIZES])
    return out_path


if __name__ == '__main__':
    destino = gerar_icone()
    print(f'Icone gerado em: {destino}')
