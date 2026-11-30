"""Espera cancelável da âncora; relógio, vídeo e disco isolados da produção."""
import logging
from types import SimpleNamespace

import pytest
from PIL import Image

from consoleagent.runtime import Job
from test_job_isolation import runtime, target
from test_ps4_real_home import NEWS_LINES, GAME_LINES, GAME_FOCUS


def waiting_runtime(monkeypatch, *, frames):
    import consoleagent.runtime as module
    import consoleagent.presence as presence
    rt, link = runtime(monkeypatch)
    now = SimpleNamespace(value=1000.0)
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now.value, sleep=__import__('time').sleep))
    rt.d.sleep = lambda seconds: setattr(now, 'value', now.value + seconds)
    rt.session_id = 's1'
    rt._down_since = 980.0
    link.start(target(), lambda _: None)
    j = Job('connect', 'a', reconnect_session='s1', preparation_game={
        'title_id': 'CUSA00001', 'title': 'Ghost Recon Wildlands', 'reconnect_timeout_seconds': 120})
    rt.job = rt._current.job = j
    state = SimpleNamespace(shots=[], touches=[], opened=False, index=0)

    def frame():
        i = min(state.index, len(frames)-1)
        state.index += 1
        image = Image.new('RGB', (1280, 720), (i+1, 0, 0))
        state.shots.append(image)
        return SimpleNamespace(ok=True, image=image)

    def focus(image=None):
        if state.touches: return GAME_FOCUS
        if image is None: return 'Novidades'
        return frames[image.getpixel((0, 0))[0]-1][0]

    def lines(image=None):
        if state.touches: return GAME_LINES
        if image is None: return NEWS_LINES
        return frames[image.getpixel((0, 0))[0]-1][1]

    def press(name, hold):
        state.touches.append((name, now.value))
        if name == 'cross': state.opened = True

    rt.pad = SimpleNamespace(press=press, apply=lambda command: state.touches.append(('player', now.value)))
    monkeypatch.setattr(link, 'frame', frame)
    monkeypatch.setattr(rt, '_focused_name', focus)
    monkeypatch.setattr(rt, '_screen_text', lines)
    from consoleagent.presence import Presence
    monkeypatch.setattr(presence, 'StateReader', lambda *args: SimpleNamespace(
        available=True, read=lambda: Presence(True, 'CUSA00001' if state.opened else '')))
    return rt, j, state, now


def test_anchor_only_on_third_new_frame_opens_without_early_touch(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[
        ('Novidades', ['Novidades']), ('Novidades', ['Novidades', 'Store']), ('Novidades', NEWS_LINES)])
    assert rt._resume_game(target(), j) == 'Jogo reaberto.'
    assert len(state.shots) >= 3
    assert [name for name, _ in state.touches] == ['dpad_right', 'cross']
    assert state.touches[0][1] >= 1004


def test_never_ready_stops_after_window_with_safe_diagnostic(monkeypatch, caplog):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[
        ('Novidades', ['Novidades', 'Perfil Pessoa Teste'])])
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    result = rt._resume_game(target(), j)
    assert not state.touches and not j.reopening_game
    assert now.value == 1015
    assert len(state.shots) == 8
    assert 'sem navegar' in result
    assert 'event=resume.anchor_failed' in caplog.text
    assert 'attempts=8' in caplog.text and 'lines=2' in caplog.text
    assert 'width=1280 height=720' in caplog.text
    assert 'news=1' in caplog.text and 'post_prompt=0' in caplog.text
    assert 'Pessoa Teste' not in caplog.text


def test_blocked_feed_never_touches_and_logs_fixed_blocker(monkeypatch, caplog):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[
        ('Novidades', [*NEWS_LINES, 'O aplicativo será fechado'])])
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    rt._resume_game(target(), j)
    assert not state.touches and not j.reopening_game
    assert 'blocked=fechar' in caplog.text or 'blocked=sera_fechado' in caplog.text


def test_focus_leaving_anchor_aborts_without_waiting_for_later_home(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[
        ('Novidades', ['Novidades']), (GAME_FOCUS, GAME_LINES), ('Novidades', NEWS_LINES)])
    rt._resume_game(target(), j)
    assert not state.touches and not j.reopening_game
    assert len(state.shots) == 2 and now.value == 1002


def test_player_input_is_blocked_and_status_stays_down_during_wait(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[('Novidades', ['Novidades'])])
    original = rt.d.sleep
    checked = []
    def sleep(seconds):
        rt.input('s1', {'type': 'button', 'name': 'cross', 'pressed': True})
        status = rt.stream_status()
        assert not status['streaming'] and not status['reopening_game']
        checked.append(True)
        original(seconds)
    rt.d.sleep = sleep
    rt._resume_game(target(), j)
    assert checked and not state.touches


@pytest.mark.parametrize('action', ['revoke', 'stop'])
def test_revoke_or_stop_cancels_anchor_wait_immediately(monkeypatch, action):
    import threading
    import time
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'title_id': 'CUSA00001', 'title': 'Ghost Recon Wildlands',
                                     'reservation_id': 'paid', 'reconnect_timeout_seconds': 120})
    assert rt.start_session('s1')[0]
    entered = threading.Event()
    touched = []
    monkeypatch.setattr(link, 'frame', lambda: SimpleNamespace(ok=True, message='imagem', image=Image.new('RGB', (1280, 720))))
    monkeypatch.setattr(rt, '_focused_name', lambda image=None: 'Novidades')
    def text(image=None):
        entered.set()
        return ['Novidades']
    monkeypatch.setattr(rt, '_screen_text', text)
    rt.d.sleep = time.sleep  # _sleep usa Event.wait: revoke interrompe a espera de 2 s
    link.stop()
    job = rt.start_job(target(), 'connect', wait=0)
    try:
        assert entered.wait(1)
        assert not job.reopening_game
        monkeypatch.setattr(rt.pad, 'press', lambda *args: touched.append(args), raising=False)
        if action == 'stop':
            rt.retire_session('s1')  # mesma sequência da rota stream/stop
        rt.revoke('s1')
        job.thread.join(1)
        assert not job.thread.is_alive() and job.state == 'failed'
        assert not touched and not rt.streaming
    finally:
        rt.revoke('s1')
        job.thread.join(2)


def test_repeated_receiver_frame_cannot_become_a_new_anchor(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[
        ('Novidades', ['Novidades']), ('Novidades', NEWS_LINES)])
    monkeypatch.setattr(rt.link, 'last_video_at', 999.0, raising=False)
    rt._resume_game(target(), j)
    assert len(state.shots) == 8 and now.value == 1015
    assert not state.touches and not j.reopening_game


def test_one_copied_frame_supplies_both_ocr_reads(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[('Novidades', NEWS_LINES)])
    original_focus, original_text = rt._focused_name, rt._screen_text
    used = []
    def focus(image=None):
        used.append(image)
        state.shots[-1].paste((255, 255, 255), (0, 0, 1280, 720))
        return original_focus(image)
    def text(image=None):
        assert image is used[0]
        assert image.getpixel((0, 0)) == (1, 0, 0)
        return original_text(image)
    monkeypatch.setattr(rt, '_focused_name', focus)
    monkeypatch.setattr(rt, '_screen_text', text)
    # Só valida a janela da âncora; o fluxo seguinte continua coberto pelos demais testes.
    import consoleagent.standard_flow as flow
    monkeypatch.setattr(flow, 'resume_game', lambda *args, **kwargs: True)
    assert rt._resume_game(target(), j) == 'Jogo reaberto.'
    assert len(state.shots) == 1


def test_full_job_returns_control_after_anchor_timeout(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[('Novidades', ['Novidades'])])
    monkeypatch.setattr(rt, '_bringup', lambda *args: 'Vídeo conectado.')
    rt.pad.reset = lambda: None
    rt.pad.close = lambda: None
    monkeypatch.setattr(rt.link, 'new_pad', lambda: SimpleNamespace(
        reset=lambda: None, apply=lambda command: state.touches.append(('player', now.value))))
    rt._run(target(), j, {})
    assert j.state == 'ok' and now.value == 1015
    assert not state.touches and rt.stream_status()['streaming']
    assert not rt.stream_status()['reopening_game']
    rt.input('s1', {'type': 'button', 'name': 'cross', 'pressed': True})
    assert state.touches == [('player', 1015)]


def test_anchor_arriving_without_navigation_budget_never_touches(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[
        ('Novidades', ['Novidades']), ('Novidades', ['Novidades']), ('Novidades', NEWS_LINES)])
    rt._down_since = 905  # orçamento termina em 1017, preservando os 8 s da API
    result = rt._resume_game(target(), j)
    assert now.value == 1004 and not state.touches and not j.reopening_game
    assert 'sem navegar' in result


def test_temporary_blocker_must_disappear_before_any_touch(monkeypatch):
    rt, j, state, now = waiting_runtime(monkeypatch, frames=[
        ('Novidades', [*NEWS_LINES, 'O aplicativo será fechado']), ('Novidades', NEWS_LINES)])
    assert rt._resume_game(target(), j) == 'Jogo reaberto.'
    assert [name for name, _ in state.touches] == ['dpad_right', 'cross']
    assert state.touches[0][1] == 1002
