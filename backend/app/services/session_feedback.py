"""Avaliação da partida (1 a 5 estrelas, com meia estrela, e comentário opcional)."""
import math
from decimal import Decimal

from ..core import timeutil
from ..core.db import all_, audit_event, insert, one
from ..core.errors import conflict, not_found, unprocessable

RATINGS = range(1, 6)


def _own_session(conn, user_id, session_id, lock: bool = False) -> dict:
    s = one(conn, 'select id, user_id, status, end_reason, contract_ends_at from game_sessions where id=%s'
            + (' for update' if lock else ''), (session_id,))
    if not s or str(s['user_id']) != user_id:
        raise not_found('Sessão não encontrada.')
    return s


def _finished(s: dict) -> bool:
    # O jogador vê o fim assim que o tempo contratado acaba, antes de o servidor marcar a sessão como encerrada.
    return s['status'] not in ('ready', 'active') or s['contract_ends_at'] <= timeutil.now()


def _saved(conn, session_id) -> dict | None:
    return one(conn, 'select rating, comment, created_at from session_feedback where session_id=%s', (session_id,))


def state(conn, user_id, session_id) -> dict:
    s = _own_session(conn, user_id, session_id)
    saved = _saved(conn, session_id)
    # Quem não apareceu não tem o que avaliar.
    return {'can_rate': saved is None and _finished(s) and s['end_reason'] != 'no_show', 'feedback': saved}


def _normalize_rating(rating: float | Decimal | int) -> float:
    val = float(rating)
    if not math.isfinite(val) or val < 1.0 or val > 5.0 or round(val * 2) != val * 2:
        raise unprocessable('invalid_rating', 'A nota deve ser de 1 a 5 em passos de 0,5.')
    return round(val, 1)


def create(conn, user_id, session_id, rating: float, comment: str) -> dict:
    norm = _normalize_rating(rating)
    s = _own_session(conn, user_id, session_id, lock=True)
    if not _finished(s):
        raise conflict('session_not_finished', 'A avaliação é liberada quando a partida termina.')
    if s['end_reason'] == 'no_show':
        raise conflict('session_not_played', 'Esta sessão não foi jogada.')
    if _saved(conn, session_id):
        raise conflict('already_rated', 'Você já avaliou esta partida.')
    insert(conn, 'session_feedback', {'session_id': session_id, 'user_id': user_id, 'rating': norm, 'comment': comment.strip()})
    return _saved(conn, session_id)


def moderate(conn, feedback_id, hidden: bool, actor_id, reason: str = '') -> dict:
    row = one(conn, 'select id, hidden_at from session_feedback where id=%s for update', (feedback_id,))
    if not row:
        raise not_found('Avaliação não encontrada.')
    clean_reason = reason.strip()
    if hidden:
        updated = one(conn, '''update session_feedback
                               set hidden_at=coalesce(hidden_at, %s), hidden_by=%s, hidden_reason=%s
                               where id=%s returning id, rating, hidden_at, hidden_reason''',
                      (timeutil.now(), actor_id, clean_reason, feedback_id))
        audit_event(conn, 'feedback.hidden', 'session_feedback', feedback_id, reason=clean_reason)
    else:
        updated = one(conn, '''update session_feedback
                               set hidden_at=null, hidden_by=null, hidden_reason=''
                               where id=%s returning id, rating, hidden_at, hidden_reason''',
                      (feedback_id,))
        audit_event(conn, 'feedback.unhidden', 'session_feedback', feedback_id, reason=clean_reason)
    return updated


def report(conn, rating: float | None = None, with_comment: bool = False) -> dict:
    """Painel da equipe: o resumo considera avaliações visíveis (não ocultadas); os filtros valem para a lista."""
    rows = all_(conn, 'select rating, count(*) n from session_feedback where hidden_at is null group by rating')
    total = sum(r['n'] for r in rows)
    weighted_sum = sum(float(r['rating']) * r['n'] for r in rows)
    buckets = {k: 0 for k in RATINGS}
    for r in rows:
        bucket = min(5, max(1, int(float(r['rating']))))
        buckets[bucket] += r['n']
    commented = one(conn, "select count(*) n from session_feedback where hidden_at is null and comment <> ''")['n']
    items = all_(conn, '''select f.id, f.rating, f.comment, f.created_at, f.hidden_at, f.hidden_reason,
                                 u.username, g.title game, c.name console,
                                 r.code reservation_code, s.end_reason, s.seconds_used, s.input_device
                          from session_feedback f
                          join game_sessions s on s.id=f.session_id join users u on u.id=f.user_id
                          join reservations r on r.id=s.reservation_id join games g on g.id=r.game_id
                          join consoles c on c.id=s.console_id
                          where (%s::numeric is null or f.rating = %s::numeric) and (not %s or f.comment <> '')
                          order by f.created_at desc, f.id limit 200''', (rating, rating, with_comment))
    return {'summary': {'total': total, 'with_comment': commented,
                        'average': round(weighted_sum / total, 1) if total else None,
                        'by_rating': {str(k): buckets.get(k, 0) for k in RATINGS}},
            'items': items}
