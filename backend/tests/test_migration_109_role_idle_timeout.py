"""Card 401: a migration 109 grava o timeout de ociosidade na role e é idempotente."""
import psycopg

from conftest import TEST_DB


def _role_settings(conn):
    row = conn.execute(
        """select s.setconfig from pg_db_role_setting s join pg_roles r on r.oid=s.setrole
           where r.rolname=current_user and s.setdatabase=0""").fetchone()
    return list(row[0]) if row else []


def test_role_has_idle_in_transaction_timeout():
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        assert 'idle_in_transaction_session_timeout=300000' in _role_settings(conn)


def test_new_session_inherits_it_and_rerun_is_idempotent():
    from app import migrate
    migrate.migrate(TEST_DB, verbose=False)   # já aplicada: nada a fazer, sem erro
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        assert conn.execute('show idle_in_transaction_session_timeout').fetchone()[0] == '5min'
        body = (migrate.MIGRATIONS_DIR / '109_role_idle_in_transaction_timeout.sql').read_text(encoding='utf-8')
        conn.execute(body)
        conn.execute(body)
        settings_ = [s for s in _role_settings(conn) if s.startswith('idle_in_transaction_session_timeout')]
        assert settings_ == ['idle_in_transaction_session_timeout=300000']
