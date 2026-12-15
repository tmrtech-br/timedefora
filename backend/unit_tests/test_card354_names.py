"""Contratos Sony e estados reais de detecção; sem banco ou console de produção."""
from app.services import title_catalog as catalog


def test_354_uses_title_container_format():
    calls = []
    def request(method, url, headers, data):
        calls.append(url)
        if '/container/BR/pt/999/PPSA01922_00' in url:
            return 200, {'name': 'Fortnite'}, {}
        return 404, {}, {}
    result = catalog.resolve_title_by_code('PPSA01922', request=request, use_cache=False)
    assert result and result['name'] == 'Fortnite'
    assert len(calls) == 1


def test_354_ignores_credits_and_prefers_base_game_over_edition():
    body = {'id': 'PPSA01317_00', 'links': [
        {'id': 'UP9000-PPSA01317_00-CREDITS', 'name': '750.000 Créditos', 'top_category': 'add_on'},
        {'id': 'UP9000-PPSA01317_00-DELUXE', 'name': 'Gran Turismo 7 Deluxe', 'top_category': 'downloadable_game'},
        {'id': 'UP9000-PPSA01317_00-STANDARD', 'name': 'Gran Turismo 7', 'top_category': 'downloadable_game'},
    ]}
    assert catalog._parse_sony_store_container(body, 'PPSA01317')['name'] == 'Gran Turismo 7'


def test_354_dlc_only_does_not_name_installed_game():
    assert catalog._parse_sony_store_container({'links': [
        {'id': 'UP9000-PPSA01317_00-CREDITS', 'name': 'Créditos', 'top_category': 'add_on'},
    ]}, 'PPSA01317') is None
