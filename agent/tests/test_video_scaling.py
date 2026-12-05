"""MEL-0078: fontes reais, com captura/console substituídos por quadros offline."""
from types import SimpleNamespace as NS

import av
import numpy as np
import pytest
from PIL import Image

from consoleagent import winutil
from consoleagent.links import ChiakiLink, DirectLink, PsnLink
from consoleagent.webrtc import make_link_video_track, make_video_track


@pytest.mark.parametrize('capture', ['printwindow', 'mss', 'pillow'])
def test_chiaki_window_1080p_uses_output_limit_and_filter(monkeypatch, capture):
    # Listras de um pixel: salto de pixels apaga todas as colunas brancas.
    rgb = np.zeros((1080, 1920, 3), dtype=np.uint8)
    rgb[:, 1::2] = 255
    monkeypatch.setattr(winutil, 'main_window', lambda pid: NS(rect=(0, 0, 1920, 1080)))
    monkeypatch.setattr(winutil, 'grab_window_rgb', lambda w: rgb if capture == 'printwindow' else None)
    monkeypatch.setattr(winutil, 'grab_rgb', lambda rect: rgb if capture == 'mss' else None)
    monkeypatch.setattr(winutil, 'grab', lambda rect: Image.fromarray(rgb))
    link = ChiakiLink('offline')
    link.driver = NS(running=True, pid=1)
    track = make_link_video_track(link)
    frame, real = track._grab()
    assert real
    assert (frame.width, frame.height) == (1280, 720)
    pixels = frame.to_ndarray(format='rgb24')
    assert 100 < pixels.mean() < 155
    assert pixels.min() > 0 and pixels.max() < 255
    track.stop()


@pytest.mark.parametrize('kind,limit,expected', [
    (DirectLink, 1280, (1280, 720)),
    (PsnLink, 1280, (1280, 720)),
    (PsnLink, 1920, (1920, 1080)),
])
def test_native_decoded_sources_do_not_subsample(kind, limit, expected):
    link = kind()
    link.receiver = NS(latest_video=av.VideoFrame(1920, 1080, 'yuv420p'))
    if isinstance(link, PsnLink):
        link._ps5_1080p = limit == 1920
        link._video_platform = 'PS5'
    # Mantém o produtor real video_frame e a propriedade video_max_width.
    source = NS(running=True, video_frame=link.video_frame,
                video_max_width=getattr(link, 'video_max_width', 0))
    track = make_link_video_track(source)
    frame, real = track._grab()
    assert real and (frame.width, frame.height) == expected
    track.stop()


@pytest.mark.parametrize('width,height,expected', [
    (1280, 720, (1280, 720)), (641, 361, (640, 360)),
    (2560, 1440, (1280, 720)), (1920, 1200, (1280, 800)),
])
def test_ndarray_dimensions(width, height, expected):
    rgb = np.full((height, width, 3), 70, dtype=np.uint8)
    track = make_video_track(lambda: rgb)
    frame, real = track._grab()
    assert real and (frame.width, frame.height) == expected
    assert np.all(frame.to_ndarray(format='rgb24') == 70)
    track.stop()
