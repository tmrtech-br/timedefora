"""Avaliação da partida (1 a 5 estrelas e comentário opcional)."""
from ..core import timeutil
from ..core.db import all_, insert, one
from ..core.errors import conflict, not_found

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


def create(conn, user_id, session_id, rating: int, comment: str) -> dict:
    s = _own_session(conn, user_id, session_id, lock=True)
    if not _finished(s):
        raise conflict('session_not_finished', 'A avaliação é liberada quando a partida termina.')
    if s['end_reason'] == 'no_show':
        raise conflict('session_not_played', 'Esta sessão não foi jogada.')
    if _saved(conn, session_id):
        raise conflict('already_rated', 'Você já avaliou esta partida.')
    insert(conn, 'session_feedback', {'session_id': session_id, 'user_id': user_id, 'rating': rating, 'comment': comment.strip()})
    return _saved(conn, session_id)


def report(conn, rating: int | None = None, with_comment: bool = False) -> dict:
    """Painel da equipe: o resumo considera todas as avaliações; os filtros valem para a lista."""
    counts = {r['rating']: r['n'] for r in all_(conn, 'select rating, count(*) n from session_feedback group by rating')}
    total = sum(counts.values())
    commented = one(conn, "select count(*) n from session_feedback where comment <> ''")['n']
    items = all_(conn, '''select f.id, f.rating, f.comment, f.created_at, u.username, g.title game, c.name console,
                                 r.code reservation_code, s.end_reason, s.seconds_used, s.input_device
                          from session_feedback f
                          join game_sessions s on s.id=f.session_id join users u on u.id=f.user_id
                          join reservations r on r.id=s.reservation_id join games g on g.id=r.game_id
                          join consoles c on c.id=s.console_id
                          where (%s::int is null or f.rating = %s::int) and (not %s or f.comment <> '')
                          order by f.created_at desc, f.id limit 200''', (rating, rating, with_comment))
    return {'summary': {'total': total, 'with_comment': commented,
                        'average': round(sum(k * n for k, n in counts.items()) / total, 1) if total else None,
                        'by_rating': {str(k): counts.get(k, 0) for k in RATINGS}},
            'items': items}
