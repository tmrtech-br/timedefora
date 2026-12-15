-- Operador autorizado, somente leitura. Nunca resetar estatísticas.
-- Guardar captura UTC e stats_reset; comparar deltas na mesma janela/reset.
-- Não retorna texto SQL, parâmetros, valores pessoais ou conteúdo de JSON.
BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';
SELECT now() AS captured_at_utc, stats_reset
FROM extensions.pg_stat_statements_info;

SELECT queryid::text, calls, rows,
       round(total_exec_time::numeric, 2) AS total_exec_ms,
       round(rows::numeric / nullif(calls, 0), 2) AS rows_per_call
FROM extensions.pg_stat_statements
ORDER BY calls DESC LIMIT 50;

SELECT queryid::text, calls, rows
FROM extensions.pg_stat_statements
ORDER BY rows DESC LIMIT 50;

SELECT s.relname, s.n_live_tup, s.n_tup_ins, s.n_tup_upd, s.n_tup_del,
       pg_total_relation_size(s.relid) AS total_with_indexes_bytes,
       (SELECT round(sum(a.avg_width * (1 - a.null_frac))::numeric, 2)
        FROM pg_stats a WHERE a.schemaname=s.schemaname AND a.tablename=s.relname)
        AS estimated_nonnull_row_width
FROM pg_stat_user_tables s WHERE s.schemaname='public'
ORDER BY pg_total_relation_size(s.relid) DESC LIMIT 25;
COMMIT;
