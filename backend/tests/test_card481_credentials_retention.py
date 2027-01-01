"""Card 481: a trilha da troca de credenciais do provedor de pagamento dura 90 dias."""
import json
import re
from pathlib import Path

from app.core.db import get_pool

BACKEND = Path(__file__).resolve().parents[1]
TABLE = 'payment_provider_config'
INDEX_SQL = """create index if not exists audit_logs_retention_idx on public.audit_logs
    (public.audit_retention_days(table_name, action, changed_fields), occurred_at, id)"""


def _previous_function() -> str:
    """Definição de audit_retention_days publicada na migration 110."""
    sql = (BACKEND / 'migrations/110_audit_retention.sql').read_text(encoding='utf-8')
    start = sql.index('create or replace function public.audit_retention_days(')
    return sql[start:sql.index('end $$;', start) + len('end $$;')]


def _migration() -> str:
    return (BACKEND / 'migrations/126_retencao_credenciais_pagamento.sql').read_text(encoding='utf-8')


def _rollback() -> str:
    doc = (BACKEND / 'migrations/126_retencao_credenciais_pagamento.md').read_text(encoding='utf-8')
    return re.search(r'```sql\n(.*?)```', doc, re.S).group(1)


def _days(c, table, action, fields=None):
    return c.execute('select public.audit_retention_days(%s,%s,%s) as d', (table, action, fields)).fetchone()['d']


def test_credential_audit_row_is_redacted_and_kept_90_days():
    with get_pool().connection() as c, c.transaction(force_rollback=True):
        c.execute(f"""update {TABLE} set mp_env='test', mp_access_token_enc='card481-token',
            mp_webhook_secret_enc='card481-hook', key_version='v1' where id=1""")
        row = c.execute("""select action, new_data, changed_fields from audit_logs
            where table_name=%s order by id desc limit 1""", (TABLE,)).fetchone()
        assert row['new_data']['mp_access_token_enc'] == '[REDACTED]'
        assert row['new_data']['mp_webhook_secret_enc'] == '[REDACTED]'
        assert 'card481-' not in json.dumps(row['new_data'])
        assert _days(c, TABLE, row['action'], row['changed_fields']) == 90
        for action in ('INSERT', 'UPDATE', 'DELETE'):
            assert _days(c, TABLE, action) == 90


def test_other_retention_classes_do_not_change():
    declared = json.loads((BACKEND / 'unit_tests/card421_audit_actions.json').read_text(encoding='utf-8'))['actions']
    previous = _previous_function().replace('public.audit_retention_days', 'pg_temp.audit_retention_days_110')
    with get_pool().connection() as c, c.transaction(force_rollback=True):
        c.execute(previous)
        tables = [r['table_name'] for r in c.execute(
            "select table_name from information_schema.tables where table_schema='public'")]
        actions = ['INSERT', 'UPDATE', 'DELETE', *(a.replace('*', 'example') for a in declared)]
        changed = c.execute("""
            select t, a, f, pg_temp.audit_retention_days_110(t, a, f) as before,
                   public.audit_retention_days(t, a, f) as after
              from unnest(%s::text[] || array[null::text]) t
              cross join unnest(%s::text[]) a
              cross join (values (null::text[]), (array['status'])) v(f)
             where pg_temp.audit_retention_days_110(t, a, f)
                   is distinct from public.audit_retention_days(t, a, f)""", (tables, actions)).fetchall()
        assert TABLE in tables
        assert changed
        # Só as tabelas novas mudam, sempre para 90 (gatilho saía de 3; rótulos administrativos, de 7):
        # a desta migração e, desde a 127 (card 499), as quatro de streamers.
        streamer_tables = ('streamers', 'streamer_commissions', 'streamer_commission_decisions', 'streamer_payouts')
        # A 134 classifica expressamente estas quatro ações novas por 7 dias.
        multiplayer_actions = {
            'owner.multiplayer_changed', 'owner.multiplayer_game_requested',
            'reservation.multiplayer_late_payment', 'reservation.multiplayer_resolution',
        }
        # A 150 acrescenta somente estes eventos de trava à classe de 7 dias.
        multiplayer_actions |= {
            'console.multiplayer_gate_enrolled', 'console.multiplayer_gate_released',
            'console.multiplayer_gate_recovery_requested', 'console.multiplayer_gate_recovery_result',
            'console.multiplayer_gate_agent_restart', 'console.multiplayer_gate_signal',
            # Card 678: somente a ação nova passa da classe padrão de 3 para 7 dias.
            'reservation.replacement_entry_blocked',
        }
        multiplayer_changes = [r for r in changed if r['a'] in multiplayer_actions and r['after'] == 7]
        assert {(r['a'], r['before'], r['after']) for r in multiplayer_changes} == {
            (action, 3, 7) for action in multiplayer_actions
        }
        # Todas as demais mudanças continuam restritas às classes financeiras declaradas.
        other_changes = [r for r in changed if not (r['a'] in multiplayer_actions and r['after'] == 7)]
        assert {r['after'] for r in other_changes if r['a'].startswith('streamer.')} == {90}
        assert {(r['t'], r['after']) for r in other_changes if not r['a'].startswith('streamer.')} \
            == {(t, 90) for t in (TABLE, *streamer_tables)}
        assert {r['before'] for r in changed if r['a'] in ('INSERT', 'UPDATE', 'DELETE')} == {3}
        assert {r['before'] for r in changed} == {3, 7}


def test_migration_reindexes_existing_index_and_rollback_restores_3_days():
    """Índice de expressão não se recalcula sozinho: sem REINDEX a linha sairia aos 3 dias."""
    with get_pool().connection() as c, c.transaction(force_rollback=True):
        c.execute('drop index if exists public.audit_logs_retention_idx')
        c.execute(_previous_function())
        c.execute(INDEX_SQL)
        c.execute("""insert into audit_logs(source,action,table_name,record_id,occurred_at)
            select 'db_trigger','UPDATE',t,'card481-' || d, statement_timestamp()-make_interval(days => d)
              from (values ('payment_provider_config'), ('auth_sessions')) x(t),
                   unnest(array[4,89,91]) d""")

        def remaining():
            return {(r['table_name'], r['record_id']) for r in c.execute(
                "select table_name, record_id from audit_logs where record_id like 'card481-%%'")}

        c.execute(_migration())
        c.execute('update audit_retention_config set enabled=true')
        c.execute('select audit_retention_batch()')
        assert remaining() == {(TABLE, 'card481-4'), (TABLE, 'card481-89')}

        c.execute(_rollback())
        assert _days(c, TABLE, 'UPDATE') == 3
        c.execute('select audit_retention_batch()')
        assert remaining() == set()


def test_migration_works_without_the_retention_index():
    with get_pool().connection() as c, c.transaction(force_rollback=True):
        c.execute('drop index if exists public.audit_logs_retention_idx')
        c.execute(_migration())
        assert c.execute("select to_regclass('public.audit_logs_retention_idx') as i").fetchone()['i'] is None
        assert _days(c, TABLE, 'UPDATE') == 90
