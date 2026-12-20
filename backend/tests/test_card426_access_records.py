"""Card 426: registros de acesso por 6 meses. Somente no PostgreSQL descartável do CI."""
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from app import worker
from app.core.db import all_, get_pool, insert, tx
from conftest import at, login, make_user

MIGRATION = Path(__file__).resolve().parents[1] / 'migrations' / '114_access_records.sql'


def records(user_id):
    with tx() as conn:
        return all_(conn, 'select ip, origin, occurred_at from access_records where user_id=%s order by id', (user_id,))


def ended_session(conn, world, user):
    r = insert(conn, 'reservations', {'code': uuid4().hex[:10], 'user_id': user['id'],
        'game_id': world['game']['id'], 'console_id': world['console']['id'], 'assignment_id': world['assignment']['id'],
        'mode': 'scheduled', 'minutes': 10, 'starts_at': at(2, 8), 'ends_at': at(2, 8, 10),
        'blocked_until': at(2, 8, 10), 'status': 'completed', 'price_cents': 100, 'total_cents': 100})
    return insert(conn, 'game_sessions', {'reservation_id': r['id'], 'user_id': user['id'], 'console_id': r['console_id'],
        'status': 'ended', 'adapter_method': 'simulated', 'contract_starts_at': r['starts_at'],
        'contract_ends_at': r['ends_at']})


def test_access_records_survive_account_deletion_without_reviving_session(world):
    user = make_user('acesso426')
    api = login(user)
    with tx() as conn:
        s = ended_session(conn, world, user)
        c = insert(conn, 'session_connections', {'session_id': s['id'], 'ip': '203.0.113.7', 'user_agent': 'x'})
        conn.execute('update session_connections set disconnected_at=now() where id=%s', (c['id'],))
    response = api.post('/me/deletion', json={'current_password': user['password'], 'confirmed': True,
                                               'idempotency_key': str(uuid4())})
    assert response.status_code == 202, response.text
    kept = {(r['origin'], r['ip']) for r in records(user['id'])}
    assert {('stream_start', '203.0.113.7'), ('stream_end', '203.0.113.7')} <= kept
    assert any(origin == 'login' and ip for origin, ip in kept)
    with tx() as conn:
        for row in all_(conn, 'select ip, user_agent, revoked_at from auth_sessions where user_id=%s', (user['id'],)):
            assert row['ip'] is None and row['user_agent'] is None and row['revoked_at'] is not None
    assert api.get('/me/sessions').status_code == 401


def test_authenticated_activity_is_recorded_once_per_minute_and_outlives_audit_logs():
    actor = uuid4()
    with get_pool().connection() as c:
        for second, ip in ((1, '198.51.100.1'), (30, '198.51.100.1'), (40, '198.51.100.2')):
            c.execute("""insert into audit_logs(source,action,actor_user_id,actor_ip,occurred_at)
                         values ('app','test',%s,%s,date_trunc('minute',now()) + make_interval(secs => %s))""",
                      (actor, ip, second))
        c.execute("insert into audit_logs(source,action,actor_ip) values ('app','anonimo426','198.51.100.3')")
        c.execute('alter table audit_logs disable trigger audit_logs_no_update')
        c.execute('delete from audit_logs where actor_user_id=%s', (actor,))
        c.execute('alter table audit_logs enable trigger audit_logs_no_update')
        assert c.execute("select count(*) as n from access_records where ip='198.51.100.3'").fetchone()['n'] == 0
    assert sorted((r['origin'], r['ip']) for r in records(actor)) == [
        ('activity', '198.51.100.1'), ('activity', '198.51.100.2')]


def test_worker_purges_only_records_older_than_six_months():
    user = uuid4()
    with get_pool().connection() as c:
        for ip, age in (('old', '6 months 1 day'), ('recent', '6 months -1 day')):
            c.execute("""insert into access_records(user_id,ip,occurred_at,origin)
                         values (%s,%s,statement_timestamp() - %s::interval,'login')""", (user, ip, age))
    assert worker.tick()['access_records_purged'] == 1
    assert [r['ip'] for r in records(user)] == ['recent']


def test_migration_backfills_existing_history_without_duplicates():
    user = make_user('historico426')
    login(user)
    with get_pool().connection() as c:
        c.execute('delete from access_records')
        runs = []
        for _ in range(2):
            with c.transaction():
                c.execute(MIGRATION.read_text(encoding='utf-8'), prepare=False)
            runs.append(sorted((r['origin'], r['ip'], r['occurred_at']) for r in records(user['id'])))
    # O login também gera auditoria autenticada, recuperada como atividade.
    assert [r[0] for r in runs[0]] == ['activity', 'login']
    assert runs[1] == runs[0]


def test_access_records_are_restricted():
    with get_pool().connection() as c:
        assert c.execute("select relrowsecurity from pg_class where oid='public.access_records'::regclass").fetchone()['relrowsecurity']
        with c.transaction(force_rollback=True):
            c.execute('create role card426_untrusted nologin')
            c.execute('grant usage on schema public to card426_untrusted')
            # Simula privilégios padrão herdados; a migration precisa removê-los.
            c.execute('grant all on public.access_records to card426_untrusted')
            c.execute('grant all on sequence public.access_records_id_seq to card426_untrusted')
            c.execute(MIGRATION.read_text(encoding='utf-8'), prepare=False)
            assert not c.execute("""select has_sequence_privilege('card426_untrusted',
                'public.access_records_id_seq', 'usage,select,update') as ok""").fetchone()['ok']
            c.execute('set local role card426_untrusted')
            for sql in ('select * from public.access_records', 'select public.access_records_purge()'):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with c.transaction():
                        c.execute(sql)
