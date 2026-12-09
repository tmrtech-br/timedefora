"""MEL-0136: roda no Python da API (que tem o psycopg). Lê DATABASE_URL do ambiente, nunca da linha de comando.

Uso: python -I banco_worker.py status|release [minutos]. Escreve um JSON no stdout.
Mantém o mesmo critério de backend/app/services/db_connections.py (só sessões do pooler ou sem nome).
"""
import json
import os
import sys

import psycopg

APPS = ['Supavisor', '']
IDLE = ['idle', 'idle in transaction', 'idle in transaction (aborted)']
MIN_MIN, MAX_MIN, DEFAULT_MIN = 2, 120, 10
SCOPE = ("datname = current_database() and usename = current_user and pid <> pg_backend_pid() "
         "and application_name = any(%s)")


def main(argv):
    action = argv[1] if len(argv) > 1 else 'status'
    minutes = DEFAULT_MIN
    if len(argv) > 2:
        minutes = max(MIN_MIN, min(MAX_MIN, int(argv[2])))
    with psycopg.connect(os.environ['DATABASE_URL'], autocommit=True, connect_timeout=10, prepare_threshold=None) as conn:
        if action == 'release':
            killed = conn.execute(
                f"select count(*) filter (where pg_terminate_backend(pid)) from pg_stat_activity where {SCOPE} "
                "and state = any(%s) and now() - state_change >= make_interval(mins => %s)",
                (APPS, IDLE, minutes)).fetchone()[0]
            return {'ok': True, 'encerradas': int(killed), 'minutos': minutes}
        rows = conn.execute(
            f"select state, count(*), coalesce(max(extract(epoch from now() - state_change)), 0)::int "
            f"from pg_stat_activity where {SCOPE} group by state order by 2 desc", (APPS,)).fetchall()
        estados = [{'estado': r[0] or 'sem estado', 'sessoes': r[1], 'mais_antiga_s': r[2]} for r in rows]
        return {'ok': True, 'em_uso': sum(e['sessoes'] for e in estados), 'por_estado': estados,
                'minutos_padrao': DEFAULT_MIN}


if __name__ == '__main__':
    try:
        print(json.dumps(main(sys.argv)))
    except Exception as error:  # noqa: BLE001 - o painel mostra o motivo sem a senha
        text = str(error)
        print(json.dumps({'ok': False, 'erro': text.splitlines()[0][:300] if text else type(error).__name__}))
