"""Reconectar antes da sessão precisa voltar a confirmar o jogo, não apenas a imagem."""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_job_isolation import runtime, target


def test_ready_paid_reconnect_reprepares_game_before_reporting_ready(monkeypatch):
    rt, link = runtime(monkeypatch)
    physical = {'game': 'menu'}
    original_start = link.start
    def start(t, sleep):
        physical['game'] = 'menu'  # console voltou ao menu após perda de conexão/repouso
        return original_start(t, sleep)
    monkeypatch.setattr(link, 'start', start)
    opened = []
    entered, release = threading.Event(), threading.Event()
    def opening(t, j, game):
        opened.append(game.copy())
        if len(opened) == 2:
            entered.set()
            assert release.wait(3)
        physical['game'] = game['slug']
        rt.ready_game = game['slug']
        return 'jogo confirmado'
    monkeypatch.setattr(rt, '_open_game', opening)
    game = {'slug': 'a', 'title_id': 'CUSA00001', 'launch': {'steps': ['cross']}, 'reservation_id': 'paid'}
    assert rt.start_job(target(), 'prepare', game).state == 'ok'
    link.stop()
    reconnect = rt.start_job(target(), 'connect', wait=0)
    try:
        assert entered.wait(1), 'Reconexão não voltou a preparar o jogo da reserva paga'
        assert reconnect.state == 'running' and physical['game'] == 'menu'
        assert not rt.start_session('s1')[0]
        assert rt.start_job(target(), 'prepare', {'slug': 'b', 'force': True}, wait=0).step == 'ocupado'
        release.set()
        reconnect.thread.join(2)
        assert reconnect.state == 'ok' and physical['game'] == 'a'
        assert rt.ready_game == 'a' and rt.ready_identity == reconnect.identity
        assert opened == [game, game] and reconnect.reservation_id == 'paid' and reconnect.is_protected()
    finally:
        release.set()
        reconnect.thread.join(3)


def test_active_player_reconnect_does_not_run_game_script(monkeypatch):
    rt, link = runtime(monkeypatch)
    opened = []
    def opening(t, j, game):
        opened.append(True)
        rt.ready_game = game['slug']
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opening)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert rt.start_session('s1')[0]
    link.stop()
    reconnect = rt.start_job(target(), 'connect')
    assert reconnect.state == 'ok' and rt.session_id == 's1'
    assert opened == [True] and rt.streaming
