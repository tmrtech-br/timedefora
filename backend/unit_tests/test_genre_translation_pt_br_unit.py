"""Testes unitários do dicionário fixo pt-BR de gêneros (IGDB + Sony Store) e robustez da tradução de descrições."""
from __future__ import annotations

import pytest

from app.services import title_catalog as catalog


IGDB_OFFICIAL_GENRES_PT_BR = {
    'Adventure': 'Aventura',
    'Arcade': 'Arcade',
    'Card & Board Game': 'Cartas e Tabuleiro',
    'Fighting': 'Luta',
    "Hack and slash/Beat 'em up": 'Hack and Slash / Beat em up',
    'Indie': 'Indie',
    'MOBA': 'MOBA',
    'Music': 'Música',
    'Pinball': 'Pinball',
    'Platform': 'Plataforma',
    'Point-and-click': 'Apontar e Clicar',
    'Puzzle': 'Quebra-cabeça',
    'Quiz/Trivia': 'Quiz e Trivia',
    'Racing': 'Corrida',
    'Real Time Strategy (RTS)': 'Estratégia em Tempo Real (RTS)',
    'Role-playing (RPG)': 'RPG',
    'Shooter': 'Tiro',
    'Simulator': 'Simulação',
    'Sport': 'Esportes',
    'Strategy': 'Estratégia',
    'Tactical': 'Tático',
    'Turn-based strategy (TBS)': 'Estratégia por Turnos',
    'Visual Novel': 'Visual Novel',
}

SONY_STORE_ENUMS_PT_BR = {
    'ACTION': 'Ação',
    'ACTION-ADVENTURE': 'Ação e Aventura',
    'ACTION_ADVENTURE': 'Ação e Aventura',
    'ADVENTURE': 'Aventura',
    'ROLE_PLAYING_GAMES': 'RPG',
    'SHOOTER': 'Tiro',
    'SPORTS': 'Esportes',
    'DRIVING/RACING': 'Corrida',
    'DRIVING_RACING': 'Corrida',
    'FIGHTING': 'Luta',
    'HORROR': 'Terror',
    'SURVIVAL': 'Sobrevivência',
    'SURVIVAL_HORROR': 'Terror de Sobrevivência',
    'SIMULATION': 'Simulação',
    'SIMULATOR': 'Simulação',
    'STRATEGY': 'Estratégia',
    'PUZZLE': 'Quebra-cabeça',
    'PLATFORMER': 'Plataforma',
    'FAMILY': 'Família',
    'MUSIC/RHYTHM': 'Música e Ritmo',
    'MUSIC_RHYTHM': 'Música e Ritmo',
    'PARTY': 'Festa',
    'CASUAL': 'Casual',
    'FITNESS': 'Fitness',
    'QUIZ': 'Quiz e Trivia',
    'EDUCATIONAL': 'Educativo',
    'BOARD_GAMES': 'Jogos de Tabuleiro',
    'CARD_GAMES': 'Jogos de Cartas',
    'BRAIN_TRAINING': 'Treino Cerebral',
    'OPEN_WORLD': 'Mundo Aberto',
    'STEALTH': 'Furtividade',
    'SANDBOX': 'Sandbox',
    'BATTLE_ROYALE': 'Battle Royale',
    'ADULT': 'Adulto',
    'UNIQUE': 'Único',
}


@pytest.fixture(autouse=True)
def clean_caches():
    catalog.clear_metadata_cache()
    yield
    catalog.clear_metadata_cache()


@pytest.mark.parametrize('raw_genre,expected', sorted(IGDB_OFFICIAL_GENRES_PT_BR.items()))
def test_translate_all_official_igdb_genres_to_pt_br(raw_genre, expected):
    assert catalog.translate_genre_pt_br(raw_genre) == expected
    assert catalog.translate_genre_pt_br(f'  {raw_genre.lower()}  ') == expected
    assert catalog.translate_genre_pt_br(raw_genre.upper()) == expected


@pytest.mark.parametrize('raw_genre,expected', sorted(SONY_STORE_ENUMS_PT_BR.items()))
def test_translate_sony_store_enums_to_pt_br(raw_genre, expected):
    assert catalog.translate_genre_pt_br(raw_genre) == expected


def test_translate_genre_variations_and_unknown_fallback():
    # Apóstrofo tipográfico e espaços ao redor da barra
    assert catalog.translate_genre_pt_br('Hack and slash / Beat ’em up') == 'Hack and Slash / Beat em up'
    assert catalog.translate_genre_pt_br('Role Playing') == 'RPG'
    assert catalog.translate_genre_pt_br('First-Person Shooter') == 'Tiro'
    assert catalog.translate_genre_pt_br('Action Adventure') == 'Ação e Aventura'

    # Já em português permanecem inalterados
    assert catalog.translate_genre_pt_br('Ação') == 'Ação'
    assert catalog.translate_genre_pt_br('Esporte') == 'Esporte'
    assert catalog.translate_genre_pt_br('Esportes') == 'Esportes'
    assert catalog.translate_genre_pt_br('Mundo Aberto') == 'Mundo Aberto'

    # Desconhecidos preservam valor original normalizado (fallback)
    assert catalog.translate_genre_pt_br('Soulslike') == 'Soulslike'
    assert catalog.translate_genre_pt_br('  Metroidvania   Clássico  ') == 'Metroidvania Clássico'
    assert catalog.translate_genre_pt_br('') == ''


def test_normalize_igdb_metadata_translates_and_deduplicates_genres():
    raw = {
        'id': 1942,
        'name': 'The Witcher 3: Wild Hunt',
        'slug': 'the-witcher-3-wild-hunt',
        'platforms': [48, 167],
        'genres': [
            {'name': 'Role-playing (RPG)'},
            {'name': 'Adventure'},
            {'name': 'RPG'},
            {'name': 'Sport'},
            {'name': 'SPORTS'},
            {'name': 'Hack and slash/Beat \'em up'},
            {'name': 'Soulslike'},
        ],
    }
    meta = catalog.normalize_igdb_metadata(raw)
    assert meta['genres'] == [
        'RPG',
        'Aventura',
        'Esportes',
        'Hack and Slash / Beat em up',
        'Soulslike',
    ]


def test_sony_store_code_lookup_translates_enum_genres():
    def fake_request(method, url, headers, data):
        return 200, {
            'name': 'Resident Evil 4',
            'long_desc': '<p>Sobreviva ao terror.</p>',
            'metadata': {
                'genre': {
                    'values': ['ACTION', 'HORROR', 'SHOOTER', 'SURVIVAL_HORROR', 'CustomGenre'],
                },
            },
        }, {}

    resolved = catalog.resolve_title_by_code('PPSA07411', request=fake_request)
    assert resolved is not None
    assert resolved['genres'] == ['Ação', 'Terror', 'Tiro', 'Terror de Sobrevivência', 'CustomGenre']


def test_fetch_metadata_by_code_preserves_sony_pt_br_description_and_translates_igdb_genres(monkeypatch):
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')
    monkeypatch.delenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', raising=False)
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')

    def fake_request(method, url, headers, data):
        if 'store.playstation.com' in url and '/BR/pt/' in url:
            return 200, {
                'name': 'Gran Turismo 7',
                'long_desc': '<p>O simulador de corrida definitivo para PlayStation 5.</p>',
                'metadata': {'genre': {'values': ['DRIVING/RACING', 'SIMULATION']}},
            }, {}
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 134580,
                'name': 'Gran Turismo 7',
                'slug': 'gran-turismo-7',
                'summary': 'The real driving simulator returns on PlayStation.',
                'platforms': [167],
                'genres': [{'name': 'Racing'}, {'name': 'Simulator'}],
            }], {}
        raise AssertionError(f'URL inesperada: {url}')

    meta = catalog.fetch_metadata_by_code('PPSA01317', request=fake_request, use_cache=False)
    assert meta is not None
    assert meta['genres'] == ['Corrida', 'Simulação']
    assert meta['description'] == 'O simulador de corrida definitivo para PlayStation 5.'
    assert meta['description_language'] == 'pt-BR'
    assert meta['description_translation_failed'] is False


def test_fetch_metadata_by_code_uses_sony_genres_when_igdb_has_none(monkeypatch):
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')

    def fake_request(method, url, headers, data):
        if 'store.playstation.com' in url and '/BR/pt/' in url:
            return 200, {
                'name': 'Astro Playroom',
                'metadata': {'genre': {'values': ['ACTION', 'FAMILY']}},
            }, {}
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 90001,
                'name': 'Astro Playroom',
                'slug': 'astro-playroom',
                'platforms': [167],
                'genres': [],
            }], {}
        raise AssertionError(f'URL inesperada: {url}')

    meta = catalog.fetch_metadata_by_code('PPSA01325', request=fake_request, use_cache=False)
    assert meta is not None
    assert meta['genres'] == ['Ação', 'Família']


@pytest.mark.parametrize(
    'translate_response',
    [
        ('error', TimeoutError('timed out')),
        ('error', OSError('connection reset')),
        ('error', ValueError('invalid json')),
        ('http', (429, {'error': 'rate limited'}, {})),
        ('http', (403, {}, {})),
        ('http', (500, {}, {})),
        ('http', (200, '<html>blocked</html>', {})),
        ('http', (200, '', {})),
        ('http', (200, {}, {})),
        ('http', (200, [], {})),
        ('http', (200, [[]], {})),
        ('http', (200, [[[None, 'orig']]], {})),
        ('http', (200, [[['   ', 'orig']]], {})),
    ],
)
def test_description_translation_failures_degrade_safely_to_english_with_notice_and_safe_log(
    monkeypatch, caplog, translate_response
):
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'true')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')
    kind, payload = translate_response
    unique_marker = 'UNIQUE_ENGLISH_SUMMARY_MARKER_98765'
    summary = f'Explore distant galaxies and fight alien pirates across the universe ({unique_marker}).'

    def fake_request(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 7777,
                'name': 'Space Quest',
                'slug': 'space-quest',
                'summary': summary,
                'platforms': [167],
                'genres': [{'name': 'Adventure'}, {'name': 'Shooter'}],
            }], {}
        if 'translate.googleapis.com' in url:
            if kind == 'error':
                raise payload
            return payload
        raise AssertionError(f'URL inesperada: {url}')

    with caplog.at_level('WARNING', logger=catalog.log.name):
        meta = catalog.fetch_igdb_metadata(title='Space Quest', request=fake_request, use_cache=False)

    assert meta is not None
    # Mesmo com falha na tradução da descrição, gêneros continuam em pt-BR e cadastro não quebra
    assert meta['genres'] == ['Aventura', 'Tiro']
    assert meta['description'] == summary
    assert meta['description_language'] == 'en'
    assert meta['description_translated'] is False
    assert meta['description_translation_failed'] is True
    assert meta['description_notice'] == catalog.DESCRIPTION_FALLBACK_NOTICE
    assert 'description_translate_failed' in caplog.text
    assert unique_marker not in caplog.text


def test_description_translation_flag_on_uses_single_call_when_short_is_prefix_of_long(monkeypatch):
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'true')
    monkeypatch.setenv('IGDB_CLIENT_ID', 'id')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'sec')
    translate_calls = []

    long_summary = (
        'Embark on an unforgettable journey through ancient kingdoms filled with mythical creatures, '
        'hidden temples, tactical combat, and branching choices that shape the fate of the realm.'
    )
    storyline = 'A lone hero awakens to restore the shattered crown.'

    def fake_request(method, url, headers, data):
        if 'oauth2' in url:
            return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
        if 'api.igdb.com/v4/games' in url:
            return 200, [{
                'id': 8888,
                'name': 'Shattered Crown',
                'slug': 'shattered-crown',
                'summary': long_summary,
                'storyline': storyline,
                'platforms': [167],
                'genres': [{'name': 'Role-playing (RPG)'}, {'name': 'Adventure'}],
            }], {}
        if 'translate.googleapis.com' in url:
            translate_calls.append(data)
            return 200, [[
                [
                    'Embarque em uma jornada inesquecível por reinos antigos cheios de criaturas míticas, '
                    'templos ocultos, combate tático e escolhas que moldam o destino do reino.\n'
                    'Um herói solitário desperta para restaurar a coroa despedaçada.',
                    'orig',
                ],
            ]], {}
        raise AssertionError(f'URL inesperada: {url}')

    meta = catalog.fetch_igdb_metadata(title='Shattered Crown', request=fake_request, use_cache=False)
    assert meta is not None
    # Apenas 1 chamada HTTP de tradução: short_description é derivada da tradução da longa quando é prefixo
    assert len(translate_calls) == 1
    assert meta['genres'] == ['RPG', 'Aventura']
    assert meta['description_language'] == 'pt-BR'
    assert meta['description_translated'] is True
    assert meta['description_translation_failed'] is False
    assert meta['description_notice'] is None
    assert meta['description'].startswith('Embarque em uma jornada inesquecível')
    assert meta['short_description'].startswith('Embarque em uma jornada inesquecível')
    assert len(meta['short_description']) <= 140


def test_description_translation_enforces_short_timeout(monkeypatch):
    assert catalog.TRANSLATE_TIMEOUT <= 3.0
    monkeypatch.setenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED', 'true')
    seen_timeouts = []

    def fake_http_call(method, url, headers, data, *, timeout=30):
        seen_timeouts.append(timeout)
        return 200, [[['Aventura espacial.', 'Space adventure.']]], {}

    monkeypatch.setattr(catalog, '_http_call', fake_http_call)
    translated = catalog._translate_text_pt_br('Space adventure.', timeout=99.0)
    assert translated == 'Aventura espacial.'
    assert seen_timeouts == [catalog.TRANSLATE_TIMEOUT]
