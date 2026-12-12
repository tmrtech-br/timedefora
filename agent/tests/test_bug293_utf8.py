"""UTF-8 regression for the messages and comments introduced by card 293."""
from pathlib import Path
import pytest


@pytest.mark.parametrize(('filename', 'expected'), [
    ('links.py', 'Encerramento do loop Remote Play n\u00e3o confirmado.'),
    ('runtime.py', 'Uma \u00fanica tentativa pendente; callback j\u00e1 despachado tamb\u00e9m precisa validar posse.'),
    ('server.py', 'Cada comando/watcher mant\u00e9m refer\u00eancia forte durante posse e espera.'),
    ('webrtc.py', 'Locais de answer mant\u00eam o lock vivo, inclusive enquanto aguardam a vez.'),
])
def test_card293_utf8_text(filename, expected):
    source = Path(__file__).resolve().parents[1] / 'consoleagent' / filename
    assert expected in source.read_text(encoding='utf-8')
