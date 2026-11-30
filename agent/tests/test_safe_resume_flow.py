"""OCR/presença sintéticos; nenhum roteiro livre ou console físico é acionado."""
import pytest
from PIL import Image
from types import SimpleNamespace

from consoleagent.presence import Presence
from consoleagent.standard_flow import resume_game
from consoleagent.vision import ps4_home_screen
from test_job_isolation import runtime, target


class Menu:
    def __init__(self, names, *, title='', online=True, dialog=False):
        self.names, self.index, self.pressed = names, 0, []
        self.title, self.online, self.dialog = title, online, dialog
        self.available = True

    def name(self):
        return self.names[min(self.index, len(self.names) - 1)]

    def lines(self):
        return [self.name(), 'Iniciar', 'Fechar aplicativo' if self.dialog else 'Visão geral']

    def read(self):
        return Presence(self.online, self.title)

    def press(self, name, hold):
        self.pressed.append(name)
        if name == 'dpad_right':
            self.index += 1
        elif name == 'cross':
            self.title = 'CUSA00001'


def run(menu, **kwargs):
    return resume_game(menu, menu, lambda: True, 'CUSA00001', target='Far Cry 5',
                       read_name=menu.name, read_screen=menu.lines, sleep=lambda _: None,
                       check=lambda: None, **kwargs)


def test_home_can_open_only_expected_tile_once():
    menu = Menu(['Novidades', 'Far Cry 4', 'Far Cry 5'])
    assert run(menu)
    assert menu.pressed == ['dpad_right', 'dpad_right', 'cross']


@pytest.mark.parametrize('menu', [
    Menu(['Far Cry 5']),  # jogo já na tela/foco incerto não é menu confirmado
    Menu(['Carregando']),
    Menu(['Novidades'], title='CUSA99999'),
    Menu(['Novidades'], online=False),
    Menu(['Novidades'], online=None),
    Menu(['Novidades'], dialog=True),
])
def test_uncertain_game_other_app_profile_or_dialog_never_navigates(menu):
    assert not run(menu)
    assert not menu.pressed


def test_lost_home_signature_stops_without_confirmation():
    menu = Menu(['Novidades', 'Diálogo desconhecido'])
    original = menu.lines
    menu.lines = lambda: original() if menu.index == 0 else ['Diálogo desconhecido']
    assert not run(menu)
    assert menu.pressed == ['dpad_right']


def test_stuck_menu_does_not_retry():
    menu = Menu(['Novidades'])
    assert not run(menu)
    assert menu.pressed == ['dpad_right']


@pytest.mark.parametrize('focus,lines', [
    ('Novidades', ['Novidades']),
    ('Novidades', ['Novidades', 'Iniciar', 'O aplicativo será fechado']),
    ('Novidades', ['Novidades', 'Iniciar', 'Selecionar usuário']),
    ('', ['Novidades', 'Iniciar']),
])
def test_home_requires_positive_signature_without_destructive_dialog(focus, lines):
    assert not ps4_home_screen(focus, lines, anchor=True)


def test_runtime_unknown_screen_never_uses_free_script(monkeypatch):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'launch': {'steps': ['ps', 'cross']}, 'reservation_id': 'paid',
                                     'title_id': 'CUSA00001', 'title': 'Far Cry 5', 'reconnect_timeout_seconds': 120})
    assert rt.start_session('s1')[0]
    monkeypatch.setattr(rt, '_focused_name', lambda image=None: 'Far Cry 5')
    monkeypatch.setattr(rt, '_screen_text', lambda image=None: ['Far Cry 5'])
    monkeypatch.setattr(link, 'frame', lambda: SimpleNamespace(ok=True, message='imagem', image=Image.new('RGB', (1280, 720))))
    monkeypatch.setattr(rt, '_open_game', lambda *args: pytest.fail('Roteiro livre durante a partida'))
    link.stop()
    try:
        job = rt.start_job(target(), 'connect')
        assert job.state == 'ok' and rt.stream_status()['streaming']
        assert 'sem navegar' in job.message
    finally:
        rt.revoke('s1')


def test_runtime_opening_error_with_video_returns_control(monkeypatch):
    import consoleagent.standard_flow as flow
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid', 'title_id': 'CUSA00001',
                                     'title': 'Far Cry 5', 'reconnect_timeout_seconds': 120})
    assert rt.start_session('s1')[0]
    monkeypatch.setattr(rt, '_focused_name', lambda image=None: 'Novidades')
    monkeypatch.setattr(rt, '_screen_text', lambda image=None: ['Novidades', 'Iniciar'])
    monkeypatch.setattr(link, 'frame', lambda: SimpleNamespace(ok=True, message='imagem', image=Image.new('RGB', (1280, 720))))
    def fail(*args, **kwargs):
        raise RuntimeError('Falha simulada')
    monkeypatch.setattr(flow, 'resume_game', fail)
    link.stop()
    try:
        job = rt.start_job(target(), 'connect')
        assert job.state == 'ok' and rt.stream_status()['streaming']
        assert 'devolvidos' in job.message
    finally:
        rt.revoke('s1')


@pytest.mark.parametrize('cancel', [False, True])
def test_slow_ocr_cannot_hold_player_or_prevent_revoke(monkeypatch, cancel):
    import threading
    import time
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid', 'title_id': 'CUSA00001',
                                     'title': 'Far Cry 5', 'reconnect_timeout_seconds': 120})
    assert rt.start_session('s1')[0]
    entered, release = threading.Event(), threading.Event()
    def slow(image=None):
        entered.set()
        assert release.wait(3)
        return 'Novidades'
    monkeypatch.setattr(rt, '_focused_name', slow)
    monkeypatch.setattr(link, 'frame', lambda: SimpleNamespace(ok=True, message='imagem', image=Image.new('RGB', (1280, 720))))
    link.stop()
    rt.stream_status()
    # Escala o teto para testar expiração/cancelamento sem esperar 45 s reais.
    monkeypatch.setattr(rt, 'REOPEN_LIMIT', .2)
    monkeypatch.setattr(rt, 'REOPEN_MIN_START', .1)
    rt._down_since = time.monotonic()
    job = rt.start_job(target(), 'connect', wait=0)
    try:
        assert entered.wait(1)
        if cancel:
            rt.revoke('s1')
        job.thread.join(1)
        assert not job.thread.is_alive()
        assert job.state == ('failed' if cancel else 'ok')
        assert rt.streaming is not cancel
    finally:
        release.set()
        job.thread.join(3)
        rt.revoke('s1')
