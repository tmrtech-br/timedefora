"""Testes unitários (sem DB) para preferência PT-BR, flag de tradução (default off) e fallback em title_catalog."""
from app.services import title_catalog as catalog


def test_pt_br_source_preferred_over_igdb_english_even_with_translation_flag_off(monkeypatch):
    catalog.clear_metadata_cache()
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')
    monkeypatch.delenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', raising=False)
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')

    def fake_request(method, url, headers, data):
        if 'store.playstation.com' in url and '/BR/pt/' in url:
            return 200, {
                'name': 'God of War Ragnarök',
                'long_desc': '<p>Kratos e Atreus embarcam em uma jornada épica pelos Nove Reinos.</p>',
                'images': [{'type': 1, 'url': 'https://image.api.playstation.com/gow.jpg'}],
            }, {}
        if 'store.playstation.com' in url:
            return 404, {}, {}
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'external_games' in url:
            return 200, [], {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 112875,
                'name': 'God of War Ragnarök',
                'slug': 'god-of-war-ragnarok',
                'summary': 'Kratos and Atreus embark on a mythic journey across the Nine Realms.',
                'platforms': [48, 167],
            }], {}
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_request)
    meta = catalog.fetch_metadata_by_code('PPSA08338', use_cache=False)
    assert meta is not None
    assert meta['description'] == 'Kratos e Atreus embarcam em uma jornada épica pelos Nove Reinos.'
    assert meta['description_language'] == 'pt-BR'
    assert meta['description_translated'] is False
    assert meta['description_translation_failed'] is False
    assert meta['description_notice'] is None


def test_translation_flag_off_by_default_makes_zero_translate_calls_and_returns_english_fallback(monkeypatch):
    catalog.clear_metadata_cache()
    monkeypatch.delenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', raising=False)
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')
    translate_calls = []

    def fake_request(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 1942,
                'name': 'The Witcher 3: Wild Hunt',
                'slug': 'the-witcher-3-wild-hunt',
                'summary': 'Geralt of Rivia searches for Ciri across the Northern Kingdoms in this open-world RPG.',
                'platforms': [48, 167],
            }], {}
        if 'translate.googleapis.com' in url:
            translate_calls.append(url)
            raise AssertionError('translate.googleapis.com não deve ser chamado com a flag desligada')
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_request)
    assert catalog.description_translation_enabled() is False
    meta = catalog.fetch_igdb_metadata(title='The Witcher 3', use_cache=False)
    assert meta is not None
    assert translate_calls == []
    assert meta['description'] == 'Geralt of Rivia searches for Ciri across the Northern Kingdoms in this open-world RPG.'
    assert meta['description_language'] == 'en'
    assert meta['description_translated'] is False
    assert meta['description_translation_failed'] is True
    assert meta['description_notice']
    assert 'inglês' in meta['description_notice'].lower()


def test_english_igdb_description_translated_when_flag_on_preserving_proper_nouns(monkeypatch):
    catalog.clear_metadata_cache()
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'true')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')
    captured = []

    def fake_request(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 1942,
                'name': 'The Witcher 3: Wild Hunt',
                'slug': 'the-witcher-3-wild-hunt',
                'summary': 'Geralt of Rivia searches for Ciri across the Northern Kingdoms in this open-world RPG.',
                'platforms': [48, 167],
            }], {}
        if 'translate.googleapis.com' in url:
            captured.append(data.decode('utf-8'))
            return 200, [[
                ['Geralt of Rivia procura por Ciri pelos Reinos do Norte neste RPG de mundo aberto.', 'Geralt...'],
            ]], {}
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_request)
    meta = catalog.fetch_igdb_metadata(title='The Witcher 3', use_cache=False)
    assert meta is not None
    assert len(captured) == 1
    assert 'Geralt of Rivia' in meta['description']
    assert 'Ciri' in meta['description']
    assert meta['description_language'] == 'pt-BR'
    assert meta['description_translated'] is True
    assert meta['description_translation_failed'] is False
    assert meta['description_notice'] is None


def test_english_description_fallback_with_notice_when_translation_fails_with_flag_on(monkeypatch):
    catalog.clear_metadata_cache()
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'true')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')

    def fake_request(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 9999,
                'name': 'Astro Bot',
                'slug': 'astro-bot',
                'summary': 'Join Astro on a brand-new supersized space adventure across more than 50 planets.',
                'platforms': [167],
            }], {}
        if 'translate.googleapis.com' in url:
            raise TimeoutError('translate timeout')
        raise AssertionError(f'URL inesperada: {url}')

    monkeypatch.setattr(catalog, '_request', fake_request)
    meta = catalog.fetch_igdb_metadata(title='Astro Bot', use_cache=False)
    assert meta is not None
    assert meta['description'] == 'Join Astro on a brand-new supersized space adventure across more than 50 planets.'
    assert meta['short_description'] == 'Join Astro on a brand-new supersized space adventure across more than 50 planets.'
    assert meta['description_language'] == 'en'
    assert meta['description_translated'] is False
    assert meta['description_translation_failed'] is True
    assert meta['description_notice']
    assert 'inglês' in meta['description_notice'].lower()
