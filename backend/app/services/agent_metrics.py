"""Histórico curto de métricas do PC do agente (card 547).

Um ponto por minuto por agente e 24 h de retenção: no máximo ~1.440 linhas por agente.
Valor ausente ou inválido é descartado; métrica nunca derruba o heartbeat.
"""
from datetime import timedelta

RETENTION = timedelta(hours=24)
# (tipos aceitos, máximo). Só estas chaves são gravadas.
FIELDS = {
    'cpu_pct': ((int, float), 100),
    'ram_pct': ((int, float), 100),
    'nvenc_used': ((int,), 1000),
    'nvenc_total': ((int,), 1000),
    'loop_stalls': ((int,), 2147483647),
    'sessions': ((int,), 1000),
}


# Último minuto tentado por agente neste processo: poupa uma transação (e um aviso) por heartbeat.
_last_minute: dict = {}


def due(agent_id, now) -> bool:
    """Uma tentativa por minuto por agente, mesmo que ela falhe. O banco garante o resto."""
    minute = now.replace(second=0, microsecond=0)
    if _last_minute.get(agent_id) == minute:
        return False
    _last_minute[agent_id] = minute
    return True


def clean(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key, (types, maximum) in FIELDS.items()
            if type(raw.get(key)) in types and 0 <= raw[key] <= maximum}


def record(conn, agent_id, values: dict, now) -> None:
    """``values`` já passou por ``clean``. A poda só roda quando um ponto novo entra."""
    minute = now.replace(second=0, microsecond=0)
    inserted = conn.execute(
        f"insert into agent_metric_samples(agent_id, sampled_at, {', '.join(values)}) "
        f"values (%s, %s{', %s' * len(values)}) on conflict (agent_id, sampled_at) do nothing",
        (agent_id, minute, *values.values())).rowcount
    if inserted:
        conn.execute('delete from agent_metric_samples where agent_id=%s and sampled_at < %s',
                     (agent_id, minute - RETENTION))
