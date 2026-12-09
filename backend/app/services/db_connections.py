"""MEL-0136: diagnóstico e liberação de conexões do banco (pooler do Supabase com limite de sessões)."""
import os

from ..config import settings
from ..core.db import audit_event, get_heartbeat_pool, get_pool

# Só sessões do pooler (Supavisor) ou diretas sem nome; serviços do Supabase (PostgREST, pg_net, cron) ficam de fora.
_APPS = ('Supavisor', '')
_IDLE = ('idle', 'idle in transaction', 'idle in transaction (aborted)')
MIN_MINUTES, MAX_MINUTES, DEFAULT_MINUTES = 2, 120, 10


def pooler_limit() -> int:
    try:
        return max(1, int(os.getenv('DB_POOLER_LIMIT', '15')))
    except ValueError:
        return 15


def _pool_stats(pool, name):
    stats = pool.get_stats()
    return {'nome': name, 'tamanho': stats.get('pool_size'), 'livres': stats.get('pool_available'),
            'esperando': stats.get('requests_waiting'), 'maximo': pool.max_size}


def snapshot(conn) -> dict:
    rows = conn.execute(
        "select state, count(*) n, coalesce(max(extract(epoch from now() - state_change)), 0)::int oldest_s "
        "from pg_stat_activity where datname = current_database() and usename = current_user "
        "and pid <> pg_backend_pid() and application_name = any(%s) group by state order by n desc",
        (list(_APPS),)).fetchall()
    by_state = [{'estado': r['state'] or 'sem estado', 'sessoes': r['n'], 'mais_antiga_s': r['oldest_s']} for r in rows]
    total = sum(r['sessoes'] for r in by_state)
    own_max = settings.db_pool_max_size + settings.db_heartbeat_pool_max_size
    limit = pooler_limit()
    pools = [_pool_stats(get_pool(), 'principal'), _pool_stats(get_heartbeat_pool(), 'reserva do agente')]
    stuck = [r for r in by_state if r['estado'].startswith('idle in transaction')]
    old_idle = sum(r['sessoes'] for r in by_state if r['estado'] in _IDLE and r['mais_antiga_s'] >= MIN_MINUTES * 60)
    notes = []
    if total >= limit - 1:
        notes.append(f'Pooler no limite: {total} de {limit} sessões em uso. Novas conexões serão recusadas.')
    if any(p['esperando'] for p in pools):
        notes.append('Há requisições esperando conexão livre no pool desta API.')
    if stuck:
        notes.append(f"{sum(r['sessoes'] for r in stuck)} sessão(ões) presa(s) em transação "
                     f"(a mais antiga há {max(r['mais_antiga_s'] for r in stuck)} s): transação aberta e esquecida.")
    if total > own_max:
        notes.append(f'Há {total} sessões e esta API usa no máximo {own_max}: o excedente vem de um processo antigo '
                     'da API ou de outro cliente. Liberar as ociosas costuma resolver.')
    if not notes:
        notes.append('Sem sinal de problema nas conexões.')
    return {'limite_pooler': limit, 'em_uso': total, 'maximo_desta_api': own_max, 'por_estado': by_state,
            'ociosas_antigas': old_idle, 'pools': pools, 'diagnostico': notes, 'minutos_padrao': DEFAULT_MINUTES}


def release_idle(conn, minutes: int) -> dict:
    """Encerra sessões ociosas há `minutes` ou mais; nunca a própria conexão nem serviços do Supabase."""
    minutes = max(MIN_MINUTES, min(MAX_MINUTES, int(minutes)))
    row = conn.execute(
        "select count(*) filter (where pg_terminate_backend(pid)) killed from pg_stat_activity "
        "where datname = current_database() and usename = current_user and pid <> pg_backend_pid() "
        "and application_name = any(%s) and state = any(%s) "
        "and now() - state_change >= make_interval(mins => %s)",
        (list(_APPS), list(_IDLE), minutes)).fetchone()
    killed = int(row['killed'])
    audit_event(conn, 'db.connections_released', 'pg_stat_activity', None, details={'minutos': minutes, 'encerradas': killed})
    return {'encerradas': killed, 'minutos': minutes}


def refresh_pools() -> None:
    """Descarta das pools desta API as conexões que o banco acabou de derrubar."""
    for pool in (get_pool(), get_heartbeat_pool()):
        try:
            pool.check()
        except Exception:  # noqa: BLE001 - a limpeza é melhor esforço
            pass
