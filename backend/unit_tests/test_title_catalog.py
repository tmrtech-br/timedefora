"""Regressões sem rede/banco: python -m unittest unit_tests.test_title_catalog."""
import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from app.services import title_catalog as catalog


class MemoryStore:
    def __init__(self):
        self.rows = {}
        self.audits = []

    def write(self, source, batch):
        inserted = updated = 0
        for row in batch:
            key = source, row['external_id']
            if key not in self.rows:
                inserted += 1
            elif self.rows[key] != row:
                updated += 1
            self.rows[key] = row
        return inserted, updated

    def audit(self, summary):
        self.audits.append(summary.copy())


class FakeClient:
    source = 'igdb'

    def pages(self):
        yield [{'id': 1, 'name': 'Pokémon', 'platforms': ['PS4']}]


class CatalogTests(unittest.TestCase):
    def test_search_accent_prefix_and_combined_pagination_without_catalog_cap(self):
        names = ['The War', 'Wár', 'WAR', 'Pokémon']
        self.assertEqual(catalog.suggest(names, 'wár', 5, 0)['titles'], ['Wár', 'The War'])
        self.assertEqual(catalog.suggest(names, 'POKEMON', 5, 0)['titles'], ['Pokémon'])
        catalog_names = ['Pokémon', 'A Catalog', *[f'Game {i:05}' for i in range(6000)]]
        def search(q, limit, offset, exclude):
            return catalog.suggest([n for n in catalog_names if catalog.fold(n) not in exclude], q, limit, offset)
        page = catalog.combined_suggestions(['Pokémon', 'System'], '', 3, 0, search)
        self.assertEqual(page['titles'], ['Pokémon', 'System', 'A Catalog'])
        self.assertEqual(page['total'], 6003)
        self.assertEqual(catalog.combined_suggestions(['Pokémon', 'System'], '', 2, 1, search)['titles'], ['System', 'A Catalog'])
        self.assertEqual(len(catalog.combined_suggestions([], '', 2, 5500, search)['titles']), 2)

    def test_empty_catalog_preserves_system_results(self):
        def empty(q, limit, offset, exclude):
            return {'titles': [], 'total': 0, 'has_more': False}
        self.assertEqual(catalog.combined_suggestions(['War'], 'war', 30, 0, empty),
                         {'titles': ['War'], 'total': 1, 'has_more': False, 'system_total': 1})

    def test_sync_idempotent_and_update(self):
        store = MemoryStore()
        first = catalog.sync_catalog(client=FakeClient(), store=store)
        second = catalog.sync_catalog(client=FakeClient(), store=store)
        self.assertEqual((first['read'], first['inserted'], first['updated']), (1, 1, 0))
        self.assertEqual((second['inserted'], second['updated']), (0, 0))
        self.assertEqual(store.rows['igdb', '1']['name_folded'], 'pokemon')
        class Changed(FakeClient):
            def pages(self):
                yield [{'id': 1, 'name': 'Pokémon II', 'platforms': ['PS5']}]
        self.assertEqual(catalog.sync_catalog(client=Changed(), store=store)['updated'], 1)

    def test_partial_failure_preserves_data_and_never_logs_secret(self):
        class Broken(FakeClient):
            def pages(self):
                yield from super().pages()
                raise RuntimeError('SECRET_SENTINEL https://example.invalid?key=SECRET_SENTINEL')
        store = MemoryStore()
        output = io.StringIO()
        with redirect_stderr(output), self.assertLogs(level='DEBUG') as logs:
            import logging
            logging.getLogger('catalog-test').info('test started')
            summary = catalog.sync_catalog(client=Broken(), store=store)
        self.assertEqual(len(store.rows), 1)
        self.assertTrue(summary['error'])
        self.assertNotIn('SECRET_SENTINEL', repr(summary) + repr(store.audits) + output.getvalue() + repr(logs.output))

    def test_import_csv_json_and_idempotency(self):
        store = MemoryStore()
        csv = io.StringIO('name\nPokémon\nPOKEMON\nWar\n')
        result = catalog.import_titles(csv, 'csv', store=store)
        self.assertEqual(result['inserted'], 2)
        result = catalog.import_titles(io.StringIO('["Pokémon", {"name":"War"}]'), 'json', store=store)
        self.assertEqual(result['inserted'], 0)

    def test_runtime_configuration_missing_credentials_is_sanitized(self):
        with patch.dict('os.environ', {'TITLE_CATALOG_SOURCE': 'rawg', 'RAWG_API_KEY': ''}, clear=True):
            result = catalog.sync_catalog(store=MemoryStore())
        self.assertEqual(result['source'], 'rawg')
        self.assertEqual(result['error'], 'credentials_missing')

    def test_igdb_oauth_filter_pagination_retry(self):
        calls, sleeps = [], []
        def request(method, url, headers, data):
            calls.append((method, url, headers, data))
            if 'oauth2' in url:
                return 200, {'access_token': 'test-token', 'expires_in': 3600}, {}
            if len(calls) == 2:
                return 429, {}, {'Retry-After': '2'}
            if b'offset 0;' in data:
                return 200, [{'id': i, 'name': str(i), 'platforms': [48, 167]} for i in range(500)], {}
            return 200, [], {}
        with patch.dict('os.environ', {'IGDB_CLIENT_ID': 'fake-id', 'IGDB_CLIENT_SECRET': 'fake-secret'}):
            pages = list(catalog.IgdbClient(request=request, sleep=sleeps.append).pages())
        self.assertEqual(len(pages[0]), 500)
        self.assertEqual(pages[0][0]['platforms'], ['PS4', 'PS5'])
        self.assertIn(b'platforms = (48,167)', calls[1][3])
        self.assertIn(b'offset 500;', calls[-1][3])
        self.assertIn(2, sleeps)
        self.assertEqual(calls[0][0], 'POST')
        self.assertIn(b'grant_type=client_credentials', calls[0][3])

    def test_rawg_filters_platforms_and_does_not_follow_next_url(self):
        calls = []
        def request(method, url, headers, data):
            calls.append(url)
            return 200, {'next': 'https://untrusted.invalid' if len(calls) == 1 else None,
                         'results': [{'id': len(calls), 'name': 'War', 'platforms': [{'platform': {'id': 187}}]}]}, {}
        with patch.dict('os.environ', {'RAWG_API_KEY': 'fake-key'}):
            pages = list(catalog.RawgClient(request=request, sleep=lambda _: None).pages())
        self.assertEqual(len(pages), 2)
        self.assertTrue(all(url.startswith('https://api.rawg.io/api/games?') for url in calls))
        self.assertIn('platforms=18%2C187', calls[0])
        self.assertIn('page=2', calls[1])

    def test_retry_exhaustion_is_bounded_and_sanitized(self):
        calls = []
        def request(*args):
            calls.append(1)
            raise OSError('SECRET_SENTINEL')
        with patch.dict('os.environ', {'RAWG_API_KEY': 'fake-key'}):
            result = catalog.sync_catalog(client=catalog.RawgClient(request=request, sleep=lambda _: None), store=MemoryStore())
        self.assertEqual(len(calls), 4)
        self.assertEqual(result['error'], 'external_unavailable')

    def test_invalid_platform_and_id_are_not_persisted(self):
        class Invalid(FakeClient):
            def pages(self):
                yield [{'id': 1, 'name': 'Xbox Only', 'platforms': ['XBOX']}]
        store = MemoryStore()
        self.assertEqual(catalog.sync_catalog(client=Invalid(), store=store)['error'], 'invalid_title')
        self.assertEqual(store.rows, {})
        with self.assertRaises(catalog.CatalogError):
            catalog._normalize({'id': None, 'name': 'War', 'platforms': ['PS5']}, 'igdb')

    def test_retry_after_long_delay_stops_instead_of_ignoring_quota(self):
        with patch.dict('os.environ', {'RAWG_API_KEY': 'fake-key'}):
            client = catalog.RawgClient(request=lambda *args: (429, {}, {'Retry-After': '3600'}), sleep=lambda _: None)
            self.assertEqual(catalog.sync_catalog(client=client, store=MemoryStore())['error'], 'external_rate_limited')

    def test_weekly_disabled_and_scheduling_does_not_block_caller(self):
        with patch.dict('os.environ', {}, clear=True), patch.object(catalog, 'sync_catalog') as sync:
            self.assertEqual(catalog.weekly_sync(), {'skipped': True})
            self.assertEqual(catalog.schedule_weekly_sync(), {'skipped': True})
            sync.assert_not_called()
        with patch.dict('os.environ', {'TITLE_CATALOG_WEEKLY_ENABLED': 'true'}), \
                patch.object(catalog, '_weekly_next_check', 0), patch.object(catalog.threading, 'Thread') as thread:
            self.assertEqual(catalog.schedule_weekly_sync(), {'scheduled': True})
            thread.return_value.start.assert_called_once()
            self.assertEqual(catalog.schedule_weekly_sync(), {'skipped': True})

    def test_redirects_are_not_followed(self):
        self.assertIsNone(catalog._NoRedirect().redirect_request(None, None, 302, '', {}, 'https://other.invalid'))


if __name__ == '__main__':
    unittest.main()
