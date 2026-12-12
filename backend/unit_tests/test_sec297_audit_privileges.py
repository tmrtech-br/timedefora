"""SEC-297: PostgreSQL local efemero; nunca usa DSN ou banco existente.

Executar: python -m unittest discover -s backend/unit_tests -p test_sec297_audit_privileges.py -v
PG_BIN opcional; procura tambem no PATH e nas instalacoes locais usuais.
"""
import os
from pathlib import Path
import socket
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / 'migrations/103_revoke_audit_row_change.sql'


def postgres_bin():
    """Descobre uma instalacao completa; nunca conecta a um servidor existente."""
    suffix = '.exe' if os.name == 'nt' else ''
    if os.environ.get('PG_BIN'):
        candidates = [Path(os.environ['PG_BIN'])]
    else:
        candidates = [Path(found).parent for name in ('pg_ctl', 'initdb')
                      if (found := shutil.which(name))]
        roots = (Path('/usr/lib/postgresql'), Path('/usr/pgsql'),
                 Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'PostgreSQL')
        candidates += [directory for root in roots for directory in sorted(root.glob('*/bin'), reverse=True)]
        candidates += sorted(Path('/usr').glob('pgsql-*/bin'), reverse=True)
        candidates += [Path('/opt/homebrew/opt/postgresql/bin'), Path('/usr/local/opt/postgresql/bin')]
    for directory in candidates:
        if all((directory / (name + suffix)).is_file() for name in ('initdb', 'pg_ctl', 'psql')):
            return directory
    if os.environ.get('PG_BIN'):
        raise RuntimeError('PG_BIN definido, mas initdb, pg_ctl ou psql nao encontrados')
    if os.environ.get('CI'):
        raise RuntimeError('CI exige PostgreSQL local: teste SEC-297 nao pode ser ignorado')
    raise unittest.SkipTest('PostgreSQL local indisponivel (initdb, pg_ctl, psql)')


class PostgresDiscovery(unittest.TestCase):
    def test_missing_installation_skips_only_outside_ci(self):
        with patch.dict(os.environ, {}, clear=True), patch('shutil.which', return_value=None), \
                patch.object(Path, 'glob', return_value=[]), patch.object(Path, 'is_file', return_value=False):
            with self.assertRaises(unittest.SkipTest):
                postgres_bin()
            with patch.dict(os.environ, {'CI': 'true'}):
                with self.assertRaisesRegex(RuntimeError, 'CI exige PostgreSQL'):
                    postgres_bin()
            with patch.dict(os.environ, {'PG_BIN': '/missing/postgres'}):
                with self.assertRaisesRegex(RuntimeError, 'PG_BIN definido'):
                    postgres_bin()


class AuditPrivileges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin = postgres_bin()
        cls.temp = tempfile.TemporaryDirectory(prefix='sec297_')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.data = Path(cls.temp.name) / 'data'
        cls.log = Path(cls.temp.name) / 'postgres.log'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            cls.port = str(sock.getsockname()[1])
        cls.run_pg('initdb', '-D', str(cls.data), '-U', 'postgres', '-A', 'trust', '--no-locale', '-E', 'UTF8')
        options = f'-c listen_addresses=127.0.0.1 -p {cls.port}'
        if os.name != 'nt':
            # O runner nao pode escrever no socket global /var/run/postgresql.
            options += f' -k "{cls.temp.name}"'
        try:
            cls.run_pg('pg_ctl', '-D', str(cls.data), '-l', str(cls.log),
                       '-o', options, '-w', 'start')
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            log = cls.log.read_text(encoding='utf-8', errors='replace') if cls.log.exists() else '(log ausente)'
            raise RuntimeError(f'Falha ao iniciar PostgreSQL SEC-297; postgres.log:\n{log}') from error
        cls.addClassCleanup(cls.cleanup)

    @classmethod
    def cleanup(cls):
        cls.run_pg('pg_ctl', '-D', str(cls.data), '-m', 'immediate', '-w', 'stop')

    @classmethod
    def run_pg(cls, name, *args, input=None, check=True):
        if name == 'pg_ctl':
            # Windows: o servidor herda handles; pipes impedem communicate() de terminar.
            with tempfile.TemporaryFile() as output:
                return subprocess.run([str(cls.bin / ('pg_ctl.exe' if os.name == 'nt' else 'pg_ctl')), *args],
                                      stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                      check=check, timeout=30,
                                      creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        return subprocess.run([str(cls.bin / (name + '.exe' if os.name == 'nt' else name)), *args],
                              input=input, text=True, capture_output=True, check=check,
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)

    def sql(self, statement, check=True):
        result = self.run_pg('psql', '-X', '-h', '127.0.0.1', '-p', self.port,
                             '-U', 'postgres', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1',
                             '-At', input=statement, check=check)
        return result

    def test_privileges_triggers_and_rollback(self):
        # Corpo real mais recente, sem executar dependencias/migrations alheias.
        source = (ROOT / 'migrations/093_account_deletion.sql').read_text(encoding='utf-8')
        function = source[source.index('create or replace function public.audit_row_change()'):]
        self.sql('''create table public.audit_logs (
            source text, action text, table_name text, record_id text, actor_user_id uuid,
            actor_ip text, request_id text, old_data jsonb, new_data jsonb, changed_fields text[]);
            create table public.sec297_rows (id integer primary key, value text);
            create role sec297_app; grant usage on schema public to sec297_app;
            grant select, insert, update, delete on public.sec297_rows to sec297_app;
        ''' + function + '''
            create trigger sec297_audit after insert or update or delete on public.sec297_rows
            for each row execute function public.audit_row_change();''')
        migration = MIGRATION.read_text(encoding='utf-8')
        self.assertEqual(self.sql("select has_function_privilege('sec297_app', 'public.audit_row_change()', 'EXECUTE')").stdout.strip(), 't')
        # Tambem funciona sem os roles opcionais e e idempotente.
        self.sql(migration)
        self.sql('create role anon; create role authenticated; '
                 'grant execute on function public.audit_row_change() to anon, authenticated;')
        self.sql(migration)
        self.sql(migration)
        for role in ('anon', 'authenticated', 'sec297_app'):
            self.assertEqual(self.sql(f"select has_function_privilege('{role}', 'public.audit_row_change()', 'EXECUTE')").stdout.strip(), 'f')
            result = self.sql(f'set role {role}; select public.audit_row_change();', check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('permission denied for function audit_row_change', result.stderr)
        # Aplicacao sem EXECUTE nem INSERT em audit_logs ainda dispara auditoria.
        self.sql("set role sec297_app; insert into public.sec297_rows values (1,'a'); "
                 "update public.sec297_rows set value='b' where id=1; delete from public.sec297_rows where id=1;")
        self.assertEqual(self.sql('select string_agg(action, \',\' order by action) from public.audit_logs').stdout.strip(), 'DELETE,INSERT,UPDATE')
        self.assertEqual(self.sql("select new_data->>'value' from public.audit_logs where action='UPDATE'").stdout.strip(), 'b')
        rollback = migration.split('-- Rollback', 1)[1].split('-- GRANT ', 1)[1].split('\n', 1)[0]
        self.sql('GRANT ' + rollback)
        for role in ('anon', 'authenticated', 'sec297_app'):
            self.assertEqual(self.sql(f"select has_function_privilege('{role}', 'public.audit_row_change()', 'EXECUTE')").stdout.strip(), 't')
        self.sql(migration)
        self.sql("set role sec297_app; insert into public.sec297_rows values (2,'reaplicada');")
        self.assertEqual(self.sql('select count(*) from public.audit_logs').stdout.strip(), '4')


if __name__ == '__main__':
    unittest.main()
