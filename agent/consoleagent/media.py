"""Medições REAIS de imagem e áudio da janela do chiaki-ng (nada é estimado ou inventado).

- Imagem: captura a área da janela e mede brilho médio e variação; tela preta/uniforme = sem vídeo.
  Duas capturas seguidas medem se a imagem muda (movimento).
- Áudio: lê o medidor de pico do Windows para a sessão de áudio do processo do chiaki-ng (biblioteca pycaw).
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from . import winutil

BLACK_MEAN, FLAT_STD = 8.0, 3.0
# Tela quase preta com poucos pixels claros (ex.: chiaki-ng ainda conectando, cursor/ícone) não é imagem do console.
NEAR_BLACK_MEAN, NEAR_BLACK_STD = 12.0, 10.0


def _is_black(mean: float, std: float) -> bool:
    return mean < 4.0 or (mean < BLACK_MEAN and std < FLAT_STD) or (mean < NEAR_BLACK_MEAN and std < NEAR_BLACK_STD)


@dataclass
class Frame:
    ok: bool
    message: str
    mean: float | None = None
    std: float | None = None
    size: tuple[int, int] | None = None
    image: object = None

    def to_dict(self) -> dict:
        return {'ok': self.ok, 'mean': self.mean, 'std': self.std, 'size': self.size}


def frame(pid: int | None) -> Frame:
    w = winutil.main_window(pid)
    if not w:
        return Frame(False, 'Janela do chiaki-ng não encontrada (fechada ou minimizada).')
    arr = winutil.capture_window(w)          # conteúdo da própria janela (não pega janelas por cima)
    if arr is None:
        return Frame(False, 'Captura indisponível: instale Pillow/numpy (pip install -r requirements.txt).')
    from PIL import Image, ImageStat
    g = Image.fromarray(arr).convert('L')
    st = ImageStat.Stat(g)
    mean, std = round(st.mean[0], 1), round(st.stddev[0], 1)
    if _is_black(mean, std):
        return Frame(False, f'Imagem preta ({w.size[0]}×{w.size[1]}): o console ainda não está transmitindo.', mean, std, w.size, g)
    if std < FLAT_STD:
        return Frame(False, f'Imagem uniforme ({w.size[0]}×{w.size[1]}, brilho {mean}): sem conteúdo do console.', mean, std, w.size, g)
    return Frame(True, f'Imagem recebida ({w.size[0]}×{w.size[1]}, brilho {mean}, variação {std}).', mean, std, w.size, g)


def frame_from_luma(luma, size: tuple[int, int]) -> Frame:
    """Mesma regra de frame(), a partir do plano de brilho de um quadro decodificado (Remote Play direto)."""
    import numpy as np
    from PIL import Image
    arr = np.asarray(luma, dtype='float32')
    mean, std = round(float(arr.mean()), 1), round(float(arr.std()), 1)
    img = Image.fromarray(np.clip(arr, 0, 255).astype('uint8'), 'L')
    w, h = size
    if _is_black(mean, std):
        return Frame(False, f'Imagem preta ({w}×{h}): o console ainda não está transmitindo.', mean, std, size, img)
    if std < FLAT_STD:
        return Frame(False, f'Imagem uniforme ({w}×{h}, brilho {mean}): sem conteúdo do console.', mean, std, size, img)
    return Frame(True, f'Imagem recebida do console ({w}×{h}, brilho {mean}, variação {std}).', mean, std, size, img)


def motion(a: Frame, b: Frame, region: tuple[float, float, float, float] | None = None,
           *, edges: bool = False, light_text: bool = False, strokes: bool = False) -> float | None:
    """Diferença média, opcionalmente num recorte proporcional (0 = imagem parada)."""
    if a.image is None or b.image is None or a.image.size != b.image.size:
        return None
    from PIL import ImageChops, ImageFilter, ImageStat
    first, second = a.image, b.image
    if region is not None:
        left, top, right, bottom = region
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            return None
        w, h = first.size
        box = (int(left * w), int(top * h), int(right * w), int(bottom * h))
        if box[0] == box[2] or box[1] == box[3]:
            return None
        first, second = first.crop(box), second.crop(box)
    if light_text:
        # Retorno PS5: arte escura pode mudar sem alterar o texto do título.
        # A máscara inicial precisa conter texto claro e fundo com contraste;
        # menos de 0,1% de pixels claros é ruído, mais de 99% é um recorte claro uniforme.
        def mask(image):
            gray = image.convert('L')
            bright = gray.point(lambda value: 255 if value > 170 else 0)
            if not strokes:
                return bright
            # Só traço fino (letra): arte clara e lisa do fundo animado passa de 170,
            # mas some na abertura morfológica e não conta como texto.
            opened = gray.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
            thin = ImageChops.subtract(gray, opened).point(lambda value: 255 if value > 50 else 0)
            return ImageChops.darker(bright, thin)

        first, second = mask(first), mask(second)
        # Com strokes, as duas capturas precisam ter título: tela que apagou não é movimento.
        for checked in (first, second) if strokes else (first,):
            if not 0.001 <= ImageStat.Stat(checked).mean[0] / 255 <= 0.99:
                return None
    elif edges:
        # Contornos da seleção/texto, em vez da luminosidade do fundo animado.
        # FIND_EDGES preserva a borda externa; descartá-la evita medir essa luminosidade.
        if first.width < 3 or first.height < 3:
            return None
        inner = (1, 1, first.width - 1, first.height - 1)
        first = first.convert('L').filter(ImageFilter.FIND_EDGES).crop(inner)
        second = second.convert('L').filter(ImageFilter.FIND_EDGES).crop(inner)
    return round(ImageStat.Stat(ImageChops.difference(first, second)).mean[0], 2)


def audio_peak(pid: int | None, seconds: float = 1.5) -> tuple[float | None, str]:
    """Maior pico de áudio (0–1) do processo no período. None = não foi possível medir."""
    if not pid or not winutil.IS_WIN:
        return None, 'Medição de áudio indisponível (processo não encontrado ou sistema não Windows).'
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    except ImportError:
        return None, 'Medição de áudio indisponível: instale o pycaw (pip install pycaw).'
    comtypes.CoInitialize()
    try:
        meters = []
        for s in AudioUtilities.GetAllSessions():
            if s.Process and s.Process.pid == pid:
                meters.append(s._ctl.QueryInterface(IAudioMeterInformation))
        if not meters:
            return 0.0, 'O chiaki-ng ainda não abriu uma saída de áudio.'
        peak, end = 0.0, time.monotonic() + seconds
        while time.monotonic() < end:
            peak = max(peak, *(m.GetPeakValue() for m in meters))
            time.sleep(0.05)
        peak = round(float(peak), 3)
        return peak, ('Áudio presente' if peak > 0.001 else 'Silêncio') + f' (pico {peak}).'
    except Exception as e:
        return None, f'Falha ao medir o áudio: {e}'
    finally:
        comtypes.CoUninitialize()
