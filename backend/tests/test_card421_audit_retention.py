"""Card 421: estes testes exigem exclusivamente o PostgreSQL descartável do CI."""
import json
import re

import pytest
import psycopg

from app.core.db import get_pool


def _ensure_retention_index(c):
    # O CI é descartável; em produção o índice deve ser criado CONCURRENTLY.
    c.execute("""create index if not exists audit_logs_retention_idx on public.audit_logs
        (public.audit_retention_days(table_name, action, changed_fields), occurred_at, id)""")


def test_heartbeat_is_ignored_but_status_and_other_changes_are_audited():
    with get_pool().connection() as c, c.transaction():
        c.execute('''create temporary table game_sessions (id int, status text,
                     console_observed_at timestamptz, agent_video_observed_at timestamptz,
                     important text, updated_at timestamptz)''')
        c.execute('''create temporary table console_agents (id int, status text,
                     last_heartbeat_at timestamptz, agent_version text, updated_at timestamptz)''')
        for name in ('game_sessions', 'console_agents'):
            c.execute(f'''create trigger audit_test after insert or update or delete on pg_temp.{name}
                          for each row execute function public.audit_row_change()''')
        c.execute("insert into pg_temp.game_sessions (id,status) values (900001,'ready')")
        c.execute("insert into pg_temp.console_agents (id,status) values (900002,'online')")
        c.execute('update pg_temp.game_sessions set console_observed_at=now(), agent_video_observed_at=now()')
        c.execute('update pg_temp.console_agents set last_heartbeat_at=now()')
        assert c.execute("select count(*) as n from audit_logs where record_id in ('900001','900002') and action='UPDATE'").fetchone()['n'] == 0
        c.execute("update pg_temp.game_sessions set console_observed_at=now(), status='active'")
        c.execute("update pg_temp.console_agents set last_heartbeat_at=now(), agent_version='v2'")
        rows = c.execute("select table_name, changed_fields from audit_logs where record_id in ('900001','900002') and action='UPDATE' order by table_name").fetchall()
        assert [r['table_name'] for r in rows] == ['console_agents', 'game_sessions']
        assert 'agent_version' in rows[0]['changed_fields']
        assert 'status' in rows[1]['changed_fields']
        c.execute('drop table pg_temp.game_sessions, pg_temp.console_agents')


def test_retention_policies_disabled_by_default_and_immutable():
    with get_pool().connection() as c:
        assert c.execute('select enabled from audit_retention_config').fetchone()['enabled'] is False
        assert c.execute("select bool_and(relrowsecurity) as enabled from pg_class where oid in ('public.audit_retention_config'::regclass, 'public.audit_retention_authorized'::regclass)").fetchone()['enabled'] is True
        for table, action, fields, days in [
            ('payments', 'UPDATE', None, 90), ('webhook_events', 'INSERT', None, 90),
            ('refunds', 'DELETE', None, 90), ('owner_payouts', 'UPDATE', None, 90),
            ('reservations', 'UPDATE', None, 7), ('users', 'UPDATE', None, 7),
            ('global_settings', 'UPDATE', None, 7), ('consoles', 'UPDATE', None, 7),
            ('game_sessions', 'UPDATE', ['status'], 7), ('console_agents', 'agent.deleted', None, 7),
            ('auth_sessions', 'UPDATE', None, 3), ('notifications', 'INSERT', None, 3),
        ]:
            assert c.execute('select audit_retention_days(%s,%s,%s) as days', (table, action, fields)).fetchone()['days'] == days
        c.execute("insert into audit_logs(source,action,table_name,occurred_at) values ('app','test','auth_sessions',statement_timestamp()-interval '100 days')")
        assert c.execute('select audit_retention_batch() as n').fetchone()['n'] == 0
        with pytest.raises(psycopg.errors.RaiseException):
            with c.transaction():
                c.execute("delete from audit_logs where action='test'")
        with pytest.raises(psycopg.errors.RaiseException):
            with c.transaction():
                c.execute("update audit_logs set action='tampered' where action='test'")


def test_retention_batches_boundaries_and_direct_delete_blocked():
    with get_pool().connection() as c:
        _ensure_retention_index(c)
        try:
            c.execute("""insert into audit_logs(source,action,table_name,occurred_at)
                select 'app','card421', 'auth_sessions', statement_timestamp()-interval '4 days'
                from generate_series(1,501)""")
            c.execute("""insert into audit_logs(source,action,table_name,occurred_at) values
                ('app','card421','payments',statement_timestamp()-interval '89 days'),
                ('app','card421','payments',statement_timestamp()-interval '91 days'),
                ('app','card421','users',statement_timestamp()-interval '6 days'),
                ('app','card421','users',statement_timestamp()-interval '8 days'),
                ('app','card421','notifications',statement_timestamp()-interval '2 days')""")
            c.execute('update audit_retention_config set enabled=true')
            assert c.execute('select audit_retention_batch() as n').fetchone()['n'] == 500
            assert c.execute('select audit_retention_batch() as n').fetchone()['n'] == 3
            assert c.execute("select count(*) as n from audit_logs where action='card421'").fetchone()['n'] == 3
            assert c.execute('select count(*) as n from audit_retention_authorized').fetchone()['n'] == 0
            with pytest.raises(psycopg.errors.RaiseException):
                with c.transaction():
                    c.execute("delete from audit_logs where action='card421'")
        finally:
            c.execute('update audit_retention_config set enabled=false')


def test_application_role_cannot_forge_authorization_or_delete():
    with get_pool().connection() as c:
        _ensure_retention_index(c)
        c.execute('create role card421_untrusted nologin')
        try:
            c.execute('grant usage on schema public to card421_untrusted')
            c.execute('grant select, delete on audit_logs to card421_untrusted')
            row_id = c.execute("""insert into audit_logs(source,action,table_name,occurred_at)
                values ('app','card421role','auth_sessions',statement_timestamp()-interval '99 days') returning id""").fetchone()['id']
            c.execute('set role card421_untrusted')
            try:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with c.transaction():
                        c.execute('insert into public.audit_retention_authorized values (pg_backend_pid(),txid_current(),1)')
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with c.transaction():
                        c.execute('update public.audit_retention_config set enabled=true')
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with c.transaction():
                        c.execute('select public.audit_retention_batch()')
                c.execute("select set_config('app.audit_retention', 'true', false)")
                # A RLS padrão esconde a linha e DELETE não dispara o trigger.
                assert c.execute('delete from audit_logs where id=%s', (row_id,)).rowcount == 0
            finally:
                c.execute('reset role')
            assert c.execute('select count(*) as n from audit_logs where id=%s', (row_id,)).fetchone()['n'] == 1
            # As políticas temporárias forçam o caminho do trigger, provando
            # que mesmo uma linha visível não pode ser excluída diretamente.
            c.execute('create policy card421_select on audit_logs for select to card421_untrusted using (true)')
            c.execute('create policy card421_delete on audit_logs for delete to card421_untrusted using (true)')
            c.execute('set role card421_untrusted')
            try:
                with pytest.raises(psycopg.errors.RaiseException):
                    with c.transaction():
                        c.execute('delete from audit_logs where id=%s', (row_id,))
            finally:
                c.execute('reset role')
            assert c.execute('select count(*) as n from audit_logs where id=%s', (row_id,)).fetchone()['n'] == 1
            c.execute('drop policy card421_select on audit_logs')
            c.execute('drop policy card421_delete on audit_logs')
            # Apenas o EXECUTE da rotina é concedido; sem política de RLS o
            # role continua incapaz de excluir diretamente, mas a função apaga.
            c.execute('grant execute on function audit_retention_batch() to card421_untrusted')
            c.execute('update audit_retention_config set enabled=true')
            c.execute('set role card421_untrusted')
            try:
                assert c.execute('select audit_retention_batch() as n').fetchone()['n'] == 1
                assert c.execute('delete from audit_logs where id=%s', (row_id,)).rowcount == 0
            finally:
                c.execute('reset role')
            assert c.execute('select count(*) as n from audit_logs where id=%s', (row_id,)).fetchone()['n'] == 0
        finally:
            c.execute('reset role')
            c.execute('update audit_retention_config set enabled=false')
            c.execute('drop policy if exists card421_select on audit_logs')
            c.execute('drop policy if exists card421_delete on audit_logs')
            c.execute('revoke execute on function audit_retention_batch() from card421_untrusted')
            c.execute('revoke all on audit_logs from card421_untrusted')
            c.execute('revoke all on schema public from card421_untrusted')
            c.execute('drop role card421_untrusted')


def _index_condition_has_class(condition: str, days: int) -> bool:
    # EXPLAIN pode renderizar parâmetros tipados como '3'::smallint.
    return bool(re.search(
        rf"\baudit_retention_days\s*\([^()]*\)\s*=\s*(?:'{days}'::(?:smallint|integer|bigint)|{days})(?![\w.':])",
        condition,
    ))


def _retention_index_scans(plan: dict) -> list[dict]:
    nodes = [plan]
    for node in nodes:
        nodes.extend(node.get('Plans', []))
    return [node for node in nodes if node.get('Node Type') == 'Index Scan'
            and node.get('Index Name') == 'audit_logs_retention_idx']


def test_retention_index_scan_searches_all_plan_levels():
    index = {'Node Type': 'Index Scan', 'Index Name': 'audit_logs_retention_idx'}
    plan = {'Node Type': 'Limit', 'Plans': [{'Node Type': 'LockRows', 'Plans': [index]}]}
    assert _retention_index_scans(plan) == [index]
    assert _retention_index_scans({'Node Type': 'Index Scan', 'Index Name': 'audit_logs_occurred_idx'}) == []
    assert _retention_index_scans({'Node Type': 'Seq Scan', 'Relation Name': 'audit_logs'}) == []


@pytest.mark.parametrize(('condition', 'days', 'expected'), [
    ("(audit_retention_days(table_name, action, changed_fields) = '3'::smallint)", 3, True),
    ("(audit_retention_days(table_name, action, changed_fields) = '90'::integer)", 90, True),
    ('(audit_retention_days(table_name, action, changed_fields) = 7)', 7, True),
    ("(audit_retention_days(table_name, action, changed_fields) = '30'::smallint)", 3, False),
    ('(audit_retention_days(table_name, action, changed_fields) = 30)', 3, False),
    ('(audit_retention_days(table_name, action, changed_fields) = 7 AND other = 3)', 3, False),
])
def test_index_condition_identifies_exact_retention_class(condition, days, expected):
    assert _index_condition_has_class(condition, days) is expected


def test_retention_requires_index_and_indexes_expired_classes():
    with get_pool().connection() as c:
        c.execute('drop index if exists public.audit_logs_retention_idx')
        try:
            c.execute('update audit_retention_config set enabled=true')
            with pytest.raises(psycopg.errors.RaiseException, match='índice de retenção'):
                with c.transaction():
                    c.execute('select audit_retention_batch()')
            _ensure_retention_index(c)
            c.execute("""insert into audit_logs(source,action,table_name,occurred_at)
                select 'app', 'card421retained', 'payments', statement_timestamp()-interval '89 days'
                from generate_series(1,3000)""")
            c.execute("""insert into audit_logs(source,action,table_name,occurred_at)
                values ('app','card421expired','auth_sessions',statement_timestamp()-interval '4 days')""")
            # Linhas antigas sem prazo expõem planos que filtrariam só pela data:
            # o índice correto precisa excluir essas linhas pela classe também.
            c.execute("""insert into audit_logs(source,action,table_name,record_id,occurred_at)
                select 'app', 'agent.prepare.ready', 'console_preparations', 'card421state', statement_timestamp()-interval '100 days'
                from generate_series(1,3000)""")
            c.execute('analyze public.audit_logs')
            with c.transaction():
                # O índice de retenção satisfaz os predicados e a ordenação sem
                # bitmap ou sort; evita escolhas sensíveis às estatísticas do CI.
                c.execute('set local enable_seqscan=off')
                c.execute('set local enable_indexscan=on')
                c.execute('set local enable_indexonlyscan=off')
                c.execute('set local enable_bitmapscan=off')
                c.execute('set local enable_sort=off')
                c.execute('set local enable_incremental_sort=off')
                for days in (3, 7, 90):
                    plan = c.execute("""explain (format json) select id from audit_logs
                        where audit_retention_days(table_name,action,changed_fields)=%s::integer
                          and occurred_at < statement_timestamp()-make_interval(days => %s)
                        order by occurred_at,id limit 500 for update skip locked""", (days, days)).fetchone()['QUERY PLAN'][0]['Plan']
                    matches = _retention_index_scans(plan)
                    assert len(matches) == 1, f'classe={days}, plano={json.dumps(plan, ensure_ascii=False)}'
                    condition = matches[0].get('Index Cond', '')
                    assert _index_condition_has_class(condition, days), condition
                    assert 'occurred_at' in condition, condition
            assert c.execute('select audit_retention_batch() as n').fetchone()['n'] == 1
            assert c.execute("select count(*) as n from audit_logs where action='card421retained'").fetchone()['n'] == 3000
            assert c.execute("select count(*) as n from audit_logs where action='card421expired'").fetchone()['n'] == 0
            assert c.execute("select count(*) as n from audit_logs where action='agent.prepare.ready' and record_id='card421state'").fetchone()['n'] == 3000
        finally:
            c.execute('update audit_retention_config set enabled=false')


def test_declared_action_retention_classes():
    import json
    from pathlib import Path
    actions = json.loads((Path(__file__).resolve().parents[1] / 'unit_tests/card421_audit_actions.json').read_text(encoding='utf-8'))['actions']
    with get_pool().connection() as c:
        for action, expected in actions.items():
            sample = action.replace('*', 'example')
            result = c.execute('select audit_retention_days(null,%s,null) as days', (sample,)).fetchone()['days']
            assert result == expected, (action, result, expected)
        assert c.execute("select audit_retention_days('coupon_redemptions','INSERT',null) as d").fetchone()['d'] == 90


def test_stateful_audit_survives_purge_and_remains_usable():
    from uuid import uuid4
    from app.services import agent_audit, psn_link_gates, spectators, title_catalog

    with get_pool().connection() as c:
        _ensure_retention_index(c)
        agent = c.execute("insert into console_agents(name,host_name) values ('card421-state','host') returning id").fetchone()['id']
        account = c.execute("""insert into psn_accounts(agent_id,label,status,sony_tested_at)
            values (%s,'state-test','linked',statement_timestamp()-interval '130 days') returning id""", (agent,)).fetchone()['id']
        user, reservation, revoked = uuid4(), uuid4(), uuid4()
        c.execute("""insert into audit_logs(source,action,table_name,record_id,actor_user_id,occurred_at,details) values
          ('app','psn.ps5_queried','psn_accounts',%s,null,statement_timestamp()-interval '120 days','{}'),
          ('app','spectator.preference','reservations',%s,%s,statement_timestamp()-interval '120 days',
             '{"allowed":true,"consent_version":"2:unguarded"}'),
          ('app','spectator.preference','reservations',%s,%s,statement_timestamp()-interval '120 days',
             '{"allowed":true,"consent_version":"2:unguarded"}'),
          ('app','spectator.preference','reservations',%s,%s,statement_timestamp()-interval '120 days',
             '{"allowed":false,"consent_version":"2:unguarded"}'),
          ('app','game.title_catalog_sync','game_title_catalog',null,null,statement_timestamp()-interval '4 days',
             '{"source":"igdb","error":null}'),
          ('app','psn.inventory.unavailable','psn_accounts',%s,null,statement_timestamp()-interval '4 days',
             '{"reason":"unavailable","snapshot_id":"old"}'),
          ('app','psn.inventory.unavailable','psn_accounts',%s,null,statement_timestamp()-interval '2 minutes',
             '{"reason":"unavailable","snapshot_id":"current"}'),
          ('app','agent.prepare.requested','console_preparations','state-prep',null,statement_timestamp()-interval '120 days','{}'),
          ('app','agent.stop.requested','game_sessions','state-session',null,statement_timestamp()-interval '120 days','{}'),
          ('app','card421.expired','auth_sessions','obsolete',null,statement_timestamp()-interval '120 days','{}')""",
          (str(account), str(reservation), user, str(revoked), user, str(revoked), user, str(account), str(account)))
        try:
            c.execute('update audit_retention_config set enabled=true')
            assert c.execute('select audit_retention_batch() as n').fetchone()['n'] == 2
            assert psn_link_gates.ps5_query_ok(c, account)
            assert spectators.has_current_consent(c, reservation, user, '2:unguarded')
            assert not spectators.has_current_consent(c, revoked, user, '2:unguarded')
            inventory = c.execute("select details->>'snapshot_id' as snapshot from audit_logs where action='psn.inventory.unavailable' and record_id=%s", (str(account),)).fetchall()
            assert [row['snapshot'] for row in inventory] == ['current']
            agent_audit.record(c, 'agent.prepare.requested', 'console_preparations', 'state-prep',
                               console_id=agent, once=True)
            assert c.execute("select count(*) as n from audit_logs where action='agent.prepare.requested' and record_id='state-prep'").fetchone()['n'] == 1
            assert c.execute("select count(*) as n from audit_logs where action='agent.stop.requested' and record_id='state-session'").fetchone()['n'] == 1
            assert c.execute("select count(*) as n from audit_logs where action='card421.expired'").fetchone()['n'] == 0
            class NoExternalSync:
                source = 'igdb'
                def pages(self):
                    raise AssertionError('a sincronização semanal deveria ser evitada')
            assert title_catalog.sync_catalog(client=NoExternalSync(), weekly=True).get('skipped') is True
        finally:
            c.execute('update audit_retention_config set enabled=false')
