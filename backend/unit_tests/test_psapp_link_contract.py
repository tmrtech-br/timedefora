"""Contratos puros MEL-0074 P2, executáveis também sem dependências do backend."""
import ast
import hashlib
from pathlib import Path
import re
import unittest
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / 'migrations' / '084_psapp_link_data.sql'
SERVICE = ROOT / 'app' / 'services' / 'psapp_link.py'


class DataContractTests(unittest.TestCase):
    def test_additive_schema_and_private_inventory(self):
        sql = MIGRATION.read_text(encoding='utf-8').lower()
        for name in ('psapp_notices', 'psapp_acceptances', 'psapp_links', 'psapp_inventory_snapshots'):
            self.assertIn('create table if not exists public.' + name, sql)
        self.assertIn('references public.ps5_console_selections', sql)
        self.assertNotIn('duid', sql)
        self.assertNotRegex(sql, r'\b(?:update|delete from)\s+(?:public\.)?(?:game_sessions|psn_accounts)\b')

    def test_immutable_records_and_legacy_backfill(self):
        sql = MIGRATION.read_text(encoding='utf-8').lower()
        self.assertIn('before update or delete', sql)
        self.assertIn('before truncate', sql)
        self.assertIn("'incomplete'", sql)
        self.assertIn("p.code='ps5'", sql)
        self.assertIn('on conflict', sql)
        self.assertIn('enable row level security', sql)

    def test_versioned_notice_hash_and_approved_phrase(self):
        # Só carrega constantes e funções puras: nenhuma conexão/importação do app.
        tree = ast.parse(SERVICE.read_text(encoding='utf-8'))
        nodes = [node for node in tree.body if isinstance(node, (ast.Assign, ast.FunctionDef))
                 and (isinstance(node, ast.Assign) or node.name in ('notice', '_validate_notice', '_identity'))]
        namespace = {'hashlib': hashlib, 're': re, 'UUID': UUID,
                     'conflict': lambda *args: ValueError('invalid notice')}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVICE), 'exec'), namespace)
        notice = namespace['notice']()
        sql = MIGRATION.read_text(encoding='utf-8')
        seeded = re.search(r"from \(values \(\s*'([^']*)'\)\) as notice", sql).group(1)
        self.assertEqual(seeded, notice['text'])
        self.assertEqual(notice['hash'], hashlib.sha256(notice['text'].encode('utf-8')).hexdigest())
        self.assertIn('Em caso de dúvidas, consulte os Termos de Serviço da PlayStation', notice['text'])
        self.assertIn('https://www.playstation.com/pt-br/legal/terms-of-service/', notice['text'])
        namespace['_validate_notice'](notice['version'], notice['hash'])
        for version, digest in [('old', notice['hash']), (notice['version'], '0' * 64)]:
            with self.assertRaises(ValueError):
                namespace['_validate_notice'](version, digest)
        self.assertEqual(namespace['_identity']('12345', 'Player_1'), ('12345', 'Player_1'))
        for account, online in [('token-secret', 'Player_1'), ('12345', ''), ('12345', 'token secret'),
                                ('0', 'Player_1'), (str(2**64), 'Player_1')]:
            with self.assertRaises(ValueError):
                namespace['_identity'](account, online)


if __name__ == '__main__':
    unittest.main()
