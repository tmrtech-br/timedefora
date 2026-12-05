"""Testes de observação passiva na nuvem para BUG-0070, sem console."""
from types import SimpleNamespace

import pytest
from PIL import Image

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.standard_flow import ps5_cloud_observation


def _observe(monkeypatch, lines, *, title_id='PPSA12345', expected='PPSA12345',
             psn_name='Close to the Sun', target='Close to the Sun'):
    image = Image.new('RGB', (1280, 720))
    presence = Presence(True, title_id, psn_name, 'psn_app')
    monkeypatch.setattr(vision, 'focused_name', lambda *args: '')
    monkeypatch.setattr(vision, 'read_text', lambda *args: lines)
    return ps5_cloud_observation(
        SimpleNamespace(read=lambda: presence), expected, target,
        lambda: image, lambda: True)


def test_cloud_discounts_full_psn_name_only(monkeypatch):
    assert _observe(
        monkeypatch, ['Licença para Vencer'], psn_name='Licença para Vencer', target='Outro Nome'
    ) is not None
    # Palavra isolada do nome ou nome de cadastro não autoriza desconto.
    assert _observe(
        monkeypatch, ['Licença'], psn_name='Licença para Vencer', target='Licença para Vencer'
    ) is None
    assert _observe(
        monkeypatch, ['Licença para Vencer'], psn_name='Jogo Comum', target='Licença para Vencer'
    ) is None


@pytest.mark.parametrize('psn_name,lines', [
    ('', ['Licença']),
    ('Menu do PS5', ['Menu do PS5']),
    ('Uso remoto conectado', ['Uso remoto conectado', 'Licença']),
    ('Controle sem fio', ['Controle sem fio', 'OK']),
    ('Energia', ['Menu rápido', 'Energia']),
])
def test_cloud_never_discounts_empty_or_system_name(monkeypatch, psn_name, lines):
    assert _observe(monkeypatch, lines, psn_name=psn_name, target='Jogo') is None


@pytest.mark.parametrize('line', ['sairia', 'closed', 'desligaria', 'bibliotecario'])
def test_cloud_matches_whole_words_not_substrings(monkeypatch, line):
    assert _observe(monkeypatch, [line], psn_name='Jogo Teste', target='Jogo Teste') is not None


@pytest.mark.parametrize('lines', [['Sair', 'Fechar', 'Close'], ['Confirmar', 'Cancelar', 'Configurações']])
def test_cloud_accepts_common_game_menu_words(monkeypatch, lines):
    assert _observe(monkeypatch, lines, psn_name='Jogo Teste', target='Jogo Teste') is not None


def test_cloud_rejects_verb_with_dialog_buttons(monkeypatch):
    # Verbo de saída junto de botões tem cara de diálogo: na dúvida, bloqueia.
    assert _observe(monkeypatch, ['Fechar', 'Cancelar'], psn_name='Jogo Teste', target='Jogo Teste') is None


@pytest.mark.parametrize('lines', [
    ['Menu do PS5'],
    ['Controle sem fio', 'OK'],
    ['Menu rápido', 'Energia'],
    ['Troféus', 'Configurações', 'Energia'],
    ['Selecionar perfil'],
    ['PlayStation Store'],
    ['Licença'],
    ['Uso remoto desconectado.'],
    ['Uso remoto conectado.', 'Menu do PS5'],
])
def test_cloud_still_blocks_system_screens_and_dialogs(monkeypatch, lines):
    assert _observe(monkeypatch, lines, psn_name='Jogo Teste', target='Jogo Teste') is None


def test_cloud_rejects_divergent_title_id(monkeypatch):
    result = _observe(monkeypatch, ['Jogo Teste'], title_id='PPSA99999', expected='PPSA12345')
    assert result is not None and result.title_id == 'PPSA99999'


def test_cloud_accepts_exact_bug0090_notice(monkeypatch):
    assert _observe(
        monkeypatch, ['Jogo Teste', 'Uso remoto conectado.'],
        psn_name='Jogo Teste', target='Jogo Teste'
    ) is not None


@pytest.mark.parametrize('lines', [
    ['Saved Data', 'Delete'],
    ['Dados salvos', 'Excluir'],
    ['Notifications', 'Delete All'],
    ['Notificações', 'Excluir tudo'],
    ['Party', 'Sair da party'],
    ['YouTube', 'Fechar'],
    ['Deleting'],
    ['Saved data deleted'],
    ['The application closed'],
])
def test_cloud_blocks_system_lists_found_in_review(monkeypatch, lines):
    assert _observe(monkeypatch, lines, psn_name='Jogo Teste', target='Jogo Teste') is None


def test_cloud_does_not_discount_title_inside_system_phrase(monkeypatch):
    assert _observe(monkeypatch, ['Control Center', 'Sound', 'Power'],
                    psn_name='Control', target='Control') is None


@pytest.mark.parametrize('lines', [
    ['Não é possível usar o conteúdo.', 'OK'],
    ['Deseja fazer logout?', 'OK', 'Cancelar'],
    ['Trocar de usuário', 'Adicionar usuário'],
    ['Confirmar compra', 'Saldo da carteira', 'Comprar', 'Cancelar'],
    ['Sistema', 'Software do sistema', 'Economia de energia', 'Data e hora'],
])
def test_cloud_blocks_screens_found_in_second_review(monkeypatch, lines):
    assert _observe(monkeypatch, lines, psn_name='Jogo Teste', target='Jogo Teste') is None
