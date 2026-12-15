"""Testes unitários do Card #345: resolução por código PlayStation (Sony Store / IGDB mockados) e enriquecimento."""
from __future__ import annotations

import pytest

from app.services import psapp_inventory as inventory
from app.services import title_catalog as catalog


@pytest.fixture(autouse=True)
def clean_caches():
    catalog.clear_metadata_cache()
    yield
    catalog.clear_metadata_cache()


def test_resolve_title_by_code_uses_sony_store_br_and_validates_cover():
    calls = []

    def fake_request(method, url, headers, data):
        calls.append(url)
        return 200, {
            'name': 'Elden Ring',
            'long_desc': '<p>Explore as Terras Intermédias.</p><br/>Derrote os semideuses.',
            'release_date': '2022-02-25T00:00:00Z',
            'images': [
                {'type': 13, 'url': 'https://image.api.playstation.com/vulcan/ap/rnd/hero.jpg'},
                {'type': 1, 'url': 'https://image.api.playstation.com/vulcan/ap/rnd/cover.png'},
            ],
            'metadata': {'genre': {'values': ['RPG', 'Ação']}},
        }, {}

    result = catalog.resolve_title_by_code('ppsa04610_00', request=fake_request)
    assert result is not None
    assert result['code'] == 'PPSA04610'
    assert result['name'] == 'Elden Ring'
    assert result['cover_url'] == 'https://image.api.playstation.com/vulcan/ap/rnd/cover.png'
    assert result['banner_url'] == 'https://image.api.playstation.com/vulcan/ap/rnd/hero.jpg'
    assert result['release_date'] == '2022-02-25'
    assert result['genres'] == ['RPG', 'Ação']
    assert result['source'] == 'sony_store'
    assert result['platform_codes'] == ['PS5']
    assert len(calls) == 1 and '/BR/pt/99/PPSA04610' in calls[0]

    # Cache evita nova chamada externa
    cached = catalog.resolve_title_by_code('PPSA04610', request=lambda *a: (_ for _ in ()).throw(AssertionError('cache miss')))
    assert cached['name'] == 'Elden Ring'


def test_resolve_title_by_code_falls_back_to_us_and_rejects_untrusted_image_host():
    calls = []

    def fake_request(method, url, headers, data):
        calls.append(url)
        if '/BR/pt/' in url:
            return 404, {}, {}
        return 200, {
            'links': [
                {
                    'id': 'UP9000-PPSA01317_00-GT7STD0000000PS5',
                    'name': 'Gran Turismo 7',
                    'images': [
                        {'type': 1, 'url': 'https://evil.example.com/spoof.png'},
                        {'type': 10, 'url': 'https://apollo2.dl.playstation.net/cdn/gt7.jpg'},
                    ],
                }
            ]
        }, {}

    result = catalog.resolve_title_by_code('PPSA01317', request=fake_request)
    assert result is not None
    assert result['name'] == 'Gran Turismo 7'
    assert result['cover_url'] == 'https://apollo2.dl.playstation.net/cdn/gt7.jpg'
    assert len(calls) == 2


def test_resolve_title_by_code_falls_back_to_igdb_external_games(monkeypatch):
    monkeypatch.setenv('IGDB_CLIENT_ID', 'cid-test')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec-test')

    def fake_request(method, url, headers, data):
        if 'store.playstation.com' in url:
            return 404, {}, {}
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-1', 'expires_in': 3600}, {}
        if 'external_games' in url:
            return 200, [{
                'uid': 'UP0001-PPSA08329_00-GAME000000000000',
                'game': {
                    'id': 205123,
                    'name': 'Astro Bot',
                    'platforms': [167],
                    'cover': {'image_id': 'co8abc'},
                },
            }], {}
        raise AssertionError(f'URL inesperada: {url}')

    result = catalog.resolve_title_by_code('PPSA08329', request=fake_request)
    assert result is not None
    assert result['source'] == 'igdb'
    assert result['external_id'] == '205123'
    assert result['name'] == 'Astro Bot'
    assert result['cover_url'] == 'https://images.igdb.com/igdb/image/upload/t_cover_big/co8abc.jpg'


def test_resolve_title_by_code_handles_invalid_codes_and_failures_safely():
    assert catalog.resolve_title_by_code('../etc/passwd') is None
    assert catalog.resolve_title_by_code('NOTACODE') is None

    calls = 0

    def fail_request(method, url, headers, data):
        nonlocal calls
        calls += 1
        raise TimeoutError('network down')

    assert catalog.resolve_title_by_code('PPSA99999', request=fail_request) is None
    assert calls >= 1
    # Cache negativo impede martelar a API em seguida
    prev = calls
    assert catalog.resolve_title_by_code('PPSA99999', request=fail_request) is None
    assert calls == prev


def test_fetch_metadata_by_code_merges_sony_store_and_igdb(monkeypatch):
    monkeypatch.setenv('IGDB_CLIENT_ID', 'cid-test')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec-test')

    def fake_request(method, url, headers, data):
        if 'store.playstation.com' in url:
            return 200, {
                'name': 'Returnal',
                'images': [{'type': 1, 'url': 'https://image.api.playstation.com/returnal.jpg'}],
            }, {}
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-2', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 134582,
                'name': 'Returnal',
                'slug': 'returnal',
                'summary': 'Quebre o ciclo em um planeta alienígena hostil.',
                'platforms': [167],
                'genres': [{'name': 'Tiro'}, {'name': 'Roguelike'}],
                'cover': {'image_id': 'co3ret'},
                'artworks': [{'image_id': 'ar3ret', 'width': 1920, 'height': 1080}],
                'videos': [{'video_id': 'Jv4BjWoB-NA', 'name': 'Launch Trailer'}],
                'age_ratings': [{'category': 6, 'rating': 32}],
                'release_dates': [{'platform': 167, 'date': 1619740800, 'date_format': 0}],
            }], {}
        raise AssertionError(f'URL inesperada: {url}')

    meta = catalog.fetch_metadata_by_code('PPSA01284', platform='PS5', request=fake_request)
    assert meta is not None
    assert meta['found'] is True
    assert meta['code'] == 'PPSA01284'
    assert meta['title'] == 'Returnal'
    assert meta['cover_url'] == 'https://images.igdb.com/igdb/image/upload/t_cover_big/co3ret.jpg'
    assert meta['banner_url'] == 'https://images.igdb.com/igdb/image/upload/t_1080p/ar3ret.jpg'
    assert meta['trailer_url'] == 'https://www.youtube.com/watch?v=Jv4BjWoB-NA'
    assert meta['genres'] == ['Tiro', 'Roguelike']
    assert meta['age_rating'] == '16'
    assert meta['release_date'] == '2021-04-30'


def test_fetch_metadata_by_code_falls_back_to_sony_store_when_igdb_unconfigured(monkeypatch):
    monkeypatch.delenv('IGDB_CLIENT_ID', raising=False)
    monkeypatch.delenv('IGDB_CLIENT_SECRET', raising=False)

    def fake_request(method, url, headers, data):
        if 'store.playstation.com' in url:
            return 200, {
                'name': 'Demon\'s Souls',
                'long_desc': 'Remake completo do clássico de ação e RPG para PS5.',
                'release_date': '2020-11-12T00:00:00Z',
                'images': [{'type': 1, 'url': 'https://image.api.playstation.com/ds.png'}],
            }, {}
        raise AssertionError(f'URL inesperada: {url}')

    meta = catalog.fetch_metadata_by_code('PPSA01342', platform='PS5', request=fake_request)
    assert meta is not None
    assert meta['found'] is True
    assert meta['source'] == 'sony_store'
    assert meta['title'] == "Demon's Souls"
    assert meta['cover_url'] == 'https://image.api.playstation.com/ds.png'
    assert meta['release_date'] == '2020-11-12'
    assert 'PS5' in meta['platform_codes']


def test_fetch_metadata_by_code_returns_none_when_unrecognized(monkeypatch):
    monkeypatch.delenv('IGDB_CLIENT_ID', raising=False)
    monkeypatch.delenv('IGDB_CLIENT_SECRET', raising=False)

    def fake_request(method, url, headers, data):
        return 404, {}, {}

    assert catalog.fetch_metadata_by_code('PPSA55555', platform='PS5', request=fake_request) is None


def test_enrich_pending_external_preserves_approved_name_adds_cover_and_skips_non_unknown():
    pending = [
        {'code': 'PPSA11111', 'reason': 'unknown', 'name': 'Nome Aprovado no Console'},
        {'code': 'PPSA22222', 'reason': 'unknown'},
        {'code': 'PPSA33333', 'reason': 'ambiguous'},
        {'code': 'PPSA44444', 'reason': 'unknown'},
    ]
    seen_codes = []

    def fake_resolver(code):
        seen_codes.append(code)
        if code == 'PPSA11111':
            return {'name': 'Nome Externo Diferente', 'cover_url': 'https://image.api.playstation.com/c1.jpg'}
        if code == 'PPSA22222':
            return {'name': 'Spider-Man 2', 'cover_url': 'https://images.igdb.com/igdb/image/upload/t_cover_big/sm2.jpg'}
        if code == 'PPSA44444':
            raise RuntimeError('falha externa simulada')
        return None

    enriched = inventory.enrich_pending_external(pending, resolver=fake_resolver)
    assert seen_codes == ['PPSA11111', 'PPSA22222', 'PPSA44444']
    assert enriched[0] == {
        'code': 'PPSA11111',
        'reason': 'unknown',
        'name': 'Nome Aprovado no Console',
        'cover_url': 'https://image.api.playstation.com/c1.jpg',
    }
    assert enriched[1] == {
        'code': 'PPSA22222',
        'reason': 'unknown',
        'name': 'Spider-Man 2',
        'cover_url': 'https://images.igdb.com/igdb/image/upload/t_cover_big/sm2.jpg',
    }
    assert enriched[2] == {'code': 'PPSA33333', 'reason': 'ambiguous'}
    assert enriched[3] == {'code': 'PPSA44444', 'reason': 'unknown'}
