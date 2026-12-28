"""Consultas de catálogo: status do jogo, popularidade real, destaque e seções do dashboard."""
import copy
import json
import os
import threading
import time
from datetime import datetime, timedelta

from ..core import timeutil
from . import game_offerings, scheduling
from .settings_store import disabled_platforms, get_settings, settings_generation

STATUS_LABEL = {'available': 'Disponível', 'in_use': 'Em uso', 'queue_open': 'Fila aberta', 'scheduled': 'Agendado',
                'unavailable': 'Indisponível', 'maintenance': 'Manutenção', 'closed': 'Encerrado'}
MIN_REVIEWS_FOR_REAL_AVG = 11
_card_cache: dict[tuple, tuple[float, datetime, dict]] = {}
_card_cache_lock = threading.Lock()
_CARD_CACHE_MAX_ENTRIES = 512


def clear_card_cache() -> None:
    with _card_cache_lock:
        _card_cache.clear()
    invalidate_catalog_cache()


# Card 340 fase C: partes editoriais do catálogo (lista de jogos publicados, rótulos, popularidade) mudam raramente
# mas eram relidas inteiras (`select * from games`) a cada request da home/lista (~35 KB por request). Cache de
# processo com TTL curto. Disponibilidade, fila e preço continuam vivos (card/scheduling). CATALOG_CACHE_TTL_SECONDS=0
# desliga (rollback sem reverter código). Escritas pelos helpers insert/update em games/atribuições e salvar
# parâmetros invalidam na hora; demais escritas diretas expiram no máximo no TTL.
_shared_cache: dict[tuple, tuple[float, object]] = {}
_shared_lock = threading.Lock()
_shared_epoch = 0
# Limite por balde: o filtro `owner` vem de query pública; chaves aleatórias só podem girar o balde 'owner'
# e nunca expulsam a lista completa, rótulos e popularidade (balde 'main').
_SHARED_MAX_ENTRIES = {'main': 64, 'owner': 16}


def catalog_cache_ttl() -> float:
    raw = os.getenv('CATALOG_CACHE_TTL_SECONDS')
    if raw is None:
        return 60.0
    try:
        value = float(raw)
    except ValueError:
        return 60.0
    return value if value == value and 0 <= value <= 300 else 60.0


def invalidate_catalog_cache() -> None:
    global _shared_epoch
    with _shared_lock:
        _shared_cache.clear()
        _shared_epoch += 1


def cache_version() -> int:
    return _shared_epoch


def invalidate_after_commit(conn) -> None:
    """Invalida só depois do commit (senão uma leitura concorrente repovoaria com dado antigo)."""
    from ..core.db import after_commit
    try:
        after_commit(conn, invalidate_catalog_cache)
    except RuntimeError:   # fora de transação gerenciada
        invalidate_catalog_cache()


def _shared(key: tuple, loader, bucket: str = 'main'):
    ttl = catalog_cache_ttl()
    if ttl <= 0:
        return loader()
    key = (bucket, *key, settings_generation())
    mono = time.monotonic()
    with _shared_lock:
        hit = _shared_cache.get(key)
        epoch = _shared_epoch
        if hit is not None and mono - hit[0] < ttl:
            return copy.deepcopy(hit[1])
    value = loader()
    with _shared_lock:
        if epoch == _shared_epoch:   # uma invalidação durante a leitura descarta o resultado
            same = [k for k in _shared_cache if k[0] == bucket]
            if len(same) >= _SHARED_MAX_ENTRIES[bucket]:
                _shared_cache.pop(same[0])
            _shared_cache[key] = (mono, copy.deepcopy(value))
    return value


def ratings_query(game_ids: list) -> tuple[str, tuple]:
    """Contagem e média das avaliações visíveis por (jogo, proprietário). Usada também no pipeline do detalhe."""
    return ("""select r.game_id::text as game_id,
                      c.owner_user_id::text as owner_user_id,
                      count(*)::int as count,
                      avg(f.rating)::float as avg_rating
               from session_feedback f
               join game_sessions s on s.id = f.session_id
               join reservations r on r.id = s.reservation_id
               join consoles c on c.id = s.console_id
               where f.hidden_at is null
                 and r.game_id = any(%s::uuid[])
               group by r.game_id, c.owner_user_id""", (game_ids,))


def ratings_map(rows) -> dict[tuple[str, str | None], tuple[int, float]]:
    return {(row['game_id'], row['owner_user_id']): (int(row['count']), float(row['avg_rating'])) for row in rows}


def ratings_by_game_owner(conn, game_ids: list) -> dict[tuple[str, str | None], tuple[int, float]]:
    """Busca em lote (1 consulta) a contagem e a média real de avaliações visíveis por (jogo, proprietário)."""
    if not game_ids:
        return {}
    return ratings_map(conn.execute(*ratings_query(game_ids)).fetchall())


def _effective_rating(count: int, real_avg: float) -> float:
    return 5.0 if count < MIN_REVIEWS_FOR_REAL_AVG else round(real_avg, 1)


def price_per_minute_cents(offers: list[dict]) -> int | None:
    """Menor preço por minuto entre as ofertas (card 500, C6): o catálogo mostra "R$ x/min"."""
    return min((int(o['price_cents'] / o['minutes'] + 0.5) for o in offers), default=None)


def game_rating_summary(consoles: list[dict], game_id: str, ratings_map: dict, owner_filter: str = '') -> tuple[float, int]:
    """Calcula a nota exibida no card a partir das médias por (jogo, proprietário).
    Quando há filtro de proprietário ativo, usa apenas os consoles dele.
    Quando o card reúne vários proprietários, calcula a média simples das notas efetivas de cada proprietário."""
    pool = consoles
    if owner_filter.strip():
        target = owner_filter.strip().lower()
        matched = [c for c in consoles if (scheduling.console_owner_label(c) or '').lower() == target]
        if matched:
            pool = matched
    owners = list(dict.fromkeys(str(c['owner_user_id']) if c.get('owner_user_id') is not None else None for c in pool))
    if not owners:
        return 5.0, 0
    effs: list[float] = []
    total_count = 0
    for oid in owners:
        cnt, avg = ratings_map.get((str(game_id), oid), (0, 5.0))
        effs.append(_effective_rating(cnt, avg))
        total_count += cnt
    if len(effs) == 1:
        return effs[0], total_count
    return round(sum(effs) / len(effs), 1), total_count


def platform_labels(conn, game_id) -> list[dict]:
    return conn.execute('''select p.code, p.name, p.family from game_platforms gp join platforms p on p.id=gp.platform_id
                           where gp.game_id=%s order by p.name''', (game_id,)).fetchall()


def genre_labels(conn, game_id) -> list[str]:
    return [r['name'] for r in conn.execute('''select g.name from game_genres gg join genres g on g.id=gg.genre_id
                                               where gg.game_id=%s order by g.name''', (game_id,)).fetchall()]


def game_live(conn, game: dict, *, ratings_map: dict | None = None, ratings_enabled: bool | None = None,
              owner_filter: str = '', batch=None) -> dict:
    """Status, fila e estimativa calculados a partir de dados reais."""
    n = timeutil.now()
    if game['status'] != 'published' or game['deleted_at']:
        return {'status': 'closed', 'status_label': STATUS_LABEL['closed'], 'queue_size': 0, 'estimated_wait_minutes': None,
                'owner_label': None, 'rating': None, 'rating_count': None}
    consoles = batch.consoles(game['id']) if batch else scheduling.eligible_consoles(conn, game['id'])
    queue_size = 0
    playing = False
    if consoles and batch:
        queue_size, playing = batch.queue(consoles)
    elif consoles:
        q = conn.execute("""select count(*) filter (where status in ('next','waiting')) waiting,
                                   count(*) filter (where status='playing') playing
                            from queue_entries where console_id = any(%s) and status in ('playing','next','waiting')""",
                         ([c['id'] for c in consoles],)).fetchone()
        queue_size = q['waiting'] + q['playing']
        playing = q['playing'] > 0
    offers = batch.offers(game, consoles) if batch else scheduling.offered_minutes(conn, game, consoles=consoles)
    st = get_settings(conn)
    rate = st['booking_rate_cents_per_minute']
    if rate and any(c['owner_user_id'] is None for c in consoles):
        offers = [{'minutes': 1, 'price_cents': rate}]
    wait = None
    start = None
    if consoles and offers:
        if batch:
            start = batch.first_start(game['id'], offers[0]['minutes'], consoles)
        else:
            slots = scheduling.find_slots(conn, game['id'], offers[0]['minutes'], 'queue', consoles=consoles)
            start = slots[0].start if slots else None
        if start:
            wait = max(0, int((start - n).total_seconds() // 60))
    if not consoles:
        maint = batch.in_maintenance(game['id']) if batch else conn.execute(
            """select 1 from console_game_assignments a join consoles c on c.id=a.console_id
               where a.game_id=%s and a.status='active' and a.ends_at > %s and c.status='maintenance' limit 1""",
            (game['id'], n)).fetchone()
        key = 'maintenance' if maint else 'unavailable'
    elif start is None:
        key = 'unavailable'
    elif start > n + timedelta(minutes=60) and queue_size == 0:
        key = 'scheduled'
    elif queue_size == 0:
        key = 'available'
    elif playing and queue_size == 1:
        key = 'in_use'
    else:
        key = 'queue_open'
    show_ratings = bool(st.get('catalog_ratings_enabled', True)) if ratings_enabled is None else ratings_enabled
    if show_ratings and not game.get('is_coming_soon'):
        rmap = ratings_map if ratings_map is not None else ratings_by_game_owner(conn, [game['id']])
        rating, rating_count = game_rating_summary(consoles, str(game['id']), rmap, owner_filter=owner_filter)
    else:
        rating, rating_count = None, None
    return {'status': key, 'status_label': STATUS_LABEL[key], 'queue_size': queue_size, 'estimated_wait_minutes': wait,
            'next_start_at': start.isoformat() if start else None,
            'starting_price_cents': min((o['price_cents'] for o in offers), default=None),
            'price_per_minute_cents': price_per_minute_cents(offers),
            'owner_label': scheduling.game_owner_label(consoles),
            'rating': rating, 'rating_count': rating_count}


def popularity(conn, days: int, metric: str) -> dict:
    return _shared(('popularity', days, metric), lambda: _popularity(conn, days, metric))


def _popularity(conn, days: int, metric: str) -> dict:
    since = timeutil.now() - timedelta(days=days)
    if metric == 'revenue':
        q = """select r.game_id, sum(p.amount_cents) v from payments p join reservations r on r.id=p.reservation_id
               where p.status='approved' and p.approved_at >= %s group by r.game_id"""
    elif metric == 'sessions_sold':
        q = """select game_id, count(*) v from reservations where status in ('confirmed','active','completed','no_show')
               and confirmed_at >= %s group by game_id"""
    else:
        q = """select r.game_id, sum(s.seconds_used) v from game_sessions s join reservations r on r.id=s.reservation_id
               where s.ended_at >= %s group by r.game_id"""
    return {str(r['game_id']): float(r['v'] or 0) for r in conn.execute(q, (since,)).fetchall()}


def labels_by_game(conn, game_ids: list) -> dict[str, tuple[list[dict], list[str]]]:
    """Plataformas e gêneros de vários jogos em 2 consultas (em vez de 2 por jogo)."""
    return _shared(('labels', tuple(sorted(str(g) for g in game_ids))), lambda: _labels_by_game(conn, game_ids))


def _labels_by_game(conn, game_ids: list) -> dict[str, tuple[list[dict], list[str]]]:
    out: dict[str, tuple[list[dict], list[str]]] = {str(gid): ([], []) for gid in game_ids}
    if not out:
        return out
    for r in conn.execute('''select gp.game_id::text as game_id, p.code, p.name, p.family from game_platforms gp
                             join platforms p on p.id=gp.platform_id where gp.game_id = any(%s::uuid[]) order by p.name''',
                          (list(out),)).fetchall():
        out[r['game_id']][0].append(r)
    for r in conn.execute('''select gg.game_id::text as game_id, g.name from game_genres gg
                             join genres g on g.id=gg.genre_id where gg.game_id = any(%s::uuid[]) order by g.name''',
                          (list(out),)).fetchall():
        out[r['game_id']][1].append(r['name'])
    return out


def card(conn, g: dict, *, ratings_map: dict | None = None, ratings_enabled: bool | None = None,
         owner_filter: str = '', labels: dict | None = None, offer_key: tuple | None = None, batch=None) -> dict:
    # Só dados públicos. Filtro e avaliações participam da chave; cópias impedem
    # que a resposta de um chamador altere a de outro. offer_key vem do lote deste request.
    ratings_key = None if ratings_map is None else tuple(sorted(
        (str(owner), count, avg) for (gid, owner), (count, avg) in ratings_map.items()
        if gid == str(g['id'])
    ))
    key = (json.dumps(g, sort_keys=True, default=str), ratings_enabled, ratings_key, owner_filter,
           game_offerings.offer_cache_key(conn, g['id']) if offer_key is None else offer_key)
    n, mono = timeutil.now(), time.monotonic()
    with _card_cache_lock:
        entry = _card_cache.get(key)
    if entry is not None:
        cached_mono, cached_now, payload = entry
        if (mono - cached_mono < scheduling.AVAILABILITY_CACHE_TTL_SECONDS
                and abs((n - cached_now).total_seconds()) < scheduling.AVAILABILITY_CACHE_TTL_SECONDS):
            return copy.deepcopy(payload)
    payload = _card(conn, g, ratings_map=ratings_map, ratings_enabled=ratings_enabled, owner_filter=owner_filter,
                    labels=labels, batch=batch)
    with _card_cache_lock:
        if len(_card_cache) >= _CARD_CACHE_MAX_ENTRIES:
            _card_cache.pop(next(iter(_card_cache)))
        _card_cache[key] = (mono, n, payload)
    return copy.deepcopy(payload)


def _card(conn, g: dict, *, ratings_map: dict | None = None, ratings_enabled: bool | None = None,
          owner_filter: str = '', labels: dict | None = None, batch=None) -> dict:
    live = game_live(conn, g, ratings_map=ratings_map, ratings_enabled=ratings_enabled, owner_filter=owner_filter,
                     batch=batch)
    known = (labels or {}).get(str(g['id']))
    plats, genres = known if known else (platform_labels(conn, g['id']), genre_labels(conn, g['id']))
    return {'id': str(g['id']), 'slug': g['slug'], 'title': g['title'], 'cover_url': g['cover_url'],
            'banner_url': g['banner_url'], 'short_description': g['short_description'],
            'platforms': [{'code': p['code'], 'name': p['name'], 'family': p['family']} for p in plats],
            'genres': list(genres), 'release_date': g['release_date'].isoformat() if g['release_date'] else None,
            'is_demo': g['is_demo'], **live,
            **({'status': 'coming_soon', 'status_label': 'Em breve', 'queue_size': 0, 'estimated_wait_minutes': None,
                'next_start_at': None, 'owner_label': None, 'rating': None, 'rating_count': None} if g.get('is_coming_soon') else {}),
            'coming_soon': bool(g.get('is_coming_soon'))}


PLATFORM_ON = """(not exists (select 1 from game_platforms gp where gp.game_id=games.id)
                   or exists (select 1 from game_platforms gp join platforms pl on pl.id=gp.platform_id
                              where gp.game_id=games.id and not (pl.code = any(%s))))"""


def visible_sql() -> str:
    # O cadastro mestre permanece para histórico. Só há oferta com vínculo válido;
    # offline/manutenção não equivalem a exclusão. Anúncios "Em breve" são editoriais.
    return f"""(coalesce(games.is_coming_soon, false)
                or exists (select 1 from console_game_assignments a join consoles c on c.id=a.console_id
                           where a.game_id=games.id and a.status in ('active','pending_review') and a.ends_at>clock_timestamp()
                             and c.deleted_at is null
                             and {game_offerings.recognized_sql()}))"""


def registered_owners(conn) -> list[str]:
    """Nomes públicos de todos os proprietários cadastrados (sem e-mail, documento ou ID interno)."""
    rows = conn.execute(
        """select btrim(u.username) as username
           from users u
           join role_assignments ra on ra.user_id = u.id and ra.revoked_at is null
           join roles r on r.id = ra.role_id and r.code = 'owner'
           where u.deleted_at is null
             and u.status = 'active'
             and nullif(btrim(u.username), '') is not null
           group by btrim(u.username)
           order by lower(btrim(u.username)), btrim(u.username)"""
    ).fetchall()
    return [r['username'] for r in rows]


def published_games(conn, owner: str = '') -> list[dict]:
    """Jogos publicados, exceto os que só existem em plataformas desligadas nos Parâmetros."""
    off = disabled_platforms(conn)
    # lower(): o SQL compara lower(btrim(username)) = lower(owner); a chave normalizada junta variações de caixa.
    owner_key = owner.strip().lower()
    return _shared(('games', owner_key, tuple(off)), lambda: _published_games(conn, owner, off),
                   bucket='owner' if owner_key else 'main')


def _published_games(conn, owner: str, off: list) -> list[dict]:
    owner_q = owner.strip()
    owner_sql = ''
    params: list = [off]
    if owner_q:
        owner_sql = f""" and not coalesce(is_coming_soon, false)
            and exists (
                select 1
                from console_game_assignments a
                join consoles c on c.id = a.console_id
                join users u on u.id = c.owner_user_id
                where a.game_id = games.id
                  and a.status = 'active'
                  and a.ends_at > %s
                  and {game_offerings.recognized_sql()}
                  and c.deleted_at is null
                  and c.is_published
                  and not exists (select 1 from platforms pl where pl.id = c.platform_id and pl.code = any(%s))
                  and u.deleted_at is null
                  and u.status = 'active'
                  and lower(btrim(u.username)) = lower(%s)
                  and exists (
                      select 1 from role_assignments ra
                      join roles r on r.id = ra.role_id
                      where ra.user_id = u.id and ra.revoked_at is null and r.code = 'owner'
                  )
            )"""
        params.extend([timeutil.now(), off, owner_q])
    return conn.execute(
        f"select * from games where status='published' and deleted_at is null and {PLATFORM_ON} and {visible_sql()}{owner_sql} "
        "order by is_coming_soon, featured_rank nulls last, title",
        params,
    ).fetchall()


def featured(conn, games: list[dict]) -> tuple[dict | None, str]:
    games = [g for g in games if not g.get('is_coming_soon')]   # "Em breve" nunca vira destaque da home
    manual = [g for g in games if g['featured_manual']]
    if manual:
        return manual[0], 'Destaque da semana'
    st = get_settings(conn)
    pop = popularity(conn, int(st['featured_window_days']), st['featured_metric'])
    if pop:
        best = max(games, key=lambda g: pop.get(str(g['id']), 0), default=None)
        if best is not None and pop.get(str(best['id']), 0) > 0:
            return best, 'Mais jogado da semana'
    return (games[0] if games else None), 'Em destaque'
