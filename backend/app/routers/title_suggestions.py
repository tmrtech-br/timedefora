"""MEL-0096: sugestões de título de jogo para o cadastro (nomes que o sistema já conhece)."""
import unicodedata

from fastapi import APIRouter, Depends, Query

from ..core.db import all_, tx
from ..core.deps import Principal, verified_user

router = APIRouter(tags=['games'])
MAX_LIMIT = 50


def fold(text: str) -> str:
    """Minúsculas e sem acento, para a busca não depender de digitação exata."""
    base = unicodedata.normalize('NFKD', text or '')
    return ''.join(c for c in base if not unicodedata.combining(c)).casefold().strip()


def suggest(names: list[str], q: str, limit: int, offset: int) -> dict:
    """Filtra, remove repetidos (sem acento/caixa) e ordena: começa com a busca, depois contém."""
    needle = fold(q)
    seen: dict[str, str] = {}
    for name in names:
        clean = ' '.join((name or '').split())
        key = fold(clean)
        if clean and key not in seen and (not needle or needle in key):
            seen[key] = clean
    ordered = sorted(seen.items(), key=lambda kv: (not kv[0].startswith(needle), kv[0]))
    page = [name for _, name in ordered[offset:offset + limit]]
    return {'titles': page, 'total': len(ordered), 'has_more': offset + limit < len(ordered)}


@router.get('/games/title-suggestions')
def title_suggestions(q: str = Query('', max_length=100), limit: int = Query(30, ge=1, le=MAX_LIMIT),
                      offset: int = Query(0, ge=0, le=5000), p: Principal = Depends(verified_user)):
    """Só nomes (já públicos no catálogo ou vistos pelo reconhecimento de jogo); nada de ids, consoles ou contas."""
    with tx() as conn:
        # Teto de 5000 nomes únicos antes do filtro; o catálogo de um serviço deste porte fica muito abaixo disso.
        rows = all_(conn, '''select title name from games where deleted_at is null
                             union select title_name from game_launch_scripts where coalesce(title_name, '') <> ''
                             order by 1 limit 5000''')
    return suggest([r['name'] for r in rows], q, limit, offset)
