"""Prova reproduzível em banco exclusivo e descartável; nunca usa DATABASE_URL."""
import json
from statistics import median
from time import perf_counter

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from conftest import TEST_DB, assert_safe_test_database


def test_migration_and_plans():
    dsn = TEST_DB
    assert_safe_test_database(dsn)
    from app import migrate

    migration = migrate.MIGRATIONS_DIR / '104_notification_delivery_due_index.sql'
    sql = migration.read_text(encoding='utf-8')
    assert "set local lock_timeout = '2s';" in sql.lower()
    assert "set local statement_timeout = '30s';" in sql.lower()
    assert sql.lower().index('set local lock_timeout') < sql.lower().index('create index if not exists')
    assert sql.lower().index('set local statement_timeout') < sql.lower().index('create index if not exists')
    isolated = make_conninfo(dsn, dbname='card315_index_test')
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute('create database card315_index_test')
    evidence = {}
    try:
        # Runner real, todas as migrations, banco novo; segunda execução não faz nada.
        assert migration.name in migrate.migrate(isolated, verbose=False)
        assert migrate.migrate(isolated, verbose=False) == []
        with psycopg.connect(isolated, autocommit=True) as conn:
            assert conn.execute("select indisvalid from pg_index where indexrelid='deliveries_due_idx'::regclass").fetchone() == (True,)
            # Clone com tipos/defaults reais, sem FK/triggers: somente dados sintéticos.
            conn.execute('create table synthetic_deliveries (like notification_deliveries including defaults)')
            conn.execute('drop table notification_deliveries cascade')
            conn.execute('alter table synthetic_deliveries rename to notification_deliveries')
            conn.execute("create index deliveries_pending_idx on notification_deliveries(next_attempt_at) where status in ('pending','failed')")
            conn.execute("""insert into notification_deliveries
                (user_id,channel,event_code,template_code,dedupe_key,to_address,payload,status,attempts,next_attempt_at)
                select gen_random_uuid(),'email','synthetic','synthetic',g::text,'synthetic@example.invalid','{}',
                    case when g<=4 then 'sending' when g<=8 then 'pending' when g<=12 then 'failed' else 'sent' end,
                    case when g<=2 then 5 else 1 end, now()-interval '1 minute'
                from generate_series(1,300000) g""")
            conn.execute('analyze notification_deliveries')
            queries = {
                'exhausted': "select id from notification_deliveries where status='sending' and attempts >= max_attempts and sent_at is null and provider_message_id is null and next_attempt_at <= now() order by next_attempt_at limit 50 for update skip locked",
                'claim': "select * from notification_deliveries where status in ('pending','failed','sending') and (attempts < max_attempts or sent_at is not null or provider_message_id is not null) and next_attempt_at <= now() order by next_attempt_at limit 50 for update skip locked",
            }
            def measure():
                return {name: [conn.execute('explain (analyze, buffers, format json) '+query).fetchone()[0][0]
                               for _ in range(5)] for name, query in queries.items()}
            before = measure()
            # Mesmo runner com histórico até 103 e tabela já populada.
            conn.execute('delete from schema_migrations where version=%s', (migration.name,))
            timeouts = (conn.execute('show lock_timeout').fetchone(),
                        conn.execute('show statement_timeout').fetchone())
            with psycopg.connect(isolated) as blocker:
                blocker.execute('update notification_deliveries set attempts=attempts where false')
                started = perf_counter()
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    migrate.migrate(isolated, verbose=False)
                evidence['blocked_runner_ms'] = (perf_counter()-started)*1000
                assert conn.execute("select to_regclass('deliveries_due_idx')").fetchone() == (None,)
                assert conn.execute('select count(*) from schema_migrations where version=%s',
                                    (migration.name,)).fetchone() == (0,)
            started = perf_counter()
            assert migrate.migrate(isolated, verbose=False) == [migration.name]
            evidence['build_and_runner_ms'] = (perf_counter()-started)*1000
            assert migrate.migrate(isolated, verbose=False) == []
            conn.execute(sql)
            conn.execute(sql)
            assert (conn.execute('show lock_timeout').fetchone(),
                    conn.execute('show statement_timeout').fetchone()) == timeouts
            conn.execute('drop index deliveries_due_idx')
            with conn.transaction():
                started = perf_counter()
                conn.execute(sql)
                evidence['create_index_ms'] = (perf_counter()-started)*1000
                assert conn.execute("select 1 from pg_locks where pid=pg_backend_pid() and relation='notification_deliveries'::regclass and mode='ShareLock' and granted").fetchone() == (1,)
                with psycopg.connect(isolated, autocommit=True) as writer:
                    writer.execute("set lock_timeout='100ms'")
                    assert writer.execute('select count(*) from notification_deliveries').fetchone() == (300000,)
                    with pytest.raises(psycopg.errors.LockNotAvailable):
                        writer.execute('update notification_deliveries set attempts=attempts where false')
                evidence['lock'] = 'ShareLock até commit; SELECT permitido, UPDATE bloqueado (lock_timeout 100ms)'
            after = measure()
            for name in queries:
                assert 'Seq Scan' in json.dumps(before[name][0])
                assert 'Index Scan' in json.dumps(after[name][0]) or 'Bitmap' in json.dumps(after[name][0])
                assert 'deliveries_due_idx' in json.dumps(after[name][0])
                evidence[name] = {'before_ms': median(p['Execution Time'] for p in before[name]),
                                  'after_ms': median(p['Execution Time'] for p in after[name]),
                                  'before_plan': before[name][0], 'after_plan': after[name][0]}
            assert conn.execute('select count(*) from notification_deliveries').fetchone() == (300000,)
            conn.execute('drop index if exists deliveries_due_idx')
            conn.execute('drop index if exists deliveries_due_idx')
            assert conn.execute("select to_regclass('deliveries_pending_idx') is not null").fetchone() == (True,)
        print(json.dumps(evidence, indent=2))
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute('drop database card315_index_test')
