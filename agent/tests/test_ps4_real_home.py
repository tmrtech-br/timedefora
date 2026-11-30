"""OCR pt-BR real anonimizado, sem copiar capturas ou nomes de perfil.

Fonte: flow-20261130-163129/{16-163200,17-163201}-dpad_right.png.
Mesmos recorte, RGBA e resize PIL do agente; Windows.Media.Ocr pt-BR.
Só linhas públicas foram preservadas; demais linhas foram omitidas em memória.
"""
import pytest

from consoleagent.presence import Presence
from consoleagent.standard_flow import names_match, resume_game
from consoleagent.vision import ps4_home_screen


NEWS_FOCUS = 'Novidades'
NEWS_LINES = ['Store', 'o', 'Novidades', 'O que você anda fazendo?']
GAME_FOCUS = "Tom Clancy's Ghost Recon@ Wildlanc"
GAME_LINES = ['o', 'Iniciar', GAME_FOCUS]
EXPECTED_GAME = 'Ghost Recon Wildlands'


def test_real_news_feed_is_anchor_without_action_label():
    assert ps4_home_screen(NEWS_FOCUS, NEWS_LINES, anchor=True)
    assert ps4_home_screen(NEWS_FOCUS, NEWS_LINES)


def test_real_game_tile_has_action_and_ocr_name_matches_contracted_game():
    assert ps4_home_screen(GAME_FOCUS, GAME_LINES)
    assert not ps4_home_screen(GAME_FOCUS, GAME_LINES, anchor=True)
    assert names_match(GAME_FOCUS, EXPECTED_GAME)


def test_real_ocr_path_opens_first_game_once():
    class Menu:
        available = True
        index = 0
        pressed = []
        title = ''

        def read(self):
            return Presence(True, self.title)

        def press(self, button, hold):
            self.pressed.append(button)
            if button == 'dpad_right': self.index = 1
            if button == 'cross': self.title = 'CUSA00001'

        def focus(self):
            return GAME_FOCUS if self.index else NEWS_FOCUS

        def lines(self):
            return GAME_LINES if self.index else NEWS_LINES

    menu = Menu()
    assert resume_game(menu, menu, lambda: True, 'CUSA00001', target=EXPECTED_GAME,
                       read_name=menu.focus, read_screen=menu.lines, sleep=lambda _: None,
                       check=lambda: None)
    assert menu.pressed == ['dpad_right', 'cross']


@pytest.mark.parametrize('dialog', [
    'Fechar aplicativo', 'O aplicativo será fechado', 'Excluir', 'Sair',
    'Selecionar usuário', 'Seja bem-vindo', 'Switch user', 'Welcome',
    'Seleção de usuário', 'Selecione um usuário', 'Quem está usando este controle?',
])
def test_real_feed_cannot_override_dialog_or_profile_block(dialog):
    assert not ps4_home_screen(NEWS_FOCUS, [*NEWS_LINES, dialog], anchor=True)
    assert not ps4_home_screen(GAME_FOCUS, [*GAME_LINES, dialog])


@pytest.mark.parametrize('lines', [
    ['Novidades'],
    ['Novidades', 'Store'],
    ['Novidades', 'O que você anda fazendo?'],
    ['Novidades', 'Tendências'],
    ['Novidades', 'Jogadores que você talvez conheça'],
    ['Store', 'O que você anda fazendo?'],
])
def test_partial_feed_signature_is_uncertain(lines):
    assert not ps4_home_screen(NEWS_FOCUS, lines, anchor=True)


def test_feed_signature_does_not_authorize_game_tile_without_its_action():
    assert not ps4_home_screen(GAME_FOCUS, [GAME_FOCUS, *NEWS_LINES])


@pytest.mark.parametrize('markers', [
    ['O que você anda fazendo?', 'Tendências'],
    ['O que você anda fazendo?', 'Jogadores que você talvez conheça'],
    ['Tendências', 'Jogadores que você talvez conheça'],
])
def test_two_feed_markers_can_confirm_news_without_store(markers):
    assert ps4_home_screen(NEWS_FOCUS, [NEWS_FOCUS, *markers], anchor=True)


def test_real_ocr_fixture_fits_runtime_budget_with_slow_reads(monkeypatch):
    from test_job_isolation import target
    from test_resume_budget import setup_resume
    rt, job, menu, clock = setup_resume(monkeypatch, latency=2)
    job.preparation_game['title'] = EXPECTED_GAME

    def reading(value):
        clock.now += 2
        return value

    monkeypatch.setattr(rt, '_focused_name', lambda image=None: reading(GAME_FOCUS if menu.index else NEWS_FOCUS))
    monkeypatch.setattr(rt, '_screen_text', lambda image=None: reading(GAME_LINES if menu.index else NEWS_LINES))
    assert rt._resume_game(target(), job) == 'Jogo reaberto.'
    assert [name for name, _ in menu.pressed] == ['dpad_right', 'cross']
    assert clock.now < min(1045, rt._down_since + 120 - 8)


@pytest.mark.parametrize('presence', [Presence(None), Presence(False), Presence(True, 'CUSA99999')])
def test_real_feed_cannot_override_presence_guard(presence):
    class State:
        available = True
        def read(self): return presence
    class Pad:
        def press(self, *args): pytest.fail('Tela conhecida não pode ignorar presença incompatível')
    assert not resume_game(Pad(), State(), lambda: True, 'CUSA00001', target=EXPECTED_GAME,
                           read_name=lambda: NEWS_FOCUS, read_screen=lambda: NEWS_LINES,
                           sleep=lambda _: None, check=lambda: None)
