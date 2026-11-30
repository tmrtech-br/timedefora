"""Retomada segura: job único, vídeo/controle retidos e cancelamento sem hardware."""
import threading
import time

import pytest

from test_job_isolation import runtime, target


def test_reconnect_keeps_status_and_input_blocked_until_reopen_finishes(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    game = {'slug': 'a', 'title_id': 'CUSA00001', 'reservation_id': 'paid'}
    rt.start_job(target(), 'prepare', game)
    assert rt.start_session('s1')[0]
    entered, release = threading.Event(), threading.Event()
    def resume(t, j):
        assert j.preparation_game == game
        rt.ensure_pad()
        j.reopening_game = True
        entered.set()
        assert release.wait(3)
        rt._check_cancelled()
        return 'Jogo reaberto.'
    monkeypatch.setattr(rt, '_resume_game', resume, raising=False)
    link.stop()
    rt.stream_status()
    job = rt.start_job(target(), 'connect', wait=0)
    try:
        assert entered.wait(1)
        assert rt.start_job(target(), 'connect', wait=0) is job
        status = rt.stream_status()
        assert not status['streaming'] and status['reopening_game']
        pad = rt.pad
        applied = []
        monkeypatch.setattr(pad, 'apply', lambda command: applied.append(command), raising=False)
        rt.input('s1', {'type': 'button', 'name': 'cross', 'pressed': True})
        assert not applied
        assert rt.pad is pad  # consulta/input não fecham o controle usado pelo roteiro
        release.set()
        job.thread.join(2)
        assert job.state == 'ok' and rt.stream_status()['streaming']
        assert not rt.stream_status()['reopening_game']
    finally:
        release.set()
        job.thread.join(3)
        rt.revoke('s1')


@pytest.mark.parametrize('action', ['revoke', 'retire'])
def test_reopen_cannot_publish_after_session_end(monkeypatch, action):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert rt.start_session('s1')[0]
    entered = threading.Event()
    def resume(t, j):
        entered.set()
        while True:
            rt._sleep(.01)
            time.sleep(.001)
    monkeypatch.setattr(rt, '_resume_game', resume, raising=False)
    link.stop()
    job = rt.start_job(target(), 'connect', wait=0)
    try:
        assert entered.wait(1)
        if action == 'revoke':
            rt.revoke('s1')
        else:
            rt.retire_session('s1')
        job.thread.join(2)
        assert not job.thread.is_alive() and job.state == 'failed'
        assert not rt.streaming
    finally:
        rt.revoke('s1')
