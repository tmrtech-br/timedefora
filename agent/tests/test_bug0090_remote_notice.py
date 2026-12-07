"""Exceção passiva pós-abertura; OCR sintético e nenhum console conectado."""
from types import SimpleNamespace

import pytest
from PIL import Image

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.standard_flow import ps5_cloud_observation


NOTICES = [
    ['Uso remoto conectado.'],
    ['Uso remoto', 'conectado.'],
    ['jogador_teste se conectou pelo Uso remoto.'],
    ['jogador_teste se conectou pelo Uso', 'remoto.'],
]


@pytest.fixture
def observe(monkeypatch):
    image = Image.new('RGB', (1280, 720))
    monkeypatch.setattr(vision, 'focused_name', lambda *args: '')

    def check(lines, *, title='PPSA12345', fresh=True):
        monkeypatch.setattr(vision, 'read_text', lambda *args: lines)
        return ps5_cloud_observation(
            SimpleNamespace(read=lambda: Presence(True, title, 'Jogo teste')),
            'PPSA12345', 'Jogo teste', lambda: image, lambda: fresh)

    return check


@pytest.mark.parametrize('notice', NOTICES)
def test_game_with_exact_connection_notice_is_confirmed(observe, notice):
    assert observe(['Jogo teste', *notice]).title_id == 'PPSA12345'


@pytest.mark.parametrize('notice', NOTICES)
@pytest.mark.parametrize('block', [
    # BUG-0095 (decisão do dono, 05/12): "erro" sozinho pode ser do jogo e não bloqueia.
    *(w for w in vision.PS5_HOME_BLOCKED if w not in ('erro', 'error')),
    'Algo deu errado com este jogo.', 'CE-108255-1', 'Menu do PS5',
    'Não é possível usar esse recurso enquanto outro usuário usa o Uso remoto.',
    'Controle sem fio', 'licença', 'Selecionar perfil',
])
def test_notice_never_masks_other_blockers(observe, notice, block):
    assert observe([*notice, block, 'OK']) is None


@pytest.mark.parametrize('notice', NOTICES)
def test_game_error_with_connection_notice_is_accepted(observe, notice):
    assert observe([*notice, 'Erro de conexão com os servidores.', 'OK']) is not None


@pytest.mark.parametrize('text', [
    'Outro aviso: Uso remoto conectado.', 'Uso remoto conectado. Confirmar',
    'Uso remoto conectado ao console.', 'Uso remoto desconectado.',
    'Outro usuario se conectou pelo Uso remoto.',
    'jogador_teste se desconectou do Uso remoto.',
])
def test_only_exact_notice_is_exempt(observe, text):
    assert observe([text]) is None


@pytest.mark.parametrize('notice', NOTICES)
def test_notice_does_not_relax_ps4_or_ps5_home(notice):
    # PS4 compara cada linha individualmente; conservar sua política existente.
    lines = ['Jogo teste', 'Iniciar', ' '.join(notice)]
    assert not vision.ps4_home_screen('Jogo teste', lines)
    assert not vision.ps5_home_screen(Image.new('RGB', (1280, 720)), 'Jogo teste',
                                      ['Jogos', 'Mídia', *lines])


@pytest.mark.parametrize('notice', NOTICES)
def test_notice_still_requires_title_and_fresh_frame(observe, notice):
    assert observe(notice, title='') is None
    assert observe(notice, fresh=False) is None


@pytest.mark.parametrize('notice', NOTICES)
def test_home_behind_notice_is_not_confirmed(monkeypatch, notice):
    from test_ps5_launch import PS5

    ps5 = PS5()
    monkeypatch.setattr(vision, 'read_text', lambda image: ps5.ocr(image) + (
        notice if image.size == (1280, 720) else []))
    assert ps5_cloud_observation(
        SimpleNamespace(read=lambda: Presence(True, 'PPSA12345', 'Jogo teste')),
        'PPSA12345', 'Jogo teste', ps5.image, lambda: True) is None
    assert ps5.calls == []


@pytest.mark.parametrize('notice', NOTICES)
def test_notice_never_authorizes_navigation(monkeypatch, notice):
    from test_ps5_launch import PS5, run
    from consoleagent.standard_flow import FlowError

    ps5 = PS5()
    original = ps5.ocr
    ps5.ocr = lambda image: original(image) + (
        notice if image.size == (1280, 720) else [])
    with pytest.raises(FlowError):
        run(monkeypatch, ps5)
    assert ps5.calls == []
