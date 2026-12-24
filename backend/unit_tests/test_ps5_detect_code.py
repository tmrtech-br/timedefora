"""Payload de reconhecimento isolado: nenhum banco, API ou console."""
from contextlib import nullcontext
from types import SimpleNamespace as NS

import pytest

from app.routers import launch_scripts as router
from app.services import psapp_inventory, settings_store


@pytest.mark.parametrize('platform,version,material,code,wanted', [
    ('PS5', 0, None, 'PPSA01317', 'PPSA01317'),
    ('PS5', 2, 2, 'PPSA01317', 'PPSA01317'),
    ('PS5', 2, 2, 'CUSA05904', 'CUSA05904'),
    ('PS5', 2, 1, 'PPSA01317', None),
    ('PS5', 2, None, 'PPSA01317', None),
    ('PS5', 2, 2, 'ABCD01317', None),
    ('PS5', 2, 2, 'PPSA01317_00', None),
    ('PS5', 2, 2, None, None),
    ('PS4', 0, None, 'CUSA05904', 'CUSA05904'),
    ('PS4', 2, 1, 'CUSA05904', None),
])
def test_detect_sends_only_current_valid_code(monkeypatch, platform, version, material, code, wanted):
    sent = []
    monkeypatch.setattr(router, 'tx', lambda: nullcontext(None))
    monkeypatch.setattr(router, '_console', lambda *a: {'platform_code': platform})
    monkeypatch.setattr(router, '_linked_game', lambda *a: {'id': 'synthetic-game', 'slug': 'game', 'title': 'Jogo'})
    monkeypatch.setattr(router, '_agent', lambda *a: (NS(script_test=lambda ref, data: sent.append(data) or {}), None))
    monkeypatch.setattr(router, 'guard_profile', lambda *a: version)
    monkeypatch.setattr(router.ls, '_row', lambda *a: {'title_id': code, 'profile_version': material})
    monkeypatch.setattr(settings_store, 'get_settings', lambda *a: {'game_detect_max_tiles': 3})
    monkeypatch.setattr(psapp_inventory, 'known_code', lambda *a: '')   # sem outra fonte de código
    router._detect('synthetic-console', 'synthetic-game', None)
    assert sent[0].get('title_id') == wanted
    assert sent[0]['max_tiles'] == 3 and sent[0]['detect'] is True
