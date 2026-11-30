"""Orçamento virtual: leituras lentas sem console, rede ou espera real."""
from types import SimpleNamespace
import time
import pytest

from consoleagent.presence import Presence
from consoleagent.runtime import Job
from PIL import Image
from test_job_isolation import runtime, target


def setup_resume(monkeypatch, *, elapsed=30, latency=2):
    import consoleagent.runtime as module
    import consoleagent.presence as presence
    rt, link = runtime(monkeypatch)
    clock = SimpleNamespace(now=1000.0)

    def advance(seconds):
        clock.now += seconds

    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=time.sleep))
    rt.d.sleep = advance
    rt.session_id = 's1'
    rt._down_since = clock.now - elapsed
    link.start(target(), lambda _: None)
    game = {'title_id': 'CUSA00001', 'title': 'Far Cry 5', 'reconnect_timeout_seconds': 120}
    job = Job('connect', 'a', reconnect_session='s1', preparation_game=game)
    rt.job = rt._current.job = job
    names = ['Novidades', 'Far Cry 3', 'Far Cry 4', 'Far Cry 5']
    menu = SimpleNamespace(index=0, pressed=[], opened=False, reads=0)

    def slow(value):
        menu.reads += 1
        advance(latency)
        return value

    def focused(image=None):
        return slow(names[min(menu.index, 3)])

    def lines(image=None):
        return slow([names[min(menu.index, 3)], 'Iniciar'])

    def press(name, hold):
        menu.pressed.append((name, clock.now))
        if name == 'dpad_right':
            menu.index += 1
        elif name == 'cross':
            menu.opened = True

    rt.pad = SimpleNamespace(press=press)
    monkeypatch.setattr(rt, '_focused_name', focused)
    monkeypatch.setattr(rt, '_screen_text', lines)
    state = SimpleNamespace(available=True, read=lambda: slow(Presence(True, 'CUSA00001' if menu.opened else '')))
    monkeypatch.setattr(presence, 'StateReader', lambda *args: state)
    image = Image.new('RGB', (1280, 720))
    monkeypatch.setattr(link, 'frame', lambda: slow(SimpleNamespace(ok=True, image=image)))
    return rt, job, menu, clock


def test_third_icon_opens_with_two_second_presence_and_ocr_reads(monkeypatch):
    rt, job, menu, clock = setup_resume(monkeypatch)
    result = rt._resume_game(target(), job)
    assert result == 'Jogo reaberto.'
    assert [name for name, _ in menu.pressed] == ['dpad_right'] * 3 + ['cross']
    assert 12 < clock.now - 1000 < 45
    assert clock.now <= rt._down_since + 120 - 7


def test_insufficient_remaining_time_does_not_start_navigation(monkeypatch):
    rt, job, menu, clock = setup_resume(monkeypatch, elapsed=100)
    result = rt._resume_game(target(), job)
    assert not menu.pressed and not menu.reads
    assert not job.reopening_game
    assert 'insuficiente' in result
    assert clock.now == 1000


def test_anchor_consuming_budget_cannot_start_navigation(monkeypatch):
    rt, job, menu, clock = setup_resume(monkeypatch, elapsed=95)
    rt._resume_game(target(), job)
    assert not menu.pressed
    assert clock.now < rt._down_since + 120


@pytest.mark.parametrize('elapsed', [0, 80])
def test_slow_path_stops_at_own_cap_or_deadline_margin(monkeypatch, elapsed):
    rt, job, menu, clock = setup_resume(monkeypatch, elapsed=elapsed, latency=4)
    rt._resume_game(target(), job)
    limit = min(1045, rt._down_since + 120 - 8)
    assert clock.now <= limit
    assert not menu.opened
    assert all(stamp < limit for _, stamp in menu.pressed)
