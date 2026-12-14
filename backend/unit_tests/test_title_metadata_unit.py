"""Testes unitários de metadados IGDB (sem rede real; transporte injetável)."""
import os
import unittest
from unittest.mock import patch

from app.services import title_catalog as catalog


class TitleMetadataUnitTests(unittest.TestCase):
    def setUp(self):
        catalog.clear_metadata_cache()

    def tearDown(self):
        catalog.clear_metadata_cache()

    def test_normalize_maps_all_fields_respecting_limits_and_never_invents_commercial_fields(self):
        raw = {
            'id': 1942,
            'name': 'The Witcher 3: Wild Hunt',
            'slug': 'the-witcher-3-wild-hunt',
            'summary': 'Um RPG de ação em mundo aberto com história profunda e combate tático. ' * 4,
            'storyline': 'Geralt busca Ciri pelos Reinos do Norte.',
            'platforms': [6, 48, 167, 49],
            'genres': [{'name': 'RPG'}, {'name': 'Aventura'}, {'name': 'RPG'}],
            'cover': {'image_id': 'co1wyy', 'url': '//images.igdb.com/igdb/image/upload/t_thumb/co1wyy.jpg'},
            'artworks': [
                {'image_id': 'ar_portrait', 'width': 600, 'height': 900},
                {'image_id': 'ar_wide', 'width': 1920, 'height': 1080},
            ],
            'screenshots': [{'image_id': 'sc1', 'width': 1280, 'height': 720}],
            'videos': [
                {'video_id': 'abc12345', 'name': 'Gameplay Clip'},
                {'video_id': 'XHrskkHf958', 'name': 'Official Launch Trailer'},
            ],
            'age_ratings': [
                {'category': 1, 'rating': 11},  # ESRB M - ignorado (sem conversão arbitrária)
                {'category': 6, 'rating': 33},  # CLASS_IND 18
            ],
            'release_dates': [
                {'platform': 48, 'date': 1431993600, 'date_format': 0},   # PS4 2015-05-19
                {'platform': 167, 'date': 1670976000, 'date_format': 0},  # PS5 2022-12-14
            ],
        }
        meta = catalog.normalize_igdb_metadata(raw, selected_title='The Witcher 3: Wild Hunt')
        self.assertEqual(meta['external_id'], '1942')
        self.assertEqual(meta['source'], 'igdb')
        self.assertEqual(meta['title'], 'The Witcher 3: Wild Hunt')
        self.assertLessEqual(len(meta['short_description']), 140)
        self.assertTrue(meta['short_description'])
        self.assertLessEqual(len(meta['description']), 5000)
        self.assertIn('Geralt busca Ciri', meta['description'])
        self.assertEqual(meta['cover_url'], 'https://images.igdb.com/igdb/image/upload/t_cover_big/co1wyy.jpg')
        self.assertEqual(meta['banner_url'], 'https://images.igdb.com/igdb/image/upload/t_1080p/ar_wide.jpg')
        self.assertEqual(meta['trailer_url'], 'https://www.youtube.com/watch?v=XHrskkHf958')
        self.assertEqual(meta['platform_codes'], ['PS5', 'PS4'])
        self.assertEqual(meta['genres'], ['RPG', 'Aventura'])
        self.assertEqual(meta['age_rating'], '18')
        self.assertEqual(meta['release_date'], '2022-12-14')
        self.assertEqual(meta['requirements'], '')
        for forbidden in ('min_minutes', 'max_minutes', 'stream_rights_allowed', 'featured_manual', 'is_coming_soon', 'trailer_licensed'):
            self.assertNotIn(forbidden, meta)

    def test_age_rating_never_converts_non_brazilian_ratings(self):
        raw = {
            'id': 10,
            'name': 'Test Game',
            'platforms': [167],
            'age_ratings': [
                {'category': 1, 'rating': 11},  # ESRB
                {'category': 2, 'rating': 5},   # PEGI 18
            ],
        }
        meta = catalog.normalize_igdb_metadata(raw)
        self.assertIsNone(meta['age_rating'])

        # Formato novo IGDB: organization=6 + rating_category.rating
        raw_v2 = {
            'id': 11,
            'name': 'Test Game 2',
            'platforms': [167],
            'age_ratings': [
                {'organization': 6, 'rating_category': {'rating': '14'}},
            ],
        }
        self.assertEqual(catalog.normalize_igdb_metadata(raw_v2)['age_rating'], '14')

    def test_release_date_never_invents_day_or_month(self):
        raw = {
            'id': 20,
            'name': 'Imprecise Release',
            'platforms': [167],
            'release_dates': [
                {'platform': 167, 'date': 1735689600, 'date_format': 2, 'y': 2025},  # YYYY only
                {'platform': 167, 'date': 1740787200, 'date_format': 1, 'y': 2025, 'm': 3},  # YYYYMMMM
                {'platform': 167, 'date_format': 7},  # TBD
            ],
        }
        self.assertIsNone(catalog.normalize_igdb_metadata(raw)['release_date'])

    def test_urls_reject_insecure_or_foreign_domains(self):
        raw = {
            'id': 30,
            'name': 'Bad Urls',
            'platforms': [167],
            'cover': {'url': 'http://images.igdb.com/igdb/image/upload/t_thumb/co1.jpg'},
            'screenshots': [{'url': 'https://evil.example.com/igdb/image/upload/t_1080p/sc1.jpg'}],
            'videos': [{'video_id': 'javascript:alert(1)', 'name': 'Trailer'}],
        }
        meta = catalog.normalize_igdb_metadata(raw)
        self.assertIsNone(meta['cover_url'])
        self.assertIsNone(meta['banner_url'])
        self.assertIsNone(meta['trailer_url'])

    def test_fetch_uses_cache_handles_429_and_never_leaks_credentials(self):
        calls = []

        def fake_request(method, url, headers, data):
            calls.append((method, url, headers, data))
            if 'oauth2' in url:
                return 200, {'access_token': 'SECRET_TOKEN_XYZ', 'expires_in': 3600}, {}
            return 200, [{'id': 99, 'name': 'Astro Bot', 'platforms': [167], 'summary': 'Aventura espacial.'}], {}

        with patch.dict(os.environ, {'IGDB_CLIENT_ID': 'SECRET_ID_123', 'IGDB_CLIENT_SECRET': 'SECRET_PW_456'}):
            first = catalog.fetch_igdb_metadata(external_id='99', request=fake_request)
            second = catalog.fetch_igdb_metadata(external_id='99', request=fake_request)
        self.assertEqual(first['title'], 'Astro Bot')
        self.assertEqual(second['title'], 'Astro Bot')
        # OAuth + 1 IGDB query; segunda chamada veio do cache curto
        self.assertEqual(len(calls), 2)

        catalog.clear_metadata_cache()

        def rate_limited(method, url, headers, data):
            if 'oauth2' in url:
                return 200, {'access_token': 'SECRET_TOKEN_XYZ', 'expires_in': 3600}, {}
            return 429, {'message': 'SECRET_ID_123 rate limit'}, {'Retry-After': '15'}

        with patch.dict(os.environ, {'IGDB_CLIENT_ID': 'SECRET_ID_123', 'IGDB_CLIENT_SECRET': 'SECRET_PW_456'}):
            with self.assertRaises(catalog.CatalogError) as ctx:
                catalog.fetch_igdb_metadata(external_id='99', request=rate_limited)
        self.assertEqual(str(ctx.exception), 'external_rate_limited')
        self.assertNotIn('SECRET', str(ctx.exception))

        # R4: cooldown de 429 bloqueia tempestade imediata sem bater de novo na rede
        with patch.dict(os.environ, {'IGDB_CLIENT_ID': 'SECRET_ID_123', 'IGDB_CLIENT_SECRET': 'SECRET_PW_456'}):
            with self.assertRaises(catalog.CatalogError) as ctx2:
                catalog.fetch_igdb_metadata(external_id='100', request=lambda *a: self.fail('nao deveria chamar rede em cooldown'))
        self.assertEqual(str(ctx2.exception), 'external_rate_limited')

    def test_search_rejects_weak_single_token_match_and_uses_or_platforms(self):
        queries = []

        def fake_request(method, url, headers, data):
            if 'oauth2' in url:
                return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
            queries.append(data.decode('utf-8'))
            if b'Minha Aventura' in data:
                return 200, [
                    {'id': 1, 'name': 'Lord of the Kings', 'platforms': [167]},
                    {'id': 2, 'name': 'Kings', 'platforms': [48]},
                ], {}
            return 200, [
                {'id': 50, 'name': 'Astro Bot', 'platforms': [167], 'summary': 'Exclusivo PS5.'},
            ], {}

        with patch.dict(os.environ, {'IGDB_CLIENT_ID': 'id', 'IGDB_CLIENT_SECRET': 'sec'}):
            miss = catalog.fetch_igdb_metadata(title='Minha Aventura of Kings', request=fake_request)
            hit = catalog.fetch_igdb_metadata(title='Astro Bot', request=fake_request)

        self.assertIsNone(miss)
        self.assertIsNotNone(hit)
        self.assertEqual(hit['external_id'], '50')
        self.assertEqual(hit['platform_codes'], ['PS5'])
        # R3: busca usa [48,167] (OR) e nao (48,167) (AND)
        self.assertTrue(all('where platforms = [48,167];' in q for q in queries))

    def test_cache_by_external_id_preserves_caller_title_and_rejects_dotdot_image_path(self):
        self.assertIsNone(catalog.validate_igdb_image_url('https://images.igdb.com/igdb/image/upload/t_x/../../evil.jpg'))
        self.assertIsNone(catalog.validate_igdb_image_url('https://images.igdb.com/igdb/image/upload//co1.jpg'))

        calls = []

        def fake_request(method, url, headers, data):
            calls.append(url)
            if 'oauth2' in url:
                return 200, {'access_token': 'tok', 'expires_in': 3600}, {}
            return 200, [{'id': 77, 'name': 'Canonical Name', 'platforms': [167]}], {}

        with patch.dict(os.environ, {'IGDB_CLIENT_ID': 'id', 'IGDB_CLIENT_SECRET': 'sec'}):
            first = catalog.fetch_igdb_metadata(external_id='77', title='First Title', request=fake_request)
            second = catalog.fetch_igdb_metadata(external_id='77', title='Second Title', request=fake_request)

        self.assertEqual(len(calls), 2)
        self.assertEqual(first['title'], 'First Title')
        self.assertEqual(first['slug'], 'first-title')
        self.assertEqual(second['title'], 'Second Title')
        self.assertEqual(second['slug'], 'second-title')

    def test_single_flight_token_refresh_prevents_concurrent_oauth_storm(self):
        import concurrent.futures
        import threading

        token_calls = 0
        token_lock = threading.Lock()
        barrier = threading.Barrier(4)

        def fake_request(method, url, headers, data):
            nonlocal token_calls
            if 'oauth2' in url:
                with token_lock:
                    token_calls += 1
                return 200, {'access_token': 'single-tok', 'expires_in': 3600}, {}
            return 200, [{'id': 1, 'name': 'Game', 'platforms': [167]}], {}

        def worker(i):
            barrier.wait(timeout=5)
            return catalog.fetch_igdb_metadata(external_id=str(100 + i), request=fake_request)

        with patch.dict(os.environ, {'IGDB_CLIENT_ID': 'id', 'IGDB_CLIENT_SECRET': 'sec'}):
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(worker, range(4)))

        self.assertEqual(len(results), 4)
        self.assertEqual(token_calls, 1)


if __name__ == '__main__':
    unittest.main()
