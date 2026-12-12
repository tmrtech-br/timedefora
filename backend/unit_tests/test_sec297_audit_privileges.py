"""SEC-297: PostgreSQL local efemero; nunca usa DSN ou banco existente.

Executar: python -m unittest discover -s backend/unit_tests -p test_sec297_audit_privileges.py -v
PG_BIN deve apontar para binarios PostgreSQL locais (initdb, pg_ctl, psql).
"""
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / 'migrations/103_revoke_audit_row_change.sql'


class AuditPrivileges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin = Path(os.environ['PG_BIN'])
        cls.temp = tempfile.TemporaryDirectory(prefix='sec297_')
        cls.data = Path(cls.temp.name) / 'data'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            cls.port = str(sock.getsockname()[1])
        cls.run_pg('initdb', '-D', str(cls.data), '-U', 'postgres', '-A', 'trust', '--no-locale', '-E', 'UTF8')
        cls.run_pg('pg_ctl', '-D', str(cls.data), '-l', str(Path(cls.temp.name) / 'postgres.log'),
                   '-o', f'-h 127.0.0.1 -p {cls.port}', '-w', 'start')
        cls.addClassCleanup(cls.cleanup)

    @classmethod
    def cleanup(cls):
        cls.run_pg('pg_ctl', '-D', str(cls.data), '-m', 'immediate', '-w', 'stop')
        cls.temp.cleanup()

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
