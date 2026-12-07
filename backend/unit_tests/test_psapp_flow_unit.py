import ast
from pathlib import Path
from unittest.mock import Mock
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'app/services'


class FlowTests(unittest.TestCase):
    def load(self):
        import runpy
        ns = runpy.run_path(str(ROOT.parent / 'core/errors.py'))
        tree = ast.parse((ROOT / 'psapp_flow.py').read_text(encoding='utf-8'))
        tree.body = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        exec(compile(tree, 'psapp_flow.py', 'exec'), ns)
        return ns

    def test_wrong_or_empty_identity_is_rejected(self):
        ns = self.load()
        from test_psapp_link_data_unit import load_service
        ns['data'] = load_service()
        ns['normalize_account'] = lambda x: x
        for identity in ({'account_id': '999', 'online_id': 'Player_1'},
                         {'account_id': '123', 'online_id': ''}):
            with self.assertRaises(ns['AppError']):
                ns['_identity'](identity, '123')
        self.assertEqual(ns['_identity']({'account_id': '123', 'online_id': 'Player_1'}, '123'),
                         ('123', 'Player_1'))

    def test_flag_is_literal_true(self):
        ns = self.load()
        ns['get_settings'] = Mock()
        for value in (False, None, 'true', 1):
            ns['get_settings'].return_value = {'psapp_link_enabled': value}
            with self.assertRaises(ns['AppError']):
                ns['require_enabled'](object())
        ns['get_settings'].return_value = {'psapp_link_enabled': True}
        ns['require_enabled'](object())


def test_admission_ps4_unchanged_and_ps5_incomplete_blocked(monkeypatch):
    from unittest.mock import MagicMock
    from app.services import psapp_flow as s
    conn = MagicMock()
    monkeypatch.setattr(s, 'get_settings', lambda c: {'psapp_link_enabled': True})
    lookup = Mock(return_value={'code': 'PS4', 'physical_device_id': 'device', 'psn_account_id': None})
    monkeypatch.setattr(s, 'one', lookup)
    s.require_console_link(conn, 'console')
    conn.execute.assert_not_called()
    lookup.side_effect = [{'code': 'PS5', 'physical_device_id': 'device', 'psn_account_id': 'account'}, None]
    import pytest
    with pytest.raises(s.AppError, match='Conclua'):
        s.require_console_link(conn, 'console')
    conn.execute.assert_called_once()
    lookup.reset_mock()
    s.require_console_link(conn, 'console', existing_session=True)
    lookup.assert_not_called()


def test_secrets_masked_and_extra_fields_rejected():
    import pytest
    from pydantic import ValidationError
    from app.services.psapp_flow import IdentifyIn
    body = IdentifyIn(authorization='synthetic-password-proof', revision=1, npsso='synthetic-npsso')
    assert 'synthetic-password-proof' not in repr(body) + body.model_dump_json()
    assert 'synthetic-npsso' not in repr(body) + body.model_dump_json()
    with pytest.raises(ValidationError):
        IdentifyIn(authorization='synthetic-password-proof', revision=1, npsso='synthetic-npsso', owner_id='other')
