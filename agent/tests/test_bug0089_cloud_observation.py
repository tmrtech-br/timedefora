"""Observação passiva com OCR simulado, classificadores reais e sem console."""
from types import SimpleNamespace

import pytest
from PIL import Image

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.screen_guard import SYSTEM_PHRASES
from consoleagent.standard_flow import ps5_cloud_observation


GENERIC_WORDS = {'aviso', 'warning', 'erro', 'error', 'atencao', 'attention'}
GAME_MENU_WORDS = {'configuracoes', 'settings', 'confirmar', 'confirm', 'cancelar', 'cancel'}


@pytest.fixture
def observe(monkeypatch):
    presence = Presence(True, 'PPSA12345', 'Rainbow Six', 'psn_app')
    image = Image.new('RGB', (1280, 720))
    monkeypatch.setattr(vision, 'focused_name', lambda *args: '')

    def check(lines):
        monkeypatch.setattr(vision, 'read_text', lambda *args: lines)
        return ps5_cloud_observation(
            SimpleNamespace(read=lambda: presence), presence.title_id, presence.title_name,
            lambda: image, lambda: True)

    return check


@pytest.mark.parametrize('text', [
    'Ta vendo o aviso? Voce pode pular algumas barreiras',
    'Aviso', 'Warning', 'Erro', 'Error', 'Atenção', 'Attention',
])
def test_cloud_accepts_generic_words_after_matching_presence(observe, text):
    assert observe([text]) is not None


def test_cloud_generic_ps5_error_dialog_is_rejected(observe):
    # BUG-0095 (decisão do dono, 05/12): erro genérico pode ser do jogo e passa;
    # o aviso do PS5, reconhecido pela frase completa, continua reprovado.
    assert observe(['Algo deu errado com este jogo ou aplicativo.', 'OK']) is None


@pytest.mark.parametrize('lines', [
    ['Fechar Rainbow Six?'],
    ['Deseja fechar Rainbow Six?', 'Cancelar', 'OK'],
    ['Excluir Rainbow Six?', 'Cancelar', 'OK'],
    ['Sair de Rainbow Six?'],
    ['Sair do jogo', 'Cancelar', 'OK'],
    ['Fechar', 'Cancelar'],
    ['Excluir', 'OK'],
    ['Não foi possível verificar a licença de Rainbow Six.', 'OK'],
])
def test_cloud_rejects_system_dialogs_even_with_game_name_discounted(observe, lines):
    assert observe(lines) is None


@pytest.mark.parametrize('lines', [
    ['Configurações'],
    ['Settings'],
    ['Confirmar'],
    ['Cancelar'],
    ['Configurações', 'Confirmar', 'Cancelar'],
])
def test_cloud_accepts_isolated_game_menu_words(observe, lines):
    assert observe(lines) is not None


@pytest.mark.parametrize('text', sorted(set(vision.PS5_HOME_BLOCKED) - GENERIC_WORDS - GAME_MENU_WORDS))
def test_cloud_preserves_each_remaining_blocked_word(observe, text):
    assert observe(['Aviso', text, 'Confirmar', 'Cancelar']) is None


@pytest.mark.parametrize('text', [
    'licenca', 'license', 'playstation store', 'biblioteca', 'game library',
    'selecionar perfil', 'switch user', 'Jogador se conectou pelo uso remoto.',
    *SYSTEM_PHRASES,
])
def test_cloud_preserves_explicit_and_system_blocks(observe, text):
    # BUG-0090: o toast exato sozinho é aceito, mas outro aviso o mantém bloqueado.
    if text == 'Jogador se conectou pelo uso remoto.':
        assert observe([text]) is not None
    assert observe(['Aviso', text]) is None


@pytest.mark.parametrize('lines', [
    ['Menu inicial'], ['Menu do PS5'], ['Menu do PS4'],
    ['Menu rápido', 'Energia'], ['Menu rápido', 'Fechar aplicativo'],
    ['Troféus', 'Configurações', 'Energia'], ['Controle sem fio', 'OK'],
])
def test_cloud_preserves_system_screen_classification(observe, lines):
    assert observe(lines) is None


@pytest.mark.parametrize('kind', ['home', 'control'])
def test_cloud_preserves_home_and_control_rejection(observe, monkeypatch, kind):
    monkeypatch.setattr(vision, 'ps5_screen', lambda *args: kind)
    assert observe(['Rainbow Six']) is None


def test_generic_words_remain_in_shared_home_policy():
    assert GENERIC_WORDS <= set(vision.PS5_HOME_BLOCKED)
