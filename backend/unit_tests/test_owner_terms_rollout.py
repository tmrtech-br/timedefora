"""Regressões MEL-0039 executáveis sem PostgreSQL ou dependências de API."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.core.errors import AppError
from app.services import owner_terms


class RolloutTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2027, 2, 1, tzinfo=timezone.utc)
        self.settings = {
            'owner_terms_v21_enabled': True,
            'owner_terms_v21_starts_at': self.start.isoformat(),
            'owner_terms_v21_notice_at': (self.start - timedelta(days=30)).isoformat(),
        }

    def test_disabled_keeps_existing_behavior_even_with_invalid_dates(self):
        self.assertIsNone(owner_terms.rollout({'owner_terms_v21_enabled': False}, self.start))
        self.assertIsNone(owner_terms.rollout({'owner_terms_v21_enabled': 'true'}, self.start))

    def test_notice_and_activation_boundary(self):
        before = owner_terms.rollout(self.settings, self.start - timedelta(days=30))
        self.assertFalse(before['active'])
        self.assertEqual(before['version'], '2.1')
        self.assertTrue(owner_terms.rollout(self.settings, self.start)['active'])

    def test_invalid_or_short_notice_cannot_activate(self):
        for value in ('', '2027-02-01', 'invalid', '2027-02-01T00:00:00'):
            with self.subTest(value=value), self.assertRaises(AppError):
                owner_terms.rollout({**self.settings, 'owner_terms_v21_starts_at': value}, self.start)
        with self.assertRaises(AppError):
            owner_terms.rollout({**self.settings, 'owner_terms_v21_notice_at': self.start.isoformat()}, self.start)

    def test_hash_changes_with_rendered_text_or_version(self):
        term = {'id': 'document', 'version': '2.1', 'body': '## Texto\n30%'}
        digest = owner_terms.fingerprint(term)
        self.assertEqual(digest, owner_terms.fingerprint(dict(term)))
        self.assertNotEqual(digest, owner_terms.fingerprint({**term, 'body': '## Texto\n40%'}))
        self.assertNotEqual(digest, owner_terms.fingerprint({**term, 'version': '2.2'}))

    def test_stale_or_missing_confirmation_rejected(self):
        term = {'id': 'document', 'version': '2.1', 'body': '## Texto'}
        for value in (None, 'stale'):
            with self.assertRaises(AppError):
                owner_terms.confirm_text(term, value)
        owner_terms.confirm_text(term, owner_terms.fingerprint(term))

    def test_activation_during_reservation_rechecks_owner(self):
        class Conn:
            def execute(self, sql, params=None):
                row = {'id': 'candidate'} if 'policy_documents' in sql else None
                return type('Row', (), {'fetchone': lambda _: row})()
        with patch.object(owner_terms, 'get_settings', return_value=self.settings), \
             patch.object(owner_terms.timeutil, 'now', return_value=self.start):
            with self.assertRaises(AppError) as raised:
                owner_terms.require_sale_acceptance(Conn(), 'owner')
            self.assertEqual(raised.exception.code, 'owner_terms_required')
            owner_terms.require_sale_acceptance(Conn(), None)

    def test_existing_acceptance_allows_sale_but_other_version_does_not(self):
        class Conn:
            def __init__(self, accepted):
                self.accepted = accepted

            def execute(self, sql, params=None):
                row = {'id': 'candidate'} if 'policy_documents' in sql else (
                    {'ok': 1} if params == ('owner', 'candidate') and self.accepted else None)
                return type('Row', (), {'fetchone': lambda _: row})()

        with patch.object(owner_terms, 'get_settings', return_value=self.settings), \
             patch.object(owner_terms.timeutil, 'now', return_value=self.start):
            owner_terms.require_sale_acceptance(Conn(True), 'owner')
            with self.assertRaises(AppError):
                owner_terms.require_sale_acceptance(Conn(False), 'owner')

    def test_candidate_unavailable_fails_closed_only_after_activation(self):
        class Conn:
            def execute(self, sql, params=None):
                row = {'id': 'old', 'version': '2.0'} if 'is_current' in sql else None
                return type('Row', (), {'fetchone': lambda _: row})()

        with patch.object(owner_terms, 'get_settings', return_value=self.settings), \
             patch.object(owner_terms.timeutil, 'now', return_value=self.start - timedelta(seconds=1)):
            self.assertEqual(owner_terms.document(Conn())['version'], '2.0')
        with patch.object(owner_terms, 'get_settings', return_value=self.settings), \
             patch.object(owner_terms.timeutil, 'now', return_value=self.start):
            with self.assertRaises(AppError):
                owner_terms.document(Conn())

    def test_cannot_forge_notice_timestamp_or_enable_unreviewed_candidate(self):
        with self.assertRaises(AppError):
            owner_terms.validate_setting(None, 'owner_terms_v21_notice_at', self.start.isoformat())
        settings = {**self.settings, 'owner_terms_v21_enabled': False}
        class Conn:
            def execute(self, sql, params=None):
                return type('Row', (), {'fetchone': lambda _: None})()
        with patch.object(owner_terms, 'get_settings', return_value=settings), \
             patch.object(owner_terms.timeutil, 'now', return_value=self.start - timedelta(days=31)):
            with self.assertRaises(AppError) as raised:
                owner_terms.validate_setting(Conn(), 'owner_terms_v21_enabled', True)
            self.assertEqual(raised.exception.code, 'owner_terms_review_required')


if __name__ == '__main__':
    unittest.main()


def test_consulta_reusa_snapshot_mas_reserva_revalida_parametro_atual(monkeypatch):
    from types import SimpleNamespace
    from app.services import settings_store
    now = datetime(2027, 2, 1, tzinfo=timezone.utc)
    values = {'owner_terms_v21_enabled': False, 'owner_terms_v21_starts_at': now.isoformat(),
              'owner_terms_v21_notice_at': (now - timedelta(days=30)).isoformat()}
    reads = []
    monkeypatch.setattr(settings_store, '_read_settings', lambda conn: (reads.append(1) or dict(values)))
    monkeypatch.setattr(owner_terms.timeutil, 'now', lambda: now)
    conn = SimpleNamespace(execute=lambda sql, args: SimpleNamespace(
        fetchone=lambda: {'id': 'candidate'} if 'policy_documents' in sql else None))
    with settings_store.settings_snapshot():
        assert owner_terms.sale_policy_id(conn) is None
        values['owner_terms_v21_enabled'] = True
        assert owner_terms.sale_policy_id(conn) is None
        with unittest.TestCase().assertRaises(AppError):
            owner_terms.require_sale_acceptance(conn, 'owner')
    assert len(reads) == 2


def test_publicacao_audita_substituicao_do_rollout(monkeypatch):
    from app.core import db
    from types import SimpleNamespace
    events = []
    monkeypatch.setattr(owner_terms, 'get_settings', lambda conn: {'owner_terms_v21_enabled': True})
    monkeypatch.setattr(db, 'audit_event', lambda *args, **kwargs: events.append((args, kwargs)))
    conn = SimpleNamespace(execute=lambda *args: None)
    owner_terms.prepare_publication(conn, '2.4')
    assert len(events) == 1
    assert events[0][0][1:] == ('settings.changed', 'global_settings', 'owner_terms_v21_enabled')
    assert events[0][1]['details'] == {'previous_value': True, 'new_value': False, 'version': '2.4'}
