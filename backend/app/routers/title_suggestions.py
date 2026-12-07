"""MEL-0096: nomes do sistema seguidos do catálogo local PS4/PS5."""

from fastapi import APIRouter, Depends, Query

from ..core.db import all_, tx
from ..core.deps import Principal, verified_user
from ..services.title_catalog import fold, suggest, combined_suggestions, search_catalog

router = APIRouter(tags=['games'])
MAX_LIMIT = 50


@router.get('/games/title-suggestions')
def title_suggestions(q: str = Query('', max_length=100), limit: int = Query(30, ge=1, le=MAX_LIMIT),
                      offset: int = Query(0, ge=0), p: Principal = Depends(verified_user)):
    """Só nomes (já públicos no catálogo ou vistos pelo reconhecimento de jogo); nada de ids, consoles ou contas."""
    with tx() as conn:
        # O teto legado se aplica somente aos nomes do sistema, nunca ao catálogo externo.
        rows = all_(conn, '''select title name from games where deleted_at is null
                             union select title_name from game_launch_scripts where coalesce(title_name, '') <> ''
                             order by 1 limit 5000''')
        return combined_suggestions([r['name'] for r in rows], q, limit, offset,
                                    lambda query, size, start, excluded:
                                    search_catalog(conn, query, size, start, excluded))
