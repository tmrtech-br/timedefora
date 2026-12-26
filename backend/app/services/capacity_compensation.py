"""Card 449: tempo sem vídeo porque a placa de vídeo estava lotada é devolvido por inteiro ao cliente.

O agente informa episódios (início e fim) na resposta autenticada de status. Eles ficam guardados
em tabela própria; o que não coincide com uma queda do console entra em session_console_outages e
recebe o mesmo crédito dela, sem descontar a tolerância de reconexão e sem pagar duas vezes.
"""
import math
import re
from datetime import timedelta

from ..core.db import tx
from ..gamebridge import get_adapter

_EPISODE = re.compile(r'[A-Za-z0-9-]{8,64}')
ORPHAN_SECONDS = 10  # sem notícia do episódio há mais que isso, só vale o que o agente comprovou
MAX_EVENTS = 100
MIN_SECONDS = 1  # piscada de lotação menor que isso não vira crédito, evento nem aviso


def _valid(events):
    for event in events[-MAX_EVENTS:]:
        if not isinstance(event, dict):
            continue
        episode, start, end = event.get('episode'), event.get('started_seconds_ago'), event.get('ended_seconds_ago')
        if not isinstance(episode, str) or not _EPISODE.fullmatch(episode):
            continue
        if type(start) not in (int, float) or not math.isfinite(start) or not 0 <= start <= 86400:
            continue
        if end is not None and (type(end) not in (int, float) or not math.isfinite(end) or not 0 <= end <= start):
            continue
        yield episode, start, end


def apply(session_id, events, observed_at):
    from .console_reconnect import lock_session
    events = list(_valid(events))
    if not events:
        return
    with tx() as conn:
        s = lock_session(conn, session_id, skip_locked=True)
        if (not s or s['status'] != 'active' or not s['first_connected_at']
                or get_adapter(s['adapter_method']).simulated):
            return
        floor = max(s['first_connected_at'], s['contract_starts_at'])
        for episode, start_ago, end_ago in events:
            start = max(floor, observed_at - timedelta(seconds=start_ago))
            end = None if end_ago is None else max(start, observed_at - timedelta(seconds=end_ago))
            # O primeiro início e o primeiro fim vistos valem: repetições não deslocam o intervalo.
            conn.execute('''insert into session_capacity_video_outages
                    (session_id, episode, started_at, last_seen_at, ended_at) values (%s,%s,%s,%s,%s)
                on conflict (session_id, episode) do update set
                    last_seen_at=greatest(session_capacity_video_outages.last_seen_at, excluded.last_seen_at),
                    ended_at=coalesce(session_capacity_video_outages.ended_at,
                        case when excluded.ended_at is null then null
                             else greatest(session_capacity_video_outages.started_at, excluded.ended_at) end)''',
                         (session_id, episode, start, observed_at, end))
        _settle(conn, session_id)


def _pieces(conn, session_id, start, end):
    """Trechos de [start, end] ainda não contados em nenhuma queda (do console ou de lotação)."""
    pieces = [(start, end)] if end > start else []  # trecho vazio não vira crédito nem aviso
    for o in conn.execute('''select started_at, ended_at from session_console_outages
            where session_id=%s and ended_at is not null and ended_at>%s and started_at<%s
            order by started_at''', (session_id, start, end)).fetchall():
        pieces = [part for a, b in pieces
                  for part in ((a, min(b, o['started_at'])), (max(a, o['ended_at']), b)) if part[1] > part[0]]
    return pieces


def _insert_outage(conn, session_id, start, end):
    return conn.execute('''insert into session_console_outages(session_id, started_at, ended_at)
        values (%s,%s,%s) returning id''', (session_id, start, end)).fetchone()['id']


def _mark(conn, row_id, ended_at):
    conn.execute('''update session_capacity_video_outages set ended_at=%s, settled_at=%s where id=%s''',
                 (ended_at, ended_at, row_id))


def _too_short(start, end):
    return (end - start).total_seconds() < MIN_SECONDS


def _settle(conn, session_id):
    from .console_reconnect import _credit_outage, notify_restored
    rows = conn.execute('''select * from session_capacity_video_outages
        where session_id=%s and settled_at is null and ended_at is not null order by started_at''',
                        (session_id,)).fetchall()
    credit = uncredited = 0
    current = last_end = None
    for episode in rows:
        if _too_short(episode['started_at'], episode['ended_at']):
            _mark(conn, episode['id'], episode['ended_at'])
            continue
        # Queda do console ainda aberta: ela é quem conta o trecho; resolve depois que fechar.
        if conn.execute('''select 1 from session_console_outages where session_id=%s and ended_at is null
                and started_at<%s''', (session_id, episode['ended_at'])).fetchone():
            continue
        for start, end in _pieces(conn, session_id, episode['started_at'], episode['ended_at']):
            current = conn.execute('select * from game_sessions where id=%s', (session_id,)).fetchone()
            outage_id = _insert_outage(conn, session_id, start, end)
            paid, unpaid = _credit_outage(conn, {**current, 'console_down_since': start}, end,
                                          outage_id=outage_id, bump_video=False, notify=False)
            credit, uncredited, last_end = credit + paid, uncredited + unpaid, end
        _mark(conn, episode['id'], episode['ended_at'])
    if last_end is not None:  # um aviso só pelo que foi devolvido nesta resposta
        notify_restored(conn, current, last_end, credit, uncredited)


def close_on_end(conn, s, n):
    """Sessão encerrando: o que falta contar vira tempo não jogado e não creditado (recuperável)."""
    rows = conn.execute('''select * from session_capacity_video_outages
        where session_id=%s and settled_at is null order by started_at''', (s['id'],)).fetchall()
    for episode in rows:
        end = episode['ended_at']
        if end is None:
            seen = episode['last_seen_at']
            end = n if (n - seen).total_seconds() <= ORPHAN_SECONDS else seen
        end = max(episode['started_at'], min(end, n, s['contract_ends_at']))
        lost = 0
        if _too_short(episode['started_at'], end):
            end = episode['started_at']
        for start, stop in _pieces(conn, s['id'], episode['started_at'], end):
            _insert_outage(conn, s['id'], start, stop)
            lost += math.ceil((stop - start).total_seconds())
        _mark(conn, episode['id'], end)
        if lost:
            s = conn.execute('''update game_sessions set uncredited_seconds=uncredited_seconds+%s
                where id=%s returning *''', (lost, s['id'])).fetchone()
    return s
