import json
import time
from types import SimpleNamespace

import pytest

from test_cloud_launch import rig, runtime_rig, posts
from consoleagent.runtime import Fail


@pytest.mark.parametrize('header,marker', [('Mapa', 'Legenda'), ('Pausa', 'Continuar'), ('Loja', 'Comprar')])
def test_menu_returns_once_then_confirms(rig, runtime_rig, monkeypatch, header, marker):
    r = runtime_rig
    original_sleep = rig.clock.sleep
    def advance(seconds):
        time.sleep(0.02)
        original_sleep(seconds)
    rig.client._sleep = advance
    original_launcher = r.runtime._cloud_launcher
    def launcher(*args):
        instance = original_launcher(*args)
        instance.sleep = advance
        return instance
    monkeypatch.setattr(r.runtime, '_cloud_launcher', launcher)
    pressed = []
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: SimpleNamespace(press=pressed.append))
    monkeypatch.setattr(r.vision, 'read_text', lambda image: [header, marker, 'SAIR', '○ Voltar'] if not pressed else [])
    assert 'cloud PS5' in r.runtime._open_game(r.target, r.job, r.game)
    assert pressed == ['circle']
    assert len(posts(rig)) == 1


def test_menu_without_verified_back_fails_without_quarantine(rig, runtime_rig, monkeypatch):
    r = runtime_rig
    original_sleep = rig.clock.sleep
    def advance(seconds):
        time.sleep(0.02)
        original_sleep(seconds)
    rig.client._sleep = advance
    original_launcher = r.runtime._cloud_launcher
    def launcher(*args):
        instance = original_launcher(*args)
        instance.sleep = advance
        return instance
    monkeypatch.setattr(r.runtime, '_cloud_launcher', launcher)
    monkeypatch.setattr(r.vision, 'read_text', lambda image: ['Mapa', 'Legenda', 'SAIR'])
    with pytest.raises(Fail, match='não foi possível voltar do menu'):
        r.runtime._open_game(r.target, r.job, r.game)
    row = json.loads(next(rig.root.glob('*.json')).read_text())
    assert row['state'] == 'failed' and row['blocked_until'] == 0
    assert rig.clock.now < 61


def test_system_dialog_never_enters_menu_recovery(rig, runtime_rig, monkeypatch):
    r = runtime_rig
    original_sleep = rig.clock.sleep
    def advance(seconds):
        time.sleep(0.02)
        original_sleep(seconds)
    rig.client._sleep = advance
    original_launcher = r.runtime._cloud_launcher
    def launcher(*args):
        instance = original_launcher(*args)
        instance.sleep = advance
        return instance
    monkeypatch.setattr(r.runtime, '_cloud_launcher', launcher)
    monkeypatch.setattr(r.vision, 'read_text', lambda image: ['Mapa', 'Legenda', 'Fechar aplicativo', '○ Voltar'])
    with pytest.raises(Fail):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'unconfirmed'


def test_system_exit_dialog_over_menu_never_enters_recovery(rig, runtime_rig, monkeypatch):
    r = runtime_rig
    monkeypatch.setattr(r.vision, 'read_text', lambda image: ['Mapa', 'Legenda', 'SAIR', 'Sair de Jogo fictício?', '○ Voltar'])
    with pytest.raises(Fail):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'unconfirmed'

def test_exit_dialog_overlay_is_rejected_by_classifier(monkeypatch):
    from PIL import Image
    from consoleagent import vision
    from consoleagent.standard_flow import ps5_cloud_observation
    from test_cloud_launch import good, TITLE
    monkeypatch.setattr(vision, 'focused_name', lambda *args: '')
    monkeypatch.setattr(vision, 'ps5_screen', lambda *args: 'other')
    monkeypatch.setattr(vision, 'read_text', lambda *args: ['Mapa', 'Legenda', 'SAIR', 'Sair de Jogo fictício?', '○ Voltar'])
    actions, reasons = [], []
    ps5_cloud_observation(SimpleNamespace(read=good), TITLE, 'Jogo fictício', lambda: Image.new('RGB', (100, 100)), lambda: True, game_menu=lambda *args: actions.append(args), diagnostic=lambda *args: reasons.append(args[0]))
    assert not actions
    assert reasons == ['palavra_bloqueada']

def test_real_map_fixture_uses_circle_visual_evidence(monkeypatch):
    pytest.importorskip('winrt.windows.media.ocr')
    from pathlib import Path
    from PIL import Image
    from consoleagent import vision
    from consoleagent.standard_flow import ps5_cloud_observation
    from test_cloud_launch import good, TITLE
    image = Image.open(Path(__file__).parent / 'fixtures/card364/mapa_anonimo.png')
    monkeypatch.setattr(vision, 'focused_name', lambda *args: '')
    actions, reasons = [], []
    result = ps5_cloud_observation(SimpleNamespace(read=good), TITLE, 'Jogo fictício', lambda: image, lambda: True, game_menu=lambda *args: actions.append(args), diagnostic=lambda *args: reasons.append(args[0]))
    assert result is None
    assert reasons == ['menu_de_jogo']
    assert actions == [('mapa', True)]


def test_real_map_circle_is_not_inferred_from_ocr_without_icon(monkeypatch):
    from pathlib import Path
    from PIL import Image, ImageDraw
    from consoleagent.standard_flow import _ps5_map_circle_exit
    image = Image.open(Path(__file__).parent / 'fixtures/card364/mapa_anonimo.png').copy()
    ImageDraw.Draw(image).rectangle((1232, 680, 1258, 705), fill=0)
    assert not _ps5_map_circle_exit(image, {'mapa', 'registro', 'progresso', 'remover destino', 'sair'})

def test_menu_recovery_stops_after_two_verified_attempts(rig, runtime_rig, monkeypatch):
    r = runtime_rig
    original_sleep = rig.clock.sleep
    def advance(seconds):
        time.sleep(0.02)
        original_sleep(seconds)
    original_launcher = r.runtime._cloud_launcher
    def launcher(*args):
        instance = original_launcher(*args)
        instance.sleep = advance
        return instance
    monkeypatch.setattr(r.runtime, '_cloud_launcher', launcher)
    pressed = []
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: SimpleNamespace(press=lambda button: pressed.append((button, rig.clock.now))))
    monkeypatch.setattr(r.vision, 'read_text', lambda image: ['Mapa', 'Legenda', 'SAIR', '○ Voltar'])
    with pytest.raises(Fail, match='não foi possível voltar do menu'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert [button for button, _ in pressed] == ['circle', 'circle']
    assert pressed[1][1] - pressed[0][1] >= 6
    assert rig.clock.now < 61
    row = json.loads(next(rig.root.glob('*.json')).read_text())
    assert row['state'] == 'failed' and row['blocked_until'] == 0

@pytest.fixture
def another_game_screen():
    from PIL import Image, ImageDraw
    image = Image.new('L', (1280, 720), 100)
    draw = ImageDraw.Draw(image)
    draw.ellipse((1235, 683, 1254, 702), fill=220, outline=0, width=2)
    draw.line((1238, 686, 1251, 699), fill=0, width=3)
    draw.line((1251, 686, 1238, 699), fill=0, width=3)
    return image


def test_other_game_cross_icon_never_matches_circle_template(another_game_screen):
    from consoleagent.standard_flow import _ps5_map_circle_exit
    assert not _ps5_map_circle_exit(another_game_screen, {
        'mapa', 'registro', 'progresso', 'remover destino', 'sair'})
