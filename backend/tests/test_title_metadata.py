"""Testes de integração PostgreSQL + HTTP para GET /admin/games/title-metadata (IGDB sempre mockado)."""
import os
import pytest

from conftest import Api, admin_api, login, make_user
from app.core.db import insert, tx
from app.services import title_catalog as catalog


@pytest.fixture(autouse=True)
def reset_metadata_state():
    catalog.clear_metadata_cache()
    with tx() as conn:
        conn.execute('truncate game_title_catalog')
    yield
    catalog.clear_metadata_cache()
    with tx() as conn:
        conn.execute('truncate game_title_catalog')


def test_title_metadata_requires_admin_auth_and_mfa():
    path = '/admin/games/title-metadata?title=Astro%20Bot'
    assert Api().get(path).status_code == 401
    assert login(make_user('meta_client')).get(path).status_code == 403
    op_no_mfa = login(make_user('meta_op_nomfa', roles=('client', 'operator')))
    assert op_no_mfa.get(path).status_code == 403
    op_mfa, _ = admin_api('meta_op_mfa', role='operator')
    assert op_mfa.get(path).status_code == 403
    adm_no_mfa = login(make_user('meta_adm_nomfa', roles=('client', 'admin')))
    assert adm_no_mfa.get(path).status_code == 403


def test_title_metadata_resolves_catalog_external_id_generates_unique_slug_and_maps_fields(monkeypatch):
    adm, _ = admin_api('meta_admin', role='admin')
    with tx() as conn:
        insert(conn, 'games', {'slug': 'god-of-war-ragnarok', 'title': 'God of War Ragnarök'})
        insert(conn, 'game_title_catalog', {
            'source': 'igdb',
            'external_id': '112875',
            'name': 'God of War Ragnarök',
            'name_folded': catalog.fold('God of War Ragnarök'),
            'platforms': ['PS4', 'PS5'],
        })

    captured_queries = []

    def fake_request(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-1', 'expires_in': 3600}, {}
        captured_queries.append(data.decode('utf-8'))
        return 200, [{
            'id': 112875,
            'name': 'God of War Ragnarök',
            'slug': 'god-of-war-ragnarok',
            'summary': 'Kratos e Atreus enfrentam os nove reinos antes do Ragnarök.',
            'platforms': [48, 167],
            'genres': [{'name': 'Ação'}, {'name': 'Aventura'}],
            'cover': {'image_id': 'co5s5v'},
            'artworks': [{'image_id': 'ar1xyz', 'width': 1920, 'height': 1080}],
            'videos': [{'video_id': 'EE-4GvjKcfs', 'name': 'Launch Trailer'}],
            'age_ratings': [{'category': 6, 'rating': 33}],
            'release_dates': [{'platform': 167, 'date': 1667952000, 'date_format': 0}],
        }], {}

    monkeypatch.setenv('IGDB_CLIENT_ID', 'test-client-id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'test-client-secret')
    monkeypatch.setattr(catalog, '_request', fake_request)

    res = adm.get('/admin/games/title-metadata', params={'title': 'God of War Ragnarök'})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['found'] is True
    assert body['external_id'] == '112875'
    assert body['source'] == 'igdb'
    assert body['slug'] == 'god-of-war-ragnarok-2'
    assert body['platform_codes'] == ['PS5', 'PS4']
    assert body['genres'] == ['Ação', 'Aventura']
    assert body['age_rating'] == '18'
    assert body['release_date'] == '2022-11-09'
    assert body['cover_url'] == 'https://images.igdb.com/igdb/image/upload/t_cover_big/co5s5v.jpg'
    assert body['banner_url'] == 'https://images.igdb.com/igdb/image/upload/t_1080p/ar1xyz.jpg'
    assert body['trailer_url'] == 'https://www.youtube.com/watch?v=EE-4GvjKcfs'
    assert 'where id = 112875;' in captured_queries[0]


def test_title_metadata_handles_429_and_5xx_without_leaking_credentials(monkeypatch):
    adm, _ = admin_api('meta_admin_err', role='admin')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'SUPER_SECRET_ID')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'SUPER_SECRET_PW')

    def fail_429(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'SUPER_SECRET_TOK', 'expires_in': 3600}, {}
        return 429, {'error': 'SUPER_SECRET_ID'}, {'Retry-After': '30'}

    monkeypatch.setattr(catalog, '_request', fail_429)
    r429 = adm.get('/admin/games/title-metadata', params={'external_id': '123', 'source': 'igdb'})
    assert r429.status_code == 429
    assert 'SUPER_SECRET' not in r429.text

    catalog.clear_metadata_cache()

    def fail_503(method, url, headers, data):
        raise TimeoutError('SUPER_SECRET_PW timed out')

    monkeypatch.setattr(catalog, '_request', fail_503)
    r503 = adm.get('/admin/games/title-metadata', params={'external_id': '124', 'source': 'igdb'})
    assert r503.status_code == 503
    assert 'SUPER_SECRET' not in r503.text


def test_card345_title_metadata_resolves_by_code_and_returns_not_found_when_unknown(monkeypatch):
    adm, _ = admin_api('meta_admin_code', role='admin')
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'test-client-id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'test-client-secret')

    def fake_request(method, url, headers, data):
        if url == 'https://store.playstation.com/store/api/chihiro/00_09_000/container/BR/pt/999/PPSA04610_00':
            return 200, {
                'name': 'Elden Ring',
                'images': [{'type': 1, 'url': 'https://image.api.playstation.com/er-cover.jpg'}],
            }, {}
        if 'store.playstation.com' in url:
            return 404, {}, {}
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-code', 'expires_in': 3600}, {}
        if 'external_games' in url:
            return 200, [], {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 119133,
                'name': 'Elden Ring',
                'slug': 'elden-ring',
                'summary': 'RPG de ação em mundo aberto criado pela FromSoftware.',
                'platforms': [48, 167],
                'genres': [{'name': 'RPG'}, {'name': 'Ação'}],
                'cover': {'image_id': 'co4jni'},
                'artworks': [{'image_id': 'ar1er', 'width': 1920, 'height': 1080}],
                'videos': [{'video_id': 'E3Huy2cdih0', 'name': 'Official Launch Trailer'}],
                'age_ratings': [{'category': 6, 'rating': 32}],
                'release_dates': [{'platform': 167, 'date': 1645747200, 'date_format': 0}],
            }], {}
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_request)

    bad = adm.get('/admin/games/title-metadata', params={'code': 'INVALID'})
    assert bad.status_code == 422

    res = adm.get('/admin/games/title-metadata', params={'code': 'ppsa04610', 'platform': 'PS5'})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['found'] is True
    assert body['code'] == 'PPSA04610'
    assert body['title'] == 'Elden Ring'
    assert body['slug'] == 'elden-ring'
    assert body['cover_url'] == 'https://images.igdb.com/igdb/image/upload/t_cover_big/co4jni.jpg'
    assert body['genres'] == ['RPG', 'Ação']
    assert 'PS5' in body['platform_codes']

    unknown = adm.get('/admin/games/title-metadata', params={'code': 'PPSA88888', 'platform': 'PS5'})
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()['found'] is False
    assert unknown.json()['code'] == 'PPSA88888'


def test_owner_title_metadata_and_translation_fallback(monkeypatch):
    from test_owner import _owner
    assert Api().get('/owner/games/title-metadata?title=Astro%20Bot').status_code == 401
    assert login(make_user('meta_non_owner')).get('/owner/games/title-metadata?title=Astro%20Bot').status_code == 403

    owner_cli, _ = _owner('meta_enrolled_owner')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'test-client-id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'test-client-secret')
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'false')

    def fake_flag_off(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-own', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 20000,
                'name': 'Astro Bot',
                'slug': 'astro-bot',
                'summary': 'Join Astro on a brand-new supersized space adventure across more than 50 planets.',
                'platforms': [167],
            }], {}
        if 'translate.googleapis.com' in url:
            raise AssertionError('translate.googleapis.com não deve ser chamado com flag off')
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_flag_off)
    res_off = owner_cli.get('/owner/games/title-metadata', params={'title': 'Astro Bot'})
    assert res_off.status_code == 200, res_off.text
    b_off = res_off.json()
    assert b_off['description'] == 'Join Astro on a brand-new supersized space adventure across more than 50 planets.'
    assert b_off['description_language'] == 'en'
    assert b_off['description_translation_failed'] is True
    assert b_off['description_notice']

    catalog.clear_metadata_cache()
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'true')

    def fake_translate_ok(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-own', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 20001,
                'name': 'Horizon Forbidden West',
                'slug': 'horizon-forbidden-west',
                'summary': 'Explore distant lands and fight bigger machines with Aloy across the Forbidden West.',
                'platforms': [167],
            }], {}
        if 'translate.googleapis.com' in url:
            return 200, [[['Explore terras distantes e enfrente máquinas maiores com Aloy pelo Oeste Proibido.', 'Explore...']]], {}
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_translate_ok)
    res_ok = owner_cli.get('/owner/games/title-metadata', params={'title': 'Horizon Forbidden West'})
    assert res_ok.status_code == 200, res_ok.text
    b_ok = res_ok.json()
    assert b_ok['description_language'] == 'pt-BR'
    assert b_ok['description_translated'] is True
    assert b_ok['description_translation_failed'] is False
    assert 'Aloy' in b_ok['description']

    catalog.clear_metadata_cache()

    def fake_translate_fail(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-own', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 20002,
                'name': 'Returnal',
                'slug': 'returnal',
                'summary': 'After crash-landing on a shape-shifting alien planet, Selene must fight for survival.',
                'platforms': [167],
            }], {}
        if 'translate.googleapis.com' in url:
            return 503, {}, {}
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_translate_fail)
    res_fb = owner_cli.get('/owner/games/title-metadata', params={'title': 'Returnal'})
    assert res_fb.status_code == 200, res_fb.text
    b_fb = res_fb.json()
    assert b_fb['description'] == 'After crash-landing on a shape-shifting alien planet, Selene must fight for survival.'
    assert b_fb['description_language'] == 'en'
    assert b_fb['description_translation_failed'] is True
    assert b_fb['description_notice']


def test_title_metadata_translates_english_igdb_genres_for_admin_and_owner(monkeypatch):
    from test_owner import _owner
    adm, _ = admin_api('meta_admin_genres', role='admin')
    owner_cli, _ = _owner('meta_owner_genres')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'test-client-id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'test-client-secret')
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'false')

    def fake_request(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok-g', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 31000,
                'name': 'Cyber Odyssey',
                'slug': 'cyber-odyssey',
                'summary': 'A futuristic action game.',
                'platforms': [167],
                'genres': [
                    {'name': 'Role-playing (RPG)'},
                    {'name': 'Shooter'},
                    {'name': 'Sport'},
                    {'name': "Hack and slash/Beat 'em up"},
                    {'name': 'Soulslike'},
                ],
            }], {}
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_request)
    expected = ['RPG', 'Tiro', 'Esportes', 'Hack and Slash / Beat em up', 'Soulslike']

    res_adm = adm.get('/admin/games/title-metadata', params={'title': 'Cyber Odyssey'})
    assert res_adm.status_code == 200, res_adm.text
    assert res_adm.json()['genres'] == expected

    res_owner = owner_cli.get('/owner/games/title-metadata', params={'title': 'Cyber Odyssey'})
    assert res_owner.status_code == 200, res_owner.text
    assert res_owner.json()['genres'] == expected
