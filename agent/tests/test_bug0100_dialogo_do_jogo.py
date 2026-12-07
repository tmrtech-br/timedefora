"""BUG-0100: fala de tutorial com 'aviso' dentro do jogo não pode reprovar a observação passiva (reserva LP-5E2SZE)."""
from types import SimpleNamespace

import pytest
from PIL import Image

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.standard_flow import ps5_cloud_observation

# OCR real do quadro rejeitado (Rainbow Six Siege X, treino), com o aviso de Uso remoto.
GAME_LINES = ['Ver controles', 'Tá vendo o aviso? Você pode pular algumas', 'barreiras, incluindo essa.',
              'Pressione para saltar e chegar no', 'próximo ambiente', 'Atire nos alvos', 'pressionando', '110',
              'Uso remoto conectado.', '1º Campo de Tiro']


@pytest.fixture
def observe(monkeypatch):
    image = Image.new('RGB', (1280, 720))
    monkeypatch.setattr(vision, 'focused_name', lambda *args: '')

    def check(lines):
        monkeypatch.setattr(vision, 'read_text', lambda *args: lines)
        return ps5_cloud_observation(
            SimpleNamespace(read=lambda: Presence(True, 'PPSA12345', 'Jogo teste')),
            'PPSA12345', 'Jogo teste', lambda: image, lambda: True)

    return check


def test_dialogo_de_tutorial_com_aviso_nao_bloqueia(observe):
    assert observe(GAME_LINES).title_id == 'PPSA12345'


@pytest.mark.parametrize('frase', [
    'Cuidado, erro de mira detectado no alvo ao lado', 'Warning: enemy nearby, take cover now friend',
    'Atenção ao inimigo escondido atrás da parede norte',
])
def test_frases_longas_do_jogo_com_palavras_de_alerta_nao_bloqueiam(observe, frase):
    assert observe([frase, 'Uso remoto conectado.']).title_id == 'PPSA12345'


@pytest.mark.parametrize('titulo', ['Aviso', 'Atenção', 'Warning', 'Aviso!'])  # 'Erro' sozinho é erro do jogo e passa (BUG-0095)
def test_titulo_curto_de_dialogo_de_sistema_continua_bloqueando(observe, titulo):
    assert observe([titulo, 'OK', 'Uso remoto conectado.']) is None


def test_mascara_so_afeta_linhas_longas():
    assert vision.ps5_mask_narrative_words(['Aviso']) == ['Aviso']
    assert 'aviso' not in vision.normalize(' '.join(
        vision.ps5_mask_narrative_words(['Tá vendo o aviso? Você pode pular algumas'])))
