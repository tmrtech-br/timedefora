"""Rotas públicas: home/dashboard, catálogo, página do jogo, filas públicas, políticas."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID
import os

import psycopg
from fastapi import APIRouter, Depends, Query, Request, Response

from ..core import public_cache, security, timeutil
from ..core.db import all_, get_pool, one, tx
from ..core.deps import SESSION_COOKIE, Principal, client_ip, optional_user, verified_user
from ..core.errors import forbidden, not_found
from ..services import catalog, game_offerings, legal, owners, scheduling, streamer_link, streamer_terms, support_attachments
from ..services.catalog_batch import LiveBatch, _pipeline_fetchall
from ..services.settings_store import (PUBLIC_FLAGS, disabled_platforms, get_settings, settings_generation,
                                       settings_snapshot)
from .common import jsonable

router = APIRouter(tags=['catálogo'])


def _version() -> tuple:
    """Salvar parâmetros ou mudar o catálogo neste processo descarta na hora o que está em cache."""
    return settings_generation(), catalog.cache_version()


def _home_base() -> dict:
    """Parte da home igual para todos. Nada de usuário e nada da fila ao vivo: o resultado vai para o cache."""
    with tx() as conn, settings_snapshot():
        games = catalog.published_games(conn)
        feat, label = catalog.featured(conn, games)
        st = get_settings(conn)
        ratings_enabled = bool(st.get('catalog_ratings_enabled', True))
        ratings_map = catalog.ratings_by_game_owner(conn, [g['id'] for g in games]) if ratings_enabled else {}
        labels = catalog.labels_by_game(conn, [g['id'] for g in games])
        offer_keys = game_offerings.offer_cache_keys(conn, [g['id'] for g in games])
        batch = LiveBatch(conn, games)
        cards = [catalog.card(conn, g, ratings_map=ratings_map, ratings_enabled=ratings_enabled, labels=labels,
                              offer_key=offer_keys[str(g['id'])], batch=batch) for g in games]
        head = {'demo_mode': any(g['is_demo'] for g in games), 'sales_paused': bool(st['sales_paused']),
                'support_hours_text': st['support_hours_text'], 'featured': None, 'featured_games': cards[:6]}
        live = None
        if feat:
            fc = next(c for c in cards if c['id'] == str(feat['id']))
            consoles = batch.consoles(feat['id'])
            packages = batch.offers(feat, consoles)
            console_info = None
            if consoles:
                c = consoles[0]
                console_info = {'name': c['name'], 'available': fc['status'] in ('available', 'queue_open', 'in_use'),
                                'status_label': 'disponível' if fc['status'] in ('available', 'queue_open', 'in_use') else fc['status_label'].lower()}
                live = {'consoles': [(c['id'], c['name']) for c in consoles],
                        'game': {'game_title': feat['title'], 'game_slug': feat['slug'], 'cover_url': feat['cover_url']},
                        'estimated_wait_minutes': fc['estimated_wait_minutes']}
            head['featured'] = {**fc, 'highlight_label': label, 'description': feat['description'],
                                'packages': [{'minutes': x['minutes'], 'price_cents': x['price_cents']} for x in packages],
                                'console': console_info}
        pop = catalog.popularity(conn, 7, 'minutes_played')
        n = timeutil.now()
        promo_ids = {str(r['game_id']) for r in all_(conn, '''select distinct game_id from price_packages where active and is_promotion
                     and game_id is not null and (valid_until is null or valid_until > %s)''', (n,))}
    sections = {
        'available_now': [c for c in cards if c['status'] in ('available', 'in_use', 'queue_open')][:12],
        'most_played_week': sorted([c for c in cards if pop.get(c['id'])], key=lambda c: -pop[c['id']])[:12],
        'launches': sorted([c for c in cards if c['release_date']], key=lambda c: c['release_date'], reverse=True)[:12],
        'coming_soon': [c for c in cards if c['status'] == 'scheduled'][:12],
        'promotions': [c for c in cards if c['id'] in promo_ids][:12],
    }
    return {'head': head, 'live': live, 'sections': sections, 'cards': cards}


def _queues(console_ids: list) -> list[list[dict]]:
    with tx() as conn:
        return [scheduling.queue_rows(conn, console_id) for console_id in console_ids]


def _live_queue(live: dict | None, viewer_id) -> dict | None:
    """Fila ao vivo do jogo em destaque (console com mais movimento). Nunca vem de cache."""
    if not live:
        return None
    ids = [console_id for console_id, _ in live['consoles']]
    queues = _queues(ids)
    best_q, best_name = [], None
    for (_, name), q in zip(live['consoles'], queues):
        if len(q) >= len(best_q):
            best_q, best_name = q, name
    mine = next((x for x in best_q if viewer_id is not None and str(x['user_id']) == str(viewer_id)), None)
    return {**live['game'], 'console_name': best_name,
            'playing': next((x['username'] for x in best_q if x['status'] == 'playing'), None),
            'next': next((x['username'] for x in best_q if x['status'] == 'next'), None),
            'my_position': mine['position'] if mine else None,
            'estimated_wait_minutes': live['estimated_wait_minutes'], 'size': len(best_q)}


@router.get('/catalog/home')
def home(request: Request, response: Response, part: str = Query('', pattern='^(public|live)?$'),
         p: Principal | None = Depends(optional_user)):
    # `part=public` é igual para todos (pode ir para a CDN); `part=live` é a fila ao vivo, por pedido.
    # Sem `part`, a resposta completa de sempre. É parâmetro, e não rota nova, para o site novo continuar
    # funcionando com um backend ainda não reiniciado, que ignora `part` e devolve tudo.
    base = public_cache.cached(('home', *_version()), _home_base)
    if part == 'public':
        public_cache.allow_cdn(request, response, SESSION_COOKIE)
        return {**base['head'], 'sections': {**base['sections'], 'favorites': []}}
    live_queue = _live_queue(base['live'], p.user_id if p else None)
    if part == 'live':
        return {'server_time': timeutil.now().isoformat(), 'live_queue': live_queue}
    cards = base['cards']
    out = {'server_time': timeutil.now().isoformat(), **base['head'],
           'live_queue': live_queue, 'sections': dict(base['sections'])}
    favs, ids = set(), set()
    if p:
        with tx() as conn:
            favs = {str(r['game_id']) for r in all_(conn, 'select game_id from favorites where user_id=%s', (p.user_id,))}
            ids = {str(r['game_id']) for r in all_(conn, '''select distinct on (r.game_id) r.game_id from reservations r where r.user_id=%s
                   and r.status in ('completed','active','confirmed') order by r.game_id, r.created_at desc''', (p.user_id,))}
    out['sections']['favorites'] = [c for c in cards if c['id'] in favs][:12]
    if p:
        out['sections']['recent'] = [c for c in cards if c['id'] in ids][:12]
        # Recomendações: mesmos gêneros dos jogos já jogados/favoritos
        liked = {g for c in cards if c['id'] in ids | favs for g in c['genres']}
        out['sections']['recommended'] = [c for c in cards if c['id'] not in ids | favs and set(c['genres']) & liked][:12]
    return out


def _games_base(owner: str) -> tuple[list[dict], dict]:
    with tx() as conn, settings_snapshot():
        games_list = catalog.published_games(conn, owner=owner)
        ratings_enabled = bool(get_settings(conn).get('catalog_ratings_enabled', True))
        ratings_map = catalog.ratings_by_game_owner(conn, [g['id'] for g in games_list]) if ratings_enabled else {}
        labels = catalog.labels_by_game(conn, [g['id'] for g in games_list])
        offer_keys = game_offerings.offer_cache_keys(conn, [g['id'] for g in games_list])
        batch = LiveBatch(conn, games_list)
        cards = [catalog.card(conn, g, ratings_map=ratings_map, ratings_enabled=ratings_enabled, owner_filter=owner,
                              labels=labels, offer_key=offer_keys[str(g['id'])], batch=batch) for g in games_list]
        pop = catalog.popularity(conn, 30, 'minutes_played')
    return cards, pop


@router.get('/catalog/games')
def games(request: Request, response: Response, q: str = '', platform: str = '', genre: str = '', availability: str = '',
          owner: str = '', max_price_cents: int | None = None,
          sort: str = Query('popularity', pattern='^(popularity|price|title|release)$')):
    # Só o dono entra na chave; os demais filtros rodam em memória sobre a lista guardada.
    owner_key = owner.strip().lower()
    base, pop = public_cache.cached(('games', owner_key, *_version()), lambda: _games_base(owner_key),
                                    bucket='owner' if owner_key else 'main')
    public_cache.allow_cdn(request, response, SESSION_COOKIE)
    cards = list(base)  # a ordenação abaixo não pode mexer na lista compartilhada
    ql = q.strip().lower()
    if ql:
        cards = [c for c in cards if ql in c['title'].lower() or any(ql in g.lower() for g in c['genres'])]
    if platform:
        cards = [c for c in cards if any(p['family'] == platform or p['code'] == platform for p in c['platforms'])]
    if genre:
        cards = [c for c in cards if genre in c['genres']]
    if availability:
        cards = [c for c in cards if c['status'] == availability]
    if max_price_cents is not None:
        cards = [c for c in cards if c['starting_price_cents'] is not None and c['starting_price_cents'] <= max_price_cents]
    key = {'popularity': lambda c: (-pop.get(c['id'], 0), c['title']), 'title': lambda c: c['title'],
           # A tela mostra preço por minuto (card 500, C6): a ordem usa o mesmo número.
           'price': lambda c: (c['price_per_minute_cents'] is None, c['price_per_minute_cents'] or 0),
           'release': lambda c: c['release_date'] or ''}[sort]
    cards.sort(key=key, reverse=(sort == 'release'))
    if sort == 'popularity':
        cards.sort(key=lambda c: AVAILABILITY_RANK.get(c['status'], 3))
    return cards


@router.get('/net/ping')
def net_ping():
    """Usado pelo teste de conexão da sala de espera (latência até o servidor)."""
    return Response(status_code=204, headers={'Cache-Control': 'no-store'})


@router.get('/net/download')
def net_download(request: Request, kb: int = Query(1024, ge=64, le=4096)):
    """Bytes aleatórios (não compressíveis) para estimar a velocidade de download até o servidor."""
    security.rate_limit(f'net:{client_ip(request)}', 30, 600)
    return Response(os.urandom(kb * 1024), media_type='application/octet-stream',
                    headers={'Cache-Control': 'no-store', 'Content-Encoding': 'identity'})


def _features() -> dict:
    # Card 539: uma leitura só, sem transação (nada é gravado).
    with get_pool().connection() as conn:
        st = get_settings(conn)
    out = {k: st[k] for k in PUBLIC_FLAGS}
    out['ps5_psn_enabled'] = st.get('ps5_psn_enabled') is True
    out['psapp_link_enabled'] = st.get('psapp_link_enabled') is True      # MEL-0074: só esconde/mostra o vínculo na interface
    out['support_attachments_enabled'] = support_attachments.attachments_enabled()
    return out


@router.get('/features')
def features(request: Request, response: Response):
    """Parâmetros liga/desliga públicos, para a interface esconder o que estiver desativado (o servidor também bloqueia)."""
    out = public_cache.cached(('features', *_version()), _features)
    public_cache.allow_cdn(request, response, SESSION_COOKIE)
    return out


AVAILABILITY_RANK = {'available': 0, 'in_use': 1, 'queue_open': 1, 'scheduled': 2, 'unavailable': 3, 'maintenance': 3,
                     'closed': 3, 'coming_soon': 4}


def _filters() -> dict:
    with tx() as conn, settings_snapshot():
        off = disabled_platforms(conn)
        # Só gêneros de jogos que o catálogo público mostra (mesma regra de /catalog/games): rascunhos, jogos
        # ocultos ou sem oferta não criam opção no filtro.
        visible = [g['id'] for g in catalog.published_games(conn)]
        return {'platforms': jsonable(all_(conn, 'select code, name, family from platforms where not (code = any(%s)) order by name', (off,))),
                'genres': [r['name'] for r in all_(conn, '''select name from genres where exists (
                    select 1 from game_genres gg where gg.genre_id = genres.id and gg.game_id = any(%s::uuid[]))
                    order by name''', (visible,))],
                'statuses': catalog.STATUS_LABEL,
                'owners': catalog.registered_owners(conn)}


@router.get('/catalog/filters')
def filters(request: Request, response: Response):
    out = public_cache.cached(('filters', *_version()), _filters)
    public_cache.allow_cdn(request, response, SESSION_COOKIE)
    return out


# Menor que o padrão: a página do jogo mostra "disponível/em uso" e a CDN ainda soma os segundos dela.
DETAIL_CACHE_SECONDS = 5


@router.get('/catalog/games/{slug}')
def game_detail(slug: str, request: Request, response: Response, date: date | None = None,
                part: str = Query('', pattern='^(public)?$'), p: Principal | None = Depends(optional_user)):
    # Só visitante sem login e sem data usa cache: a resposta não leva nada de usuário. 404 e erros não entram.
    if p or date:
        return _game_detail(slug, date, p)
    out = public_cache.cached(('detail', slug, *_version()), lambda: _game_detail(slug, None, None),
                              bucket='detail', max_ttl=DETAIL_CACHE_SECONDS)
    # Na CDN só com URL própria (`part=public`): ela entrega a cópia também a quem está logado, então a URL
    # que o site usa para quem tem conta não pode ser guardada. Um backend antigo ignora o parâmetro.
    if part == 'public':
        public_cache.allow_cdn(request, response, SESSION_COOKIE)
    # O relógio da tela se acerta por este campo, então a cópia em memória recebe a hora do pedido. Na CDN
    # (`part=public`) o corpo inteiro fica guardado: o visitante pode ver essa hora até uns 15 s atrasada.
    return {**out, 'availability': {**out['availability'], 'server_time': timeutil.now().isoformat()}}


_STREAM_SQL = """select provider, channel_name, external_url, status from streaming_channels
               where status<>'disabled' and (game_id=%s or console_id in
               (select console_id from console_game_assignments where game_id=%s and status='active'
                and starts_at <= %s and ends_at > %s)) order by (status='live') desc limit 1"""
_POLICY_SQL = "select title, body, version from policy_documents where kind='cancellation' and is_current"


def _detail_side_reads(conn, g: dict, p: Principal | None, *, ratings_enabled: bool, want_stream: bool):
    """Card 590: leituras independentes do detalhe do jogo numa única ida (pipeline) quando em conexão real."""
    n = timeutil.now()
    if not (isinstance(conn, psycopg.Connection) and psycopg.Pipeline.is_supported()):
        # Sem pipeline, uma leitura por vez pelas funções dos serviços (mesmas consultas do ramo abaixo).
        ratings_map = catalog.ratings_by_game_owner(conn, [g['id']]) if ratings_enabled else {}
        offer_key = game_offerings.offer_cache_key(conn, g['id'])
        ch = one(conn, _STREAM_SQL, (g['id'], g['id'], n, n)) if want_stream else None
        is_fav = bool(p and one(conn, 'select 1 from favorites where user_id=%s and game_id=%s', (p.user_id, g['id'])))
        cp = one(conn, _POLICY_SQL)
        accepted = bool(p and legal.cancellation_accepted(conn, p.user_id))
        return ratings_map, offer_key, ch, is_fav, cp, accepted

    specs: list[tuple[str, str, object]] = []
    if ratings_enabled:
        specs.append(('ratings', *catalog.ratings_query([g['id']])))
    specs.append(('offer_key', *game_offerings.offer_keys_query([g['id']])))
    if want_stream:
        specs.append(('stream', _STREAM_SQL, (g['id'], g['id'], n, n)))
    specs.append(('policy', _POLICY_SQL, None))
    if p:
        specs.append(('user_flags',
            """select exists (select 1 from favorites where user_id=%s and game_id=%s) as is_favorite,
                      exists (""" + legal.CANCELLATION_ACCEPTED_SQL + """) as accepted""",
            (p.user_id, g['id'], p.user_id)))
    results = dict(zip((name for name, _, _ in specs),
                       _pipeline_fetchall(conn, [(sql, params) for _, sql, params in specs])))
    ratings_map = catalog.ratings_map(results.get('ratings', ()))
    offer_key = game_offerings.offer_keys([g['id']], results['offer_key'])[str(g['id'])]
    ch = results['stream'][0] if results.get('stream') else None
    cp = results['policy'][0] if results.get('policy') else None
    uflags = results['user_flags'][0] if results.get('user_flags') else None
    return ratings_map, offer_key, ch, bool(uflags and uflags['is_favorite']), cp, bool(uflags and uflags['accepted'])


def _game_detail(slug: str, date: date | None, p: Principal | None) -> dict:
    with tx() as conn, settings_snapshot():
        g = one(conn, f"select * from games where slug=%s and deleted_at is null and status='published' and {catalog.PLATFORM_ON} and {catalog.visible_sql()}",
                (slug, disabled_platforms(conn)))
        if not g:
            raise not_found('Jogo não encontrado.')
        st = get_settings(conn)
        ratings_enabled = bool(st.get('catalog_ratings_enabled', True))
        streams_on = bool(st.get('public_streams_enabled', True))
        want_stream = bool(g['stream_rights_allowed'] and streams_on)
        ratings_map, offer_key, ch, is_fav, cp, accepted = _detail_side_reads(
            conn, g, p, ratings_enabled=ratings_enabled, want_stream=want_stream)
        # Card 588 / Card 590: card e disponibilidade por console compartilham o mesmo lote do pedido, sem
        # repetir consultas por console nem por pacote. Cotação e reserva continuam consultando e travando na hora.
        batch = LiveBatch(conn, [g], include_detail=True)
        labels = batch.lazy_labels() if isinstance(conn, psycopg.Connection) else None
        out = catalog.card(conn, g, ratings_map=ratings_map, ratings_enabled=ratings_enabled, offer_key=offer_key,
                           labels=labels, batch=batch)
        # Card em cache não carregou nada no lote: o caminho jogo a jogo faz menos consultas. Os consoles vêm
        # do lote nos dois casos, para a disponibilidade abaixo não consultá-los de novo.
        offers = (batch.offers(g, batch.consoles(g['id'])) if batch.used
                  else scheduling.offered_minutes(conn, g, batch.consoles(g['id']) if labels is not None else None))
        out['availability'] = scheduling.availability_summary(conn, g, offers=offers, viewer_id=p.user_id if p else None,
                                                              target_date=date, offer_key=offer_key, batch=batch)
        out['is_favorite'] = is_fav
        if cp:
            body = cp['body']
            rendered = legal.render(conn, body) if '{retencao_ia_dias}' in body else legal.render_from_settings(st, body)
            cp = {**cp, 'body': rendered}
    out.update({'description': g['description'], 'age_rating': g['age_rating'], 'requirements': g['requirements'],
                'trailer_url': g['trailer_url'] if g['trailer_licensed'] or not st.get('game_image_rights_enabled') else None,
                'min_minutes': g['min_minutes'], 'max_minutes': g['max_minutes'],
                'commercially_licensed': g['commercial_license_status'] == 'authorized' or not st.get('game_image_rights_enabled')})
    out['packages'] = [{'minutes': x['minutes'], 'price_cents': x['price_cents'], 'promotion': x['promo']} for x in offers]
    out['rate_cents_per_minute'] = st['booking_rate_cents_per_minute']
    out['public_stream'] = jsonable(ch) if ch and want_stream else None
    out['cancellation_policy'] = jsonable(cp)
    out['cancellation_accepted'] = accepted
    return out


@router.get('/catalog/games/{slug}/quote')
def quote(slug: str, minutes: int = Query(ge=1, le=scheduling.MAX_RESERVATION_MINUTES), mode: str = 'queue', start_at: str | None = None, duration_limit: bool = False, date: date | None = None):
    """Cotação servidor: início estimado/confirmável e preço para o pacote escolhido."""
    with tx() as conn, settings_snapshot():  # só leitura: os parâmetros vêm uma vez por pedido
        g = one(conn, f"select * from games where slug=%s and deleted_at is null and status='published' and {catalog.PLATFORM_ON} and {catalog.visible_sql()}",
                (slug, disabled_platforms(conn)))
        if not g:
            raise not_found('Jogo não encontrado.')
        try:
            s = datetime.fromisoformat(start_at) if start_at else None
        except ValueError:
            return {'available': False, 'message': 'Informe data e hora válidas.', 'timezone': str(timeutil.TZ)}
        if mode not in ('queue', 'scheduled') or (mode == 'scheduled' and (not s or not s.tzinfo or s.second or s.microsecond)):
            return {'available': False, 'message': 'Selecione um modo e um horário de início válidos.', 'timezone': str(timeutil.TZ)}
        flags = get_settings(conn)
        if flags['sales_paused'] or not flags[f'{mode}_mode_enabled']:
            return {'available': False, 'message': 'Reservas neste modo estão temporariamente indisponíveis.', 'timezone': str(timeutil.TZ)}
        if duration_limit and mode == 'scheduled':
            # A duração é contínua até a primeira reserva, bloqueio ou fechamento (cálculo direto: era lento).
            maximum = scheduling.max_scheduled_minutes(conn, g['id'], s)
            result = {'start_at': start_at, 'max_minutes': maximum, 'timezone': str(timeutil.TZ)}
            if maximum < scheduling.MINIMUM_BOOKING_MINUTES:
                result['message'] = scheduling.explain_unavailable(conn, g['id'], scheduling.MINIMUM_BOOKING_MINUTES, mode, s)
            return result
        scheduling.validate_booking_minutes(minutes)
        slots = scheduling.find_slots(conn, g['id'], minutes, mode, s, target_date=date, daily=(mode == 'queue'))
        if not slots:
            return {'available': False, 'message': scheduling.explain_unavailable(conn, g['id'], minutes, mode, s, target_date=date, daily=(mode == 'queue')), 'timezone': str(timeutil.TZ)}
        for sl in slots:
            plat = one(conn, 'select platform_id from consoles where id=%s', (sl.console_id,))['platform_id']
            pkg = scheduling.resolve_package(conn, g, sl.console_id, plat, minutes, sl.start)
            if pkg:
                break
        else:
            return {'available': False, 'message': 'Duração indisponível para este horário.', 'timezone': str(timeutil.TZ)}
        return {'available': True, 'console_name': sl.console_name, 'starts_at': sl.start.isoformat(), 'ends_at': sl.end.isoformat(),
                'window_ends_at': sl.window_end.isoformat(), 'price_cents': pkg['price_cents'], 'mode': mode,
                'timezone': str(timeutil.TZ),
                'estimate_notice': 'Início estimado: no modo fila, o horário pode ser antecipado ou ajustado conforme as sessões anteriores, com aviso por notificação. Se não puder jogar no novo horário, solicite cancelamento em Sessões ou fale com o Suporte.'
                if mode == 'queue' else 'Horário fixo reservado após a confirmação do pagamento.'}


@router.get('/queues/console/{console_id}')
def console_queue(console_id: UUID, p: Principal | None = Depends(optional_user)):
    with tx() as conn:
        c = one(conn, 'select id, name from consoles where id=%s and is_published', (console_id,))
        if not c:
            raise not_found()
        return {'console': c['name'], 'server_time': timeutil.now().isoformat(),
                'queue': scheduling.public_queue(conn, c['id'], p.user_id if p else None)}


@router.get('/policies/{kind}')
def policy(kind: str):
    if kind == 'owner_terms':     # card 667: só pelas rotas de quem tem o papel
        raise not_found('Política não encontrada.')
    with tx() as conn:
        if kind == streamer_terms.KIND:
            streamer_terms.promote(conn)
        d = one(conn, 'select id, kind, version, title, body, published_at, requires_legal_review from policy_documents where kind=%s and is_current', (kind,))
        if d and kind == streamer_terms.KIND:
            d['body'] = streamer_terms.render(conn, d)
        elif d:
            d['body'] = legal.render(conn, d['body'])
        if d:   # card 655: a tela de aceite devolve este hash para provar o que mostrou
            d['text_hash'] = legal.document_hash(d['id'], d['version'], d['title'], d['body'])
    if not d:
        raise not_found('Política não encontrada.')
    return jsonable(d)


HISTORY_KINDS = ('terms', 'privacy', 'cancellation')     # card 667: os termos de papel não têm histórico público


def _history(conn, kind: str) -> list[dict]:
    """Card 655: versões oficiais que já valeram, da mais nova para a mais antiga, com o período de cada uma."""
    if kind == streamer_terms.KIND:
        streamer_terms.promote(conn)
    # to_jsonb: antes da migração 152 as colunas não existem e só a vigente aparece.
    rows = all_(conn, """select d.id, d.kind, d.version, d.title, d.body, d.published_at, d.is_current,
            to_jsonb(d)->>'change_summary' change_summary, to_jsonb(d)->>'archived_body' archived_body
        from policy_documents d
        where d.kind=%s and d.published_at is not null and d.scheduled_for is null and d.superseded_at is null
          and d.version not like 'MEL-0015-%%'
        order by d.is_current desc, d.published_at desc""", (kind,))
    until = None
    for row in rows:
        row['valid_until'], until = until, row['published_at']
    return [row for row in rows if row['is_current'] or row['archived_body'] is not None]


def _public_history(kind: str) -> None:
    if kind not in HISTORY_KINDS:
        raise not_found('Política não encontrada.')


def _changes(summary: str | None) -> list[str]:
    return [line.strip().lstrip('-•').strip() for line in (summary or '').splitlines() if line.strip()]


@router.get('/policies/{kind}/versions')
def policy_versions(kind: str):
    _public_history(kind)
    with tx() as conn:
        rows = _history(conn, kind)
    return jsonable([{'version': r['version'], 'title': r['title'], 'valid_from': r['published_at'],
                      'valid_until': r['valid_until'], 'is_current': r['is_current'],
                      'changes': _changes(r['change_summary'])} for r in rows])


@router.get('/policies/{kind}/versions/{version}')
def policy_version(kind: str, version: str):
    _public_history(kind)
    with tx() as conn:
        row = next((r for r in _history(conn, kind) if r['version'] == version), None)
        if not row:
            raise not_found('Versão não encontrada.')
        if row['is_current']:   # a vigente é a mesma da página do documento
            body = streamer_terms.render(conn, row) if kind == streamer_terms.KIND else legal.render(conn, row['body'])
        else:
            body = row['archived_body']
    return jsonable({'version': row['version'], 'title': row['title'], 'body': legal.redact_cpf(body),
                     'valid_from': row['published_at'], 'valid_until': row['valid_until'], 'is_current': row['is_current']})


# Card 667: termos de papel, só para a própria pessoa logada que tem o papel. Leitura não depende de aceite.
def _role_terms(conn, role: str, p: Principal) -> dict:
    """Vigente e aceites da própria pessoa; 403 para quem não tem o papel."""
    if p.is_staff or not (streamer_link.linked(conn, p.user_id) if role == 'streamer' else 'owner' in p.roles):
        raise forbidden('Este termo é só para quem participa do programa com este papel.', code='role_terms_forbidden')
    if role == 'streamer':
        kind, context, current = streamer_terms.KIND, streamer_link.TERMS_CONTEXT, streamer_link.current_terms(conn)
    else:
        kind, context, current = 'owner_terms', 'owner_enrollment', owners.current_terms(conn)
    periods = {r['id']: r for r in _history(conn, kind)}
    accepted = all_(conn, """select d.id, d.version, d.title, d.published_at, a.accepted_at,
            coalesce(a.details->>'body', to_jsonb(d)->>'archived_body') body,
            to_jsonb(d)->>'change_summary' change_summary
        from policy_acceptances a join policy_documents d on d.id=a.policy_id
        where a.user_id=%s and a.context=%s and d.kind=%s
        order by d.published_at desc""", (p.user_id, context, kind))
    doc = one(conn, "select to_jsonb(d)->>'change_summary' change_summary from policy_documents d where id=%s",
              (current['id'],))
    old = [{**r, 'valid_from': r['published_at'], 'valid_until': periods.get(r['id'], {}).get('valid_until'),
            'changes': _changes(r['change_summary']), 'has_text': bool(r['body'])}
           for r in accepted if r['id'] != current['id']]
    return {'current': {'version': current['version'], 'title': current['title'],
                        'body': legal.redact_cpf(current['body']), 'valid_from': current['published_at'],
                        'valid_until': None, 'is_current': True, 'changes': _changes(doc['change_summary']),
                        'accepted_at': next((r['accepted_at'] for r in accepted if r['id'] == current['id']), None)},
            'old': old}


_OLD_FIELDS = ('version', 'valid_from', 'valid_until', 'accepted_at', 'changes')


@router.get('/role-terms/{role}')
def role_terms(role: Literal['owner', 'streamer'], p: Principal = Depends(verified_user)):
    with tx() as conn:
        data = _role_terms(conn, role, p)
    return jsonable({**data['current'],
                     'history': [{k: r[k] for k in (*_OLD_FIELDS, 'has_text')} for r in data['old']]})


@router.get('/role-terms/{role}/versions/{version}')
def role_terms_version(role: Literal['owner', 'streamer'], version: str, p: Principal = Depends(verified_user)):
    with tx() as conn:
        data = _role_terms(conn, role, p)
    if version == data['current']['version']:
        return jsonable(data['current'])
    row = next((r for r in data['old'] if r['version'] == version and r['has_text']), None)
    if not row:
        raise not_found('Versão não encontrada.')
    return jsonable({**{k: row[k] for k in _OLD_FIELDS}, 'title': row['title'],
                     'body': legal.redact_cpf(row['body']), 'is_current': False})
