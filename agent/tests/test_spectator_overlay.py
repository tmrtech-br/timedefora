"""Generated images + synthetic OCR fixtures only; no console/user captures."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import pytest
from PIL import Image
from consoleagent.screen_guard import SpectatorScreenGate, spectator_overlay_verdict, PS5_SPECTATOR_REGIONS
from consoleagent.spectators import ExistingVideoSource

FIXTURES=json.loads((Path(__file__).parent/'fixtures/spectator_ps5_overlays.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('fixture',FIXTURES,ids=[f['name'] for f in FIXTURES])
def test_ps5_banner_and_chat_regions(fixture):
    image=Image.new('RGB',(1280,720),'black')
    expected=[]
    for box in PS5_SPECTATOR_REGIONS.values():
        expected.append(tuple(round(n*size) for n,size in zip(box,(1280,720,1280,720))))
    calls=[]
    class Pixels:
        size=image.size
        def crop(self,box):
            calls.append(box)
            return SimpleNamespace(box=box)
    def ocr(crop):
        key=list(PS5_SPECTATOR_REGIONS)[expected.index(crop.box)]
        return fixture['lines'] if key==fixture['region'] else []
    verdict=spectator_overlay_verdict(Pixels(),ocr)
    assert (verdict!='JOGO_ESPERADO')==fixture['blocked']
    assert calls and all(box in expected for box in calls)


def test_missing_pixels_or_ocr_failure_denies():
    assert spectator_overlay_verdict(None,lambda im:[])=='DESCONHECIDA'
    def broken(im): raise RuntimeError('synthetic OCR failure')
    assert spectator_overlay_verdict(Image.new('RGB',(640,360)),broken)=='DESCONHECIDA'
    assert spectator_overlay_verdict(Image.new('RGB',(640,360)),lambda im:'unexpected text')=='DESCONHECIDA'


def test_source_never_uses_window_capture_and_guard_off_denies():
    gate=SpectatorScreenGate()
    gate.observe('s',1,'JOGO_ESPERADO')
    link=SimpleNamespace(raw_remote_play_video=False,video_frame=lambda:pytest.fail('window capture forbidden'))
    r=SimpleNamespace(link=link,session_id='s',video_generation=1,
        _target=SimpleNamespace(platform='PS5'),cfg=SimpleNamespace(screen_guard_enabled=True),
        spectator_screen_gate=gate,spectator_overlay_gate=gate,media_allowed=lambda *a:True)
    source=ExistingVideoSource(r,'s')
    assert not source.allowed()
    with pytest.raises(PermissionError): source.frame(0)
    link.raw_remote_play_video=True
    r.cfg.screen_guard_enabled=False
    assert not ExistingVideoSource(r,'s').allowed()


def test_monitor_notification_cuts_only_spectator_and_never_resurrects_old_source(monkeypatch):
    monkeypatch.setattr('consoleagent.spectators.REVIEW_APPROVED',True)
    import threading
    import time
    from consoleagent.runtime import ConsoleRuntime
    from consoleagent.screen_guard import ScreenMonitor
    base,overlay=SpectatorScreenGate(),SpectatorScreenGate()
    pixels=Image.new('RGB',(640,360))
    link=SimpleNamespace(raw_remote_play_video=True,frame=lambda:SimpleNamespace(image=pixels),
                         video_frame=lambda:pytest.fail('Revoked source must not read a frame'))
    runtime=SimpleNamespace(link=link,session_id='s',video_generation=1,
        cfg=SimpleNamespace(screen_guard_enabled=True),_target=SimpleNamespace(platform='PS5'),
        _screen_monitor=ScreenMonitor('Synthetic game'),_screen_interrupted=False,
        _lock=threading.RLock(),_spectator_watch_until=time.monotonic()+3,
        _screen_text=lambda image=None:['Synthetic game'],spectator_screen_gate=base,
        spectator_overlay_gate=overlay,media_allowed=lambda *a:True)
    monkeypatch.setattr('consoleagent.vision.read_text',lambda image:[])
    ConsoleRuntime._poll_screen(runtime)
    source=ExistingVideoSource(runtime,'s')
    assert source.allowed()
    monkeypatch.setattr('consoleagent.vision.read_text',lambda image:['Nova mensagem'])
    ConsoleRuntime._poll_screen(runtime)
    assert not source.allowed()
    assert not runtime._screen_interrupted  # player guard policy is unchanged
    with pytest.raises(PermissionError): source.frame(0)
    monkeypatch.setattr('consoleagent.vision.read_text',lambda image:[])
    ConsoleRuntime._poll_screen(runtime)
    assert not source.allowed()


def test_closed_gate_does_not_run_extra_ocr_or_classification(monkeypatch):
    import threading
    from consoleagent.runtime import ConsoleRuntime
    from consoleagent.screen_guard import ScreenMonitor
    monkeypatch.setattr('consoleagent.spectators.REVIEW_APPROVED',False)
    runtime=SimpleNamespace(session_id='s',video_generation=1,cfg=SimpleNamespace(screen_guard_enabled=True),
        _lock=threading.RLock(),_screen_interrupted=False,_screen_monitor=ScreenMonitor('Synthetic game'),
        _screen_text=lambda:['Synthetic game'])
    monkeypatch.setattr('consoleagent.screen_guard.spectator_overlay_verdict',lambda *a:pytest.fail('Extra spectator OCR'))
    ConsoleRuntime._poll_screen(runtime)
    assert not runtime._screen_interrupted
