"""Validação da recusa sem banco nem dependências externas."""
import unittest
from pathlib import Path

from app.core.errors import AppError
from app.services import profile_policy


class RejectionPolicyTests(unittest.TestCase):
    def test_rejection_migration_uses_its_own_version(self):
        migrations = Path(__file__).resolve().parents[1] / 'migrations'
        rejection = migrations / '072_console_profile_rejection.sql'
        self.assertTrue(rejection.is_file())
        self.assertEqual(list(migrations.glob('072_*.sql')), [rejection])
        self.assertFalse((migrations / '071_console_profile_rejection.sql').exists())

    def test_reason_is_required_trimmed_and_bounded(self):
        for reason in (None, '', '   ', 'curto', 'x' * 1001, 'texto\x00invalido'):
            with self.subTest(reason=repr(reason)), self.assertRaises(AppError):
                profile_policy.validate_rejection_reason(reason)
        self.assertEqual(profile_policy.validate_rejection_reason('  Ajuste o nome.  '), 'Ajuste o nome.')
        self.assertEqual(profile_policy.validate_rejection_reason('x' * 10), 'x' * 10)
        self.assertEqual(profile_policy.validate_rejection_reason('x' * 1000), 'x' * 1000)

    def test_projection_exposes_only_rejection_metadata(self):
        row = {'state': 'recusado', 'rejection_reason': 'Ajuste o nome.',
               'rejected_by': 'actor', 'rejected_at': 'now', 'expected_account_enc': 'secret'}
        result = profile_policy.public_profile(row)
        for key in ('rejection_reason', 'rejected_by', 'rejected_at'):
            self.assertEqual(result[key], row[key])
        self.assertNotIn('expected_account_enc', result)
