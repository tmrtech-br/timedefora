"""Unidades do serviço real com dependências de I/O injetadas (sem PostgreSQL).

O loader AST remove somente imports de dependências externas/relativas, para
rodar neste Python sem psycopg/pydantic. Todos os corpos das funções são reais;
integração também importa o módulo normalmente e valida os imports na CI.
"""
import ast
import base64
import binascii
import hashlib
from pathlib import Path
import re
import runpy
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock
from uuid import uuid4


APP = Path(__file__).resolve().parents[1] / 'app'


def load_service():
    errors = runpy.run_path(str(APP / 'core/errors.py'))
    module = ModuleType('psapp_unit')
    module.__dict__.update(errors)
    profile = ast.parse((APP / 'services/profile_policy.py').read_text(encoding='utf-8'))
    pure = [n for n in profile.body if isinstance(n, ast.FunctionDef) and n.name == 'normalize_account']
    module.__dict__.update(re=re, base64=base64, binascii=binascii)
    exec(compile(ast.Module(body=pure, type_ignores=[]), 'profile_policy.py', 'exec'), module.__dict__)
    tree = ast.parse((APP / 'services/psapp_link.py').read_text(encoding='utf-8'))
    tree.body = [n for n in tree.body if not isinstance(n, ast.ImportFrom)
                 or (n.level == 0 and n.module == 'uuid')]
    module.__dict__.update(DeadlockDetected=type('DeadlockDetected', (Exception,), {}),
                           SerializationFailure=type('SerializationFailure', (Exception,), {}))
    exec(compile(tree, 'psapp_link.py', 'exec'), module.__dict__)
    module.one = Mock()
    module.all_ = Mock(return_value=[])
    module.security = SimpleNamespace(sha256=lambda text: hashlib.sha256(text.encode()).hexdigest())
    module.authorization = SimpleNamespace(VERSION='ps-app-link-security-v1',
                                           _context=Mock(), consume=Mock(return_value=uuid4()))
    return module


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.s = load_service()
        self.conn = MagicMock()
        self.p = SimpleNamespace(user_id=uuid4(), session_id=uuid4())
        self.account = uuid4()
        self.token = 'synthetic-one-use-authorization'
        self.notice = self.s.notice()

    def accept(self, **overrides):
        args = dict(notice_version=self.notice['version'], notice_hash=self.notice['hash'], accepted=True)
        args.update(overrides)
        return self.s.register_acceptance(self.conn, self.p, self.account, self.token, **args)

    def test_notice_and_checkbox_rejected_before_io(self):
        for overrides in ({'accepted': False}, {'accepted': 1}, {'notice_hash': '0' * 64},
                          {'notice_version': 'stale'}):
            with self.assertRaises(self.s.AppError):
                self.accept(**overrides)
        self.s.one.assert_not_called()
        self.s.authorization.consume.assert_not_called()

    def test_acceptance_uses_same_transaction_and_no_credentials(self):
        result = {'id': uuid4(), 'notice_version': self.notice['version'], 'notice_hash': self.notice['hash']}
        self.s.one.side_effect = [{'version': self.notice['version']}, None, result]
        self.assertEqual(self.accept(), result)
        self.assertIs(self.s.authorization.consume.call_args.args[0], self.conn)
        sql, params = self.s.one.call_args.args[1:]
        self.assertEqual(sql.count('%s'), len(params))
        self.assertIn('insert into psapp_acceptances', sql)
        self.assertNotIn(self.token, repr(params))
        self.assertEqual(params[:3], (self.p.user_id, self.p.session_id, self.account))
        self.assertNotIn('password_hash', sql)
        self.assertNotIn('npsso', sql)

    def test_retry_is_idempotent_but_revalidates_security(self):
        saved = {'id': uuid4(), 'notice_version': self.notice['version'], 'notice_hash': self.notice['hash']}
        self.s.one.side_effect = [{'version': self.notice['version']}, saved]
        self.assertEqual(self.accept(), saved)
        self.s.authorization._context.assert_called_once()
        self.s.authorization.consume.assert_not_called()

    def test_failed_write_propagates_to_transaction_rollback(self):
        self.s.one.side_effect = [{'version': self.notice['version']}, None, RuntimeError('write failed')]
        with self.assertRaises(RuntimeError):
            self.accept()
        self.assertIs(self.conn.transaction.return_value.__exit__.call_args.args[0], RuntimeError)

    def old_link(self, state='active', revision=2):
        return dict(psn_account_id=self.account, state=state, revision=revision,
                    confirmed_at=None, revoked_at=None, cleanup_pending=False,
                    vault_ref=uuid4(), acceptance_id=uuid4(),
                    confirmed_account_id='12345', confirmed_online_id='Player_1')

    def test_revoke_invalidates_authorizations_and_hides_private_fields(self):
        old = self.old_link()
        result = {key: old[key] for key in self.s.PUBLIC_FIELDS.split(', ')}
        result.update(state='revoked', revision=3, cleanup_pending=True)
        self.s.one.side_effect = [{'id': self.account}, old, result]
        got = self.s.mark_state(self.conn, self.account, 'revoked', expected_revision=2)
        self.assertEqual(got, result)
        self.assertTrue(got['cleanup_pending'])
        sql, params = self.s.one.call_args.args[1:]
        self.assertEqual(sql.count('%s'), len(params))
        self.assertIn('revision=revision+1', sql)
        self.assertIsNone(params[7])  # referência utilizável removida
        self.assertIn('consumed_at is null', self.conn.execute.call_args.args[0])
        self.assertNotIn('vault_ref', got)
        self.assertNotIn('confirmed_online_id', got)

    def test_revoke_retry_does_not_increment_revision(self):
        old = self.old_link('revoked', revision=3)
        self.s.one.side_effect = [{'id': self.account}, old]
        result = self.s.mark_state(self.conn, self.account, 'revoked', expected_revision=2)
        self.assertEqual(result['revision'], 3)
        self.assertEqual(self.s.one.call_count, 2)

    def test_stale_revision_rejected(self):
        self.s.one.side_effect = [{'id': self.account}, self.old_link()]
        with self.assertRaises(self.s.AppError) as error:
            self.s.mark_state(self.conn, self.account, 'revoked', expected_revision=1)
        self.assertEqual(error.exception.code, 'psapp_revision')

    def test_busy_hardware_blocks_state_change(self):
        self.s.all_.return_value = [{'id': uuid4()}]
        self.s.one.side_effect = [{'id': self.account}, self.old_link(), {'busy': True}]
        with self.assertRaises(self.s.AppError) as error:
            self.s.mark_state(self.conn, self.account, 'revoked', expected_revision=2)
        self.assertEqual(error.exception.code, 'app_link_busy')
        self.assertIn('physical_console_devices set revision=revision+1', self.conn.execute.call_args.args[0])

    def test_active_requires_current_acceptance(self):
        old = self.old_link('incomplete', revision=1)
        self.s.one.side_effect = [{'id': self.account, 'account_id': '12345'}, old, None]
        with self.assertRaises(self.s.AppError) as error:
            self.s.mark_state(self.conn, self.account, 'active', expected_revision=1,
                              acceptance_id=uuid4(), vault_ref=uuid4(),
                              confirmed_account_id='12345', confirmed_online_id='Player_1')
        self.assertEqual(error.exception.code, 'psapp_acceptance')

    def test_remote_play_base64_identity_uses_existing_normalization(self):
        old = self.old_link('incomplete', revision=1)
        old['vault_ref'] = None
        encoded = base64.b64encode((12345).to_bytes(8, 'little')).decode()
        self.s.one.side_effect = [{'id': self.account, 'account_id': encoded}, old, {'id': uuid4()}, {'state': 'active'}]
        result = self.s.mark_state(self.conn, self.account, 'active', expected_revision=1,
                                  acceptance_id=uuid4(), vault_ref=uuid4(),
                                  confirmed_account_id='12345', confirmed_online_id='Player_1')
        self.assertEqual(result['state'], 'active')

    def test_reject_secrets_as_vault_and_identity_references(self):
        for overrides in ({'vault_ref': 'secret-token'}, {'confirmed_account_id': '0'},
                          {'confirmed_account_id': str(2**64)}, {'confirmed_online_id': 'secret token'}):
            args = dict(acceptance_id=uuid4(), vault_ref=uuid4(),
                        confirmed_account_id='12345', confirmed_online_id='Player_1')
            args.update(overrides)
            with self.assertRaises(ValueError):
                self.s.mark_state(self.conn, self.account, 'active', expected_revision=1, **args)
        self.s.one.assert_not_called()

    def test_active_retry_still_checks_remote_play_identity(self):
        old = self.old_link()
        self.s.one.side_effect = [{'id': self.account, 'account_id': '98765'}, old]
        with self.assertRaises(self.s.AppError) as error:
            self.s.mark_state(self.conn, self.account, 'active', expected_revision=2,
                              acceptance_id=old['acceptance_id'], vault_ref=old['vault_ref'],
                              confirmed_account_id='12345', confirmed_online_id='Player_1')
        self.assertEqual(error.exception.code, 'psapp_identity')

    def test_serialization_failure_is_sanitized(self):
        self.s.one.side_effect = self.s.SerializationFailure('synthetic private detail')
        with self.assertRaises(self.s.AppError) as error:
            self.s.mark_state(self.conn, self.account, 'revoked', expected_revision=1)
        self.assertEqual(error.exception.code, 'app_link_busy')
        self.assertNotIn('synthetic private detail', str(error.exception))


if __name__ == '__main__':
    unittest.main()
