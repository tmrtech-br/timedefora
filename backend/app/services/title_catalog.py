"""Catálogo local PS4/PS5. Credenciais somente em memória; transporte injetável."""
import csv
import hashlib
import json
import logging
import os
import re
import time
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SYNC_LOCK = 96_2026
SOURCES = {'igdb', 'rawg', 'import'}
METADATA_TIMEOUT = 8
METADATA_CACHE_TTL = 300.0
METADATA_CACHE_MAX = 256
_YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{6,32}$')
_IGDB_IMAGE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{2,64}$')
_IGDB_IMAGE_PATH_RE = re.compile(r'^/igdb/image/upload/[A-Za-z0-9_./-]+$')
_IGDB_SLUG_RE = re.compile(r'^[a-z0-9-]+$')
_TITLE_CODE_RE = re.compile(r'^((?:PPSA|CUSA|PCJS|PLJS|PLAS|PCAS|ELJM|ELAS)[0-9]{5})(?:_[0-9]{2})?$')
_STORE_IMAGE_HOSTS = frozenset({
    'image.api.playstation.com',
    'apollo2.dl.playstation.net',
    'store.playstation.com',
    'gmedia.playstation.com',
})
_STORE_IMAGE_PATH_RE = re.compile(r'^/[A-Za-z0-9_./%+-]+$')
CODE_LOOKUP_TIMEOUT = 2
CODE_LOOKUP_TTL = 1800.0
CODE_NEGATIVE_TTL = 1800.0
CODE_CACHE_MAX = 512
CODE_BACKGROUND_WORKERS = 2
CODE_BACKGROUND_MAX = 16
TRANSLATE_TIMEOUT = 3.0
DESCRIPTION_FALLBACK_NOTICE = (
    'Não foi possível traduzir a descrição automaticamente. '
    'O texto original em inglês foi mantido e pode ser editado abaixo.'
)
_PT_DIACRITIC_RE = re.compile(r'[ãõçáéíóúâêôà]', re.IGNORECASE)
_PT_WORD_RE = re.compile(
    r'\b(em|um|uma|para|com|dos|das|pelos|pelas|entre|sobre|atrav[eé]s|mundo|jogo|'
    r'hist[oó]ria|aventura|a[cç][aã]o|voc[eê]|seu|sua|seus|suas|enfrentam|criado|'
    r'antes|depois|quando|onde|como|dos|das|nos|nas|pelo|pela)\b',
    re.IGNORECASE,
)
_EN_WORD_RE = re.compile(
    r'\b(the|and|with|from|into|that|this|your|you|will|an|of|in|to|is|are|for|'
    r'on|as|by|at|who|which|where|their|has|have|was|were|be|can|all|new|world|'
    r'game|story|play|players)\b',
    re.IGNORECASE,
)
# A mesma integração Sony já utilizada; prioridade ao português do Brasil.
SONY_STORE_LOCALES = (('BR', 'pt'), ('US', 'en'), ('GB', 'en'), ('JP', 'ja'),
                      ('PT', 'pt'), ('ES', 'es'), ('DE', 'de'), ('HK', 'en'))
log = logging.getLogger(__name__)
_CLASSIND_RATING_INT = {28: 'L', 29: '10', 30: '12', 31: '14', 32: '16', 33: '18'}
_CLASSIND_RATING_STR = {
    'L': 'L', 'LIVRE': 'L', 'CLASS_IND_L': 'L',
    '10': '10', 'CLASS_IND_TEN': '10',
    '12': '12', 'CLASS_IND_TWELVE': '12',
    '14': '14', 'CLASS_IND_FOURTEEN': '14',
    '16': '16', 'CLASS_IND_SIXTEEN': '16',
    '18': '18', 'CLASS_IND_EIGHTEEN': '18',
}
IGDB_METADATA_FIELDS = (
    'id,name,slug,summary,storyline,platforms,genres.name,'
    'cover.image_id,cover.url,'
    'artworks.image_id,artworks.url,artworks.width,artworks.height,'
    'screenshots.image_id,screenshots.url,screenshots.width,screenshots.height,'
    'videos.video_id,videos.name,'
    'age_ratings.category,age_ratings.rating,age_ratings.organization,age_ratings.rating_category.rating,'
    'release_dates.date,release_dates.date_format,release_dates.category,release_dates.platform,release_dates.region,release_dates.y,release_dates.m'
)


def fold(text: str) -> str:
    base = unicodedata.normalize('NFKD', text or '')
    return ''.join(c for c in base if not unicodedata.combining(c)).casefold().strip()


def suggest(names: list[str], q: str, limit: int, offset: int) -> dict:
    """Filtro existente do cadastro: nomes únicos e prefixo antes de trecho."""
    needle = fold(q)
    seen: dict[str, str] = {}
    for name in names:
        clean = ' '.join((name or '').split())
        key = fold(clean)
        if clean and key not in seen and (not needle or needle in key):
            seen[key] = clean
    ordered = sorted(seen.items(), key=lambda kv: (not kv[0].startswith(needle), kv[0]))
    return {'titles': [name for _, name in ordered[offset:offset + limit]],
            'total': len(ordered), 'has_more': offset + limit < len(ordered)}


def combined_suggestions(system_names, q, limit, offset, search):
    system = suggest(system_names, q, len(system_names), 0)
    local = system['titles'][offset:offset + limit]
    catalog = search(q, limit - len(local), max(0, offset - system['total']),
                     [fold(name) for name in system['titles']])
    total = system['total'] + catalog['total']
    return {'titles': local + catalog['titles'], 'total': total, 'has_more': offset + limit < total,
            'system_total': system['total']}


class CatalogError(Exception):
    """Somente códigos estáticos podem sair da fronteira da integração."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_call(method, url, headers, data, *, timeout=30):
    # urllib não registra URLs/headers/corpos, diferentemente do logger INFO do httpx.
    try:
        with build_opener(_NoRedirect()).open(Request(url, data=data, headers=headers, method=method), timeout=timeout) as response:
            return response.status, json.load(response), dict(response.headers)
    except HTTPError as exc:
        # Não ler nem propagar corpo/URL: podem conter tokens e credenciais.
        status, response_headers = exc.code, dict(exc.headers)
        exc.close()
        return status, {}, response_headers


def _request(method, url, headers, data):
    return _http_call(method, url, headers, data, timeout=30)


_DEFAULT_REQUEST = _request


class _Client:
    interval = 1.0

    def __init__(self, *, request=None, sleep=time.sleep, clock=time.monotonic):
        self._request = request or _request
        self._sleep, self._clock = sleep, clock
        self._last = None

    def _call(self, method, url, headers=None, data=None):
        for attempt in range(4):
            if self._last is not None:
                self._sleep(max(0, self.interval - (self._clock() - self._last)))
            try:
                status, body, response_headers = self._request(method, url, headers or {}, data)
            except Exception:
                status, body, response_headers = 503, {}, {}
            self._last = self._clock()
            if 200 <= status < 300:
                return body
            if status not in (429, 500, 502, 503, 504):
                raise CatalogError('external_rejected')
            if attempt == 3:
                break
            retry = next((v for k, v in response_headers.items() if k.lower() == 'retry-after'), '0')
            try:
                delay = float(retry)
            except (TypeError, ValueError):
                try:
                    delay = (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    delay = 0
            # Um Retry-After longo encerra a tentativa em vez de desrespeitar a quota.
            if delay > 60:
                raise CatalogError('external_rate_limited')
            self._sleep(max(2 ** attempt, delay))
        raise CatalogError('external_unavailable')


class IgdbClient(_Client):
    source = 'igdb'
    interval = 0.26  # IGDB: no máximo quatro requisições por segundo.

    def pages(self):
        client_id, secret = os.getenv('IGDB_CLIENT_ID', ''), os.getenv('IGDB_CLIENT_SECRET', '')
        if not client_id or not secret:
            raise CatalogError('credentials_missing')
        token, expires_at, offset = '', 0, 0
        while True:
            if self._clock() >= expires_at:
                auth = self._call('POST', 'https://id.twitch.tv/oauth2/token',
                                  {'Content-Type': 'application/x-www-form-urlencoded'},
                                  urlencode({'client_id': client_id, 'client_secret': secret,
                                             'grant_type': 'client_credentials'}).encode())
                token = auth['access_token']
                expires_at = self._clock() + max(1, int(auth['expires_in']) - 60)
            body = self._call('POST', 'https://api.igdb.com/v4/games',
                              {'Client-ID': client_id, 'Authorization': f'Bearer {token}', 'Content-Type': 'text/plain'},
                              ('fields id,name,platforms; where platforms = (48,167); sort id asc; '
                               f'limit 500; offset {offset};').encode())
            if not isinstance(body, list):
                raise CatalogError('external_invalid_response')
            if body:
                yield [{'id': r['id'], 'name': r['name'],
                        'platforms': [label for pid, label in ((48, 'PS4'), (167, 'PS5'))
                                      if pid in r.get('platforms', [])]} for r in body]
            if len(body) < 500:
                break
            offset += 500


class RawgClient(_Client):
    source = 'rawg'

    def pages(self):
        key = os.getenv('RAWG_API_KEY', '')
        if not key:
            raise CatalogError('credentials_missing')
        page = 1
        while True:
            # Reconstruir a URL evita encaminhar a chave para um next host externo.
            query = urlencode({'key': key, 'platforms': '18,187', 'page_size': 40, 'page': page, 'ordering': 'id'})
            body = self._call('GET', f'https://api.rawg.io/api/games?{query}')
            rows = body['results']
            if not isinstance(rows, list) or (body.get('next') and not rows):
                raise CatalogError('external_invalid_response')
            if rows:
                yield [{'id': r['id'], 'name': r['name'],
                        'platforms': [label for pid, label in ((18, 'PS4'), (187, 'PS5'))
                                      if pid in [p['platform']['id'] for p in r.get('platforms', [])]]} for r in rows]
            if not body.get('next'):
                break
            page += 1


def _normalize(row, source):
    name = ' '.join(row['name'].split())
    platforms = sorted(set(row.get('platforms', [])))
    if not fold(name) or len(name) > 500 or not set(platforms) <= {'PS4', 'PS5'}:
        raise CatalogError('invalid_title')
    if source != 'import' and not platforms:
        raise CatalogError('invalid_platforms')
    if isinstance(row['id'], bool) or not isinstance(row['id'], (int, str)):
        raise CatalogError('invalid_external_id')
    external_id = str(row['id']).strip()
    if not external_id or len(external_id) > 200:
        raise CatalogError('invalid_external_id')
    return {'external_id': external_id, 'name': name, 'name_folded': fold(name), 'platforms': platforms}


class PostgresStore:
    def __init__(self, actor_id=None):
        self.actor_id = actor_id

    def write(self, source, batch):
        from ..core.db import tx
        # Uma transação por página: falha posterior preserva páginas já confirmadas.
        unique = {row['external_id']: row for row in batch}
        if not unique:
            return 0, 0
        values = list(unique.values())
        with tx(self.actor_id) as conn:
            result = conn.execute('''
                insert into game_title_catalog(source,external_id,name,name_folded,platforms)
                select %s, external_id, name, name_folded, platforms
                from jsonb_to_recordset(%s::jsonb)
                  as r(external_id text,name text,name_folded text,platforms text[])
                on conflict(source,external_id) do update set name=excluded.name,
                  name_folded=excluded.name_folded, platforms=excluded.platforms, updated_at=now()
                where (game_title_catalog.name,game_title_catalog.name_folded,game_title_catalog.platforms)
                  is distinct from (excluded.name,excluded.name_folded,excluded.platforms)
                returning (xmax=0) inserted''', (source, json.dumps(values))).fetchall()
        inserted = sum(bool(row['inserted']) for row in result)
        return inserted, len(result) - inserted

    def audit(self, summary):
        from ..core.db import tx, audit_event
        with tx(self.actor_id) as conn:
            audit_event(conn, 'game.title_catalog_sync', 'game_title_catalog', details=summary)


@contextmanager
def _sync_lock():
    from ..core.db import get_pool
    # Lock de sessão, independente das transações curtas de cada lote.
    with get_pool().connection() as conn:
        acquired = conn.execute('select pg_try_advisory_lock(%s) locked', (SYNC_LOCK,)).fetchone()['locked']
        try:
            yield acquired
        finally:
            if acquired:
                conn.execute('select pg_advisory_unlock(%s)', (SYNC_LOCK,))


def sync_catalog(*, client=None, store=None, actor_id=None, weekly=False):
    source = getattr(client, 'source', None) or os.getenv('TITLE_CATALOG_SOURCE', 'igdb').strip().lower()
    summary = {'source': source if source in SOURCES else 'invalid', 'read': 0, 'inserted': 0, 'updated': 0, 'error': None}
    if store is None:
        try:
            with _sync_lock() as acquired:
                if not acquired:
                    return {**summary, 'error': 'sync_in_progress'}
                if weekly:
                    from ..core.db import tx, one
                    with tx() as conn:
                        recent = one(conn, """select 1 from audit_logs where action='game.title_catalog_sync'
                            and details->>'source'=%s
                            and occurred_at > now() - interval '7 days' limit 1""", (source,))
                    if recent:
                        return {**summary, 'skipped': True}
                return sync_catalog(client=client, store=PostgresStore(actor_id), actor_id=actor_id)
        except Exception:
            return {**summary, 'error': 'storage_unavailable'}
    try:
        if client is None:
            if source not in ('igdb', 'rawg'):
                raise CatalogError('invalid_source')
            client = {'igdb': IgdbClient, 'rawg': RawgClient}[source]()
        if source not in SOURCES:
            raise CatalogError('invalid_source')
        for page in client.pages():
            summary['read'] += len(page)
            batch = [_normalize(row, source) for row in page]
            inserted, updated = store.write(source, batch)
            summary['inserted'] += inserted
            summary['updated'] += updated
    except CatalogError as exc:
        summary['error'] = str(exc) if str(exc) in {
            'credentials_missing', 'external_unavailable', 'external_rejected', 'external_rate_limited',
            'external_invalid_response', 'invalid_title', 'invalid_platforms', 'invalid_external_id', 'invalid_source',
        } else 'sync_failed'
    except Exception:
        summary['error'] = 'sync_failed'
    try:
        store.audit(summary)
    except Exception:
        summary['error'] = summary['error'] or 'storage_unavailable'
    return summary


def import_titles(stream, format, *, store=None, actor_id=None):
    """CSV com cabeçalho name ou JSON de strings/objetos {name}; sem chamadas externas."""
    class ImportClient:
        source = 'import'

        def pages(self):
            if format == 'csv':
                rows = csv.DictReader(stream)
            elif format == 'json':
                rows = json.load(stream)
                if not isinstance(rows, list):
                    raise CatalogError('invalid_title')
            else:
                raise CatalogError('invalid_title')
            batch = []
            for row in rows:
                name = ' '.join((row if isinstance(row, str) else row['name']).split())
                if not name:
                    continue
                batch.append({'id': hashlib.sha256(fold(name).encode()).hexdigest(), 'name': name, 'platforms': []})
                if len(batch) == 500:
                    yield batch
                    batch = []
            if batch:
                yield batch
    return sync_catalog(client=ImportClient(), store=store, actor_id=actor_id)


def _like(text):
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def search_catalog(conn, q, limit, offset, exclude=()):
    """Busca local paginada, com contagem total e nomes únicos entre as fontes."""
    from ..core.db import all_, one
    needle = _like(fold(q))
    params = ('%' + needle + '%', list(exclude))
    selection = '''from game_title_catalog where name_folded ilike %s
                   and not (name_folded = any(%s::text[]))'''
    total = one(conn, 'select count(distinct name_folded) total ' + selection, params)['total']
    rows = all_(conn, '''select name from (
        select distinct on(name_folded) name,name_folded,source,external_id ''' + selection + '''
        order by name_folded,source,external_id) unique_names
        order by case when name_folded like %s then 0 else 1 end, name_folded
        limit %s offset %s''', (*params, needle + '%', limit, offset))
    return {'titles': [row['name'] for row in rows], 'total': total, 'has_more': offset + limit < total}


def weekly_sync():
    if os.getenv('TITLE_CATALOG_WEEKLY_ENABLED', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
        return {'skipped': True}
    return sync_catalog(weekly=True)


_weekly_guard = threading.Lock()
_weekly_next_check = 0.0


def schedule_weekly_sync():
    """O worker de reservas nunca aguarda a rede do fornecedor do catálogo."""
    global _weekly_next_check
    if os.getenv('TITLE_CATALOG_WEEKLY_ENABLED', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
        return {'skipped': True}
    with _weekly_guard:
        if time.monotonic() < _weekly_next_check:
            return {'skipped': True}
        _weekly_next_check = time.monotonic() + 3600
        # O lock PostgreSQL impede concorrência entre este job e o botão/admin/instâncias.
        threading.Thread(target=weekly_sync, name='title-catalog-sync', daemon=True).start()
    return {'scheduled': True}


_token_lock = threading.Lock()
_token_refresh_lock = threading.Lock()
_token_cache: dict[str, object] = {'key': '', 'token': '', 'expires_at': 0.0}
_metadata_lock = threading.Lock()
_metadata_cache: dict[tuple, tuple[float, dict | None]] = {}
_inflight_lock = threading.Lock()
_inflight_lookups: dict[tuple, dict] = {}
_igdb_concurrency = threading.BoundedSemaphore(4)
_rate_limit_lock = threading.Lock()
_rate_limit_until = 0.0
_code_lock = threading.Lock()
_code_cache: dict[str, tuple[float, dict | None]] = {}
_code_inflight_lock = threading.Lock()
_code_inflight: dict[str, dict] = {}
_code_background_lock = threading.Lock()
_code_background: dict[str, object] = {}
_code_executor = ThreadPoolExecutor(max_workers=CODE_BACKGROUND_WORKERS, thread_name_prefix='nomes-sony')
_SEARCH_STOPWORDS = {
    'the', 'a', 'an', 'of', 'and', 'or', 'in', 'on', 'at', 'to', 'for',
    'de', 'da', 'do', 'das', 'dos', 'e', 'o', 'os', 'as', 'em', 'na', 'no', 'nas', 'nos',
}


def clear_metadata_cache() -> None:
    """Limpa cache curto de metadados, token OAuth, cache de códigos e cooldown 429 em memória (útil em testes)."""
    global _rate_limit_until
    with _token_lock:
        _token_cache.update({'key': '', 'token': '', 'expires_at': 0.0})
    with _metadata_lock:
        _metadata_cache.clear()
    with _inflight_lock:
        _inflight_lookups.clear()
    with _code_lock:
        _code_cache.clear()
    with _code_inflight_lock:
        _code_inflight.clear()
    with _rate_limit_lock:
        _rate_limit_until = 0.0


def slugify_title(title: str, fallback: str = 'jogo') -> str:
    base = re.sub(r'-{2,}', '-', re.sub(r'[^a-z0-9]+', '-', fold(title))).strip('-')[:80].strip('-')
    if len(base) >= 2:
        return base
    alt = re.sub(r'-{2,}', '-', re.sub(r'[^a-z0-9]+', '-', fold(fallback))).strip('-')[:80].strip('-')
    return alt if len(alt) >= 2 else 'jogo'


def unique_game_slug(conn, title: str, fallback: str = 'jogo') -> str:
    from ..core.db import all_
    base = slugify_title(title, fallback=fallback)
    rows = all_(conn, 'select slug from games where slug = %s or slug like %s', (base, _like(base) + '-%'))
    taken = {row['slug'] for row in rows}
    if base not in taken:
        return base
    for n in range(2, 10_000):
        suffix = f'-{n}'
        candidate = f"{base[:80 - len(suffix)].rstrip('-')}{suffix}"
        if len(candidate) >= 2 and candidate not in taken:
            return candidate
    return base


def _truncate_text(text: str, limit: int) -> str:
    clean = ' '.join((text or '').split())
    if not clean or len(clean) <= limit:
        return clean
    if limit <= 1:
        return clean[:limit]
    cut = clean[:limit - 1]
    space = cut.rfind(' ')
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(' ,;:-') + '…'


def validate_igdb_image_url(url: str | None) -> str | None:
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if raw.startswith('//'):
        raw = 'https:' + raw
    if not raw or len(raw) > 500:
        return None
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme.lower() != 'https' or (parsed.hostname or '').lower() != 'images.igdb.com':
        return None
    if parsed.username or parsed.password or parsed.port or parsed.query or parsed.fragment:
        return None
    if not _IGDB_IMAGE_PATH_RE.fullmatch(parsed.path):
        return None
    if '//' in parsed.path or '..' in parsed.path.split('/'):
        return None
    return f'https://images.igdb.com{parsed.path}'


def validate_store_image_url(url: str | None) -> str | None:
    """Valida URL HTTPS de capa/banner proveniente da PlayStation Store oficial ou IGDB."""
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if raw.startswith('//'):
        raw = 'https:' + raw
    if not raw or len(raw) > 500 or re.search(r'[\x00-\x1f\x7f\s]', raw):
        return None
    igdb = validate_igdb_image_url(raw)
    if igdb:
        return igdb
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    host = (parsed.hostname or '').lower()
    if parsed.scheme.lower() != 'https' or host not in _STORE_IMAGE_HOSTS:
        return None
    if parsed.username or parsed.password or parsed.port or parsed.fragment:
        return None
    if not _STORE_IMAGE_PATH_RE.fullmatch(parsed.path):
        return None
    if '//' in parsed.path or '..' in parsed.path.split('/'):
        return None
    return f'https://{host}{parsed.path}'


def _build_igdb_image_url(obj, size: str) -> str | None:
    if not isinstance(obj, dict):
        return None
    image_id = obj.get('image_id')
    if isinstance(image_id, str) and _IGDB_IMAGE_ID_RE.fullmatch(image_id.strip()):
        return validate_igdb_image_url(f'https://images.igdb.com/igdb/image/upload/{size}/{image_id.strip()}.jpg')
    url = obj.get('url')
    if isinstance(url, str):
        normalized = url.strip()
        if '/t_thumb/' in normalized:
            normalized = normalized.replace('/t_thumb/', f'/{size}/', 1)
        return validate_igdb_image_url(normalized)
    return None


def _pick_banner_url(raw: dict) -> str | None:
    for field in ('artworks', 'screenshots'):
        items = raw.get(field)
        if not isinstance(items, list):
            continue
        candidates = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            url = _build_igdb_image_url(item, 't_1080p')
            if not url:
                continue
            w = item.get('width') if isinstance(item.get('width'), int) and not isinstance(item.get('width'), bool) else 0
            h = item.get('height') if isinstance(item.get('height'), int) and not isinstance(item.get('height'), bool) else 0
            landscape = 0 if (w > 0 and h > 0 and w >= h) else (1 if (w == 0 or h == 0) else 2)
            candidates.append((landscape, -(w * h), idx, url))
        if candidates:
            candidates.sort()
            return candidates[0][3]
    return None


def _pick_trailer_url(raw: dict) -> str | None:
    videos = raw.get('videos')
    if not isinstance(videos, list):
        return None
    candidates = []
    for idx, item in enumerate(videos):
        if not isinstance(item, dict):
            continue
        vid = item.get('video_id')
        if not isinstance(vid, str) or not _YOUTUBE_ID_RE.fullmatch(vid.strip()):
            continue
        title = fold(str(item.get('name') or ''))
        rank = 0 if 'trailer' in title else (1 if any(w in title for w in ('launch', 'announcement', 'teaser', 'gameplay')) else 2)
        url = f'https://www.youtube.com/watch?v={vid.strip()}'
        if len(url) <= 500:
            candidates.append((rank, idx, url))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]


def _extract_age_rating(raw: dict) -> str | None:
    ratings = raw.get('age_ratings')
    if not isinstance(ratings, list):
        return None
    for item in ratings:
        if not isinstance(item, dict):
            continue
        rating_cat = item.get('rating_category') if isinstance(item.get('rating_category'), dict) else {}
        org = item.get('organization') if item.get('organization') is not None else item.get('category')
        if org is None:
            org = rating_cat.get('organization')
        if org != 6:
            continue
        rc_val = rating_cat.get('rating')
        if isinstance(rc_val, str):
            mapped = _CLASSIND_RATING_STR.get(rc_val.strip().upper())
            if mapped:
                return mapped
        val = item.get('rating')
        if isinstance(val, int) and not isinstance(val, bool) and val in _CLASSIND_RATING_INT:
            return _CLASSIND_RATING_INT[val]
        if isinstance(val, str):
            mapped = _CLASSIND_RATING_STR.get(val.strip().upper())
            if mapped:
                return mapped
    return None


def _extract_release_date(raw: dict) -> str | None:
    """Prioriza PS5 (167) sobre PS4 (48) com precisão exata (date_format=0); prefere região Worldwide (8) e depois a data mais antiga."""
    dates = raw.get('release_dates')
    if not isinstance(dates, list):
        return None
    candidates = []
    for item in dates:
        if not isinstance(item, dict):
            continue
        plat = item.get('platform')
        if isinstance(plat, dict):
            plat = plat.get('id')
        if plat not in (167, 48):
            continue
        if 'date_format' in item or 'category' in item:
            fmt = item.get('date_format') if 'date_format' in item else item.get('category')
            if fmt != 0:
                continue
        ts = item.get('date')
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        try:
            dt = datetime.fromtimestamp(ts, tz=timezone.utc).date()
        except (OSError, OverflowError, ValueError):
            continue
        if not 1970 <= dt.year <= 2100:
            continue
        region = item.get('region')
        region_rank = 0 if region == 8 else 1
        candidates.append((0 if plat == 167 else 1, region_rank, dt))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2].isoformat()


_GENRE_TRANSLATIONS_RAW: dict[str, str] = {
    # 23 gêneros oficiais do IGDB v4
    'Adventure': 'Aventura',
    'Arcade': 'Arcade',
    'Card & Board Game': 'Cartas e Tabuleiro',
    'Fighting': 'Luta',
    "Hack and slash/Beat 'em up": 'Hack and Slash / Beat em up',
    'Indie': 'Indie',
    'MOBA': 'MOBA',
    'Music': 'Música',
    'Pinball': 'Pinball',
    'Platform': 'Plataforma',
    'Point-and-click': 'Apontar e Clicar',
    'Puzzle': 'Quebra-cabeça',
    'Quiz/Trivia': 'Quiz e Trivia',
    'Racing': 'Corrida',
    'Real Time Strategy (RTS)': 'Estratégia em Tempo Real (RTS)',
    'Role-playing (RPG)': 'RPG',
    'Shooter': 'Tiro',
    'Simulator': 'Simulação',
    'Sport': 'Esportes',
    'Strategy': 'Estratégia',
    'Tactical': 'Tático',
    'Turn-based strategy (TBS)': 'Estratégia por Turnos',
    'Visual Novel': 'Visual Novel',
    # Enums da Sony PlayStation Store (chihiro) e variações comuns em inglês
    'ACTION': 'Ação',
    'ACTION-ADVENTURE': 'Ação e Aventura',
    'ACTION_ADVENTURE': 'Ação e Aventura',
    'Action Adventure': 'Ação e Aventura',
    'ROLE_PLAYING_GAMES': 'RPG',
    'Role-Playing': 'RPG',
    'Role Playing': 'RPG',
    'Role-Playing Games': 'RPG',
    'First-Person Shooter': 'Tiro',
    'Third-Person Shooter': 'Tiro',
    'FIRST_PERSON_SHOOTER': 'Tiro',
    'THIRD_PERSON_SHOOTER': 'Tiro',
    'SPORTS': 'Esportes',
    'DRIVING/RACING': 'Corrida',
    'DRIVING_RACING': 'Corrida',
    'Driving': 'Corrida',
    'HORROR': 'Terror',
    'SURVIVAL': 'Sobrevivência',
    'SURVIVAL_HORROR': 'Terror de Sobrevivência',
    'Survival Horror': 'Terror de Sobrevivência',
    'SIMULATION': 'Simulação',
    'PLATFORMER': 'Plataforma',
    'FAMILY': 'Família',
    'MUSIC/RHYTHM': 'Música e Ritmo',
    'MUSIC_RHYTHM': 'Música e Ritmo',
    'Rhythm': 'Música e Ritmo',
    'PARTY': 'Festa',
    'CASUAL': 'Casual',
    'FITNESS': 'Fitness',
    'QUIZ': 'Quiz e Trivia',
    'Trivia': 'Quiz e Trivia',
    'EDUCATIONAL': 'Educativo',
    'BOARD_GAMES': 'Jogos de Tabuleiro',
    'Board Game': 'Jogos de Tabuleiro',
    'CARD_GAMES': 'Jogos de Cartas',
    'Card Game': 'Jogos de Cartas',
    'BRAIN_TRAINING': 'Treino Cerebral',
    'OPEN_WORLD': 'Mundo Aberto',
    'Open World': 'Mundo Aberto',
    'STEALTH': 'Furtividade',
    'SANDBOX': 'Sandbox',
    'BATTLE_ROYALE': 'Battle Royale',
    'Battle Royale': 'Battle Royale',
    'ADULT': 'Adulto',
    'UNIQUE': 'Único',
}


def _genre_lookup_key(text: str) -> str:
    normalized = fold(text).replace('’', "'").replace('‘', "'").replace('_', ' ')
    normalized = re.sub(r'\s*/\s*', '/', normalized)
    return ' '.join(normalized.split())


GENRE_TRANSLATIONS_PT_BR: dict[str, str] = {
    _genre_lookup_key(src): dst for src, dst in _GENRE_TRANSLATIONS_RAW.items()
}


def translate_genre_pt_br(name: str) -> str:
    """Traduz gênero conhecido (IGDB/Sony Store) para pt-BR; mantém o valor original se desconhecido."""
    clean = ' '.join(str(name or '').split())
    if not clean:
        return ''
    return GENRE_TRANSLATIONS_PT_BR.get(_genre_lookup_key(clean), clean)


def _extract_genres(raw: dict) -> list[str]:
    genres = raw.get('genres')
    if not isinstance(genres, list):
        return []
    seen = set()
    picked = []
    total_len = 0
    for item in genres:
        name = item.get('name') if isinstance(item, dict) else (item if isinstance(item, str) else '')
        translated = translate_genre_pt_br(name)
        key = fold(translated)
        if not translated or not key or key in seen:
            continue
        added_len = len(translated) + (2 if picked else 0)
        if total_len + added_len > 200:
            continue
        seen.add(key)
        picked.append(translated)
        total_len += added_len
    return picked


def _extract_platforms(raw: dict) -> list[str]:
    platforms = raw.get('platforms')
    if not isinstance(platforms, list):
        return []
    ids = set()
    for item in platforms:
        pid = item.get('id') if isinstance(item, dict) else item
        if isinstance(pid, int) and not isinstance(pid, bool):
            ids.add(pid)
    ordered = []
    if 167 in ids:
        ordered.append('PS5')
    if 48 in ids:
        ordered.append('PS4')
    return ordered


def _pick_description(raw: dict) -> tuple[str, str, bool]:
    pt_summary = ' '.join(str(raw.get('summary_pt_br') or '').split())
    pt_desc = ' '.join(str(raw.get('description_pt_br') or '').split())
    pt_storyline = ' '.join(str(raw.get('storyline_pt_br') or '').split())
    summary = pt_summary or ' '.join(str(raw.get('summary') or '').split())
    storyline = pt_storyline or ' '.join(str(raw.get('storyline') or '').split())
    from_pt_field = bool(pt_summary or pt_desc or (pt_storyline and not raw.get('summary')))
    short_description = _truncate_text(summary or pt_desc or storyline, 140)
    if pt_desc:
        full = pt_desc
    elif summary and storyline and storyline != summary and storyline not in summary:
        full = f'{summary}\n\n{storyline}'
    else:
        full = summary or storyline
    if len(full) > 5000:
        full = _truncate_text(full, 5000)
    return short_description, full, from_pt_field


def _looks_like_portuguese(text: str) -> bool:
    clean = ' '.join((text or '').split())
    if not clean:
        return False
    pt_diacritics = len(_PT_DIACRITIC_RE.findall(clean))
    pt_words = len(_PT_WORD_RE.findall(clean))
    en_words = len(_EN_WORD_RE.findall(clean))
    pt_hits = pt_diacritics + pt_words
    if pt_diacritics > 0 and pt_hits >= 2 and en_words <= pt_hits:
        return True
    return pt_words >= 2 and pt_hits > en_words


def description_translation_enabled() -> bool:
    """Tradução automática externa EN->PT-BR para descrições (desligada por padrão)."""
    raw = os.getenv('TITLE_DESCRIPTION_TRANSLATION_ENABLED')
    if raw is None:
        return False
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def _translate_text_pt_br(text: str, *, request=None, timeout: float = TRANSLATE_TIMEOUT) -> str | None:
    if not description_translation_enabled():
        return None
    clean = (text or '').strip()
    if not clean:
        return ''
    eff_timeout = max(0.5, min(float(timeout), float(TRANSLATE_TIMEOUT)))
    url = 'https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=pt&dt=t'
    headers = {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8', 'Accept': 'application/json'}
    payload = urlencode({'q': clean}).encode('utf-8')
    try:
        if request is not None:
            status, body, _ = request('POST', url, headers, payload)
        elif _request is not _DEFAULT_REQUEST:
            status, body, _ = _request('POST', url, headers, payload)
        else:
            status, body, _ = _http_call('POST', url, headers, payload, timeout=eff_timeout)
    except Exception as exc:
        log.warning('description_translate_failed motivo=%s', type(exc).__name__)
        return None
    if not isinstance(status, int) or not 200 <= status < 300 or not isinstance(body, list) or not body or not isinstance(body[0], list):
        log.warning('description_translate_failed motivo=http_%s', status if isinstance(status, int) else 'invalid')
        return None
    parts = [seg[0] for seg in body[0] if isinstance(seg, list) and seg and isinstance(seg[0], str)]
    joined = ''.join(parts).strip()
    if not joined:
        log.warning('description_translate_failed motivo=empty_body')
        return None
    paragraphs = [' '.join(line.split()) for line in joined.splitlines() if line.strip()]
    if not paragraphs:
        log.warning('description_translate_failed motivo=empty_body')
        return None
    return '\n\n'.join(paragraphs)


def _ensure_pt_br_descriptions(
    meta: dict,
    *,
    source_lang: str | None = None,
    request=None,
) -> dict:
    short_desc = str(meta.get('short_description') or '').strip()
    desc = str(meta.get('description') or '').strip()
    if not short_desc and not desc:
        meta['description_language'] = 'pt-BR'
        meta['description_translated'] = False
        meta['description_translation_failed'] = False
        meta['description_notice'] = None
        return meta

    sample = desc or short_desc
    if source_lang == 'pt' or _looks_like_portuguese(sample):
        meta['description_language'] = 'pt-BR'
        meta['description_translated'] = False
        meta['description_translation_failed'] = False
        meta['description_notice'] = None
        return meta

    if desc:
        translated_desc = _translate_text_pt_br(desc, request=request)
        if translated_desc:
            meta['description'] = _truncate_text(translated_desc, 5000)
            if short_desc:
                prefix = short_desc.rstrip('.… ').lower()[:40]
                if prefix and desc.lower().startswith(prefix):
                    meta['short_description'] = _truncate_text(translated_desc, 140)
                else:
                    translated_short = _translate_text_pt_br(short_desc, request=request)
                    meta['short_description'] = _truncate_text(translated_short or translated_desc, 140)
            meta['description_language'] = 'pt-BR'
            meta['description_translated'] = True
            meta['description_translation_failed'] = False
            meta['description_notice'] = None
            return meta
    elif short_desc:
        translated_short = _translate_text_pt_br(short_desc, request=request)
        if translated_short:
            meta['short_description'] = _truncate_text(translated_short, 140)
            meta['description_language'] = 'pt-BR'
            meta['description_translated'] = True
            meta['description_translation_failed'] = False
            meta['description_notice'] = None
            return meta

    meta['description_language'] = 'en'
    meta['description_translated'] = False
    meta['description_translation_failed'] = True
    meta['description_notice'] = DESCRIPTION_FALLBACK_NOTICE
    return meta


def normalize_igdb_metadata(raw: dict, *, selected_title: str | None = None) -> dict:
    if not isinstance(raw, dict) or isinstance(raw.get('id'), bool) or not isinstance(raw.get('id'), (int, str)):
        raise CatalogError('external_invalid_response')
    external_id = str(raw['id']).strip()
    if not external_id:
        raise CatalogError('external_invalid_response')
    igdb_name = ' '.join(str(raw.get('name') or '').split())[:120]
    title = ' '.join(str(selected_title or igdb_name).split())[:100]
    short_description, description, from_pt_field = _pick_description(raw)
    slug = raw.get('slug')
    source_url = f'https://www.igdb.com/games/{slug}' if isinstance(slug, str) and _IGDB_SLUG_RE.fullmatch(slug) else None
    return {
        'found': True,
        'source': 'igdb',
        'external_id': external_id,
        'title': title,
        'igdb_name': igdb_name,
        'slug': slugify_title(title or igdb_name, fallback=f'jogo-{external_id}'),
        'short_description': short_description,
        'description': description,
        'description_language': 'pt-BR' if from_pt_field else 'en',
        'description_translated': False,
        'description_translation_failed': False,
        'description_notice': None,
        'cover_url': _build_igdb_image_url(raw.get('cover'), 't_cover_big'),
        'banner_url': _pick_banner_url(raw),
        'trailer_url': _pick_trailer_url(raw),
        'platform_codes': _extract_platforms(raw),
        'genres': _extract_genres(raw),
        'age_rating': _extract_age_rating(raw),
        'release_date': _extract_release_date(raw),
        'requirements': '',
        'source_url': source_url,
        'rights_notice': 'Metadados sugeridos pelo IGDB. Confira direitos de uso da capa, banner e trailer antes de publicar.',
    }


def _interactive_http(request_fn, method, url, headers, data):
    if request_fn is not None:
        return request_fn(method, url, headers, data)
    if _request is not _DEFAULT_REQUEST:
        return _request(method, url, headers, data)
    return _http_call(method, url, headers, data, timeout=METADATA_TIMEOUT)


def _record_rate_limit(headers: dict | None, clock) -> None:
    global _rate_limit_until
    retry = next((v for k, v in (headers or {}).items() if k.lower() == 'retry-after'), '0')
    try:
        delay = float(retry)
    except (TypeError, ValueError):
        delay = 5.0
    cooldown = min(30.0, max(2.0, delay if delay > 0 else 5.0))
    with _rate_limit_lock:
        _rate_limit_until = max(_rate_limit_until, clock() + cooldown)


def _get_igdb_token(
    client_id: str,
    secret: str,
    *,
    request_fn,
    clock,
    force_refresh: bool = False,
    rejected_token: str = '',
) -> tuple[str, bool]:
    key = hashlib.sha256(f'{client_id}:{secret}'.encode()).hexdigest()
    now = clock()
    if not force_refresh:
        with _token_lock:
            if _token_cache['key'] == key and float(_token_cache['expires_at']) > now and _token_cache['token']:
                return str(_token_cache['token']), True
    with _token_refresh_lock:
        now = clock()
        with _token_lock:
            if (
                _token_cache['key'] == key
                and float(_token_cache['expires_at']) > now
                and _token_cache['token']
                and (not force_refresh or str(_token_cache['token']) != rejected_token)
            ):
                return str(_token_cache['token']), True
        try:
            status, body, resp_headers = _interactive_http(
                request_fn,
                'POST',
                'https://id.twitch.tv/oauth2/token',
                {'Content-Type': 'application/x-www-form-urlencoded'},
                urlencode({'client_id': client_id, 'client_secret': secret, 'grant_type': 'client_credentials'}).encode(),
            )
        except Exception:
            raise CatalogError('external_unavailable')
        if status == 429:
            _record_rate_limit(resp_headers, clock)
            raise CatalogError('external_rate_limited')
        if status in (500, 502, 503, 504):
            raise CatalogError('external_unavailable')
        if not 200 <= status < 300:
            raise CatalogError('external_rejected')
        if not isinstance(body, dict) or not isinstance(body.get('access_token'), str) or not body['access_token']:
            raise CatalogError('external_invalid_response')
        try:
            expires_in = max(60, int(body.get('expires_in', 3600)))
        except (TypeError, ValueError):
            expires_in = 3600
        token = body['access_token']
        with _token_lock:
            _token_cache.update({'key': key, 'token': token, 'expires_at': clock() + expires_in - 60})
        return token, False


def _significant_tokens(folded_text: str) -> list[str]:
    all_tokens = re.findall(r'[a-z0-9]+', folded_text)
    sig = [t for t in all_tokens if t not in _SEARCH_STOPWORDS and (len(t) >= 2 or t.isdigit())]
    return sig if sig else all_tokens


def _pick_search_candidate(rows: list, title: str, platform: str | None) -> dict | None:
    target = fold(title)
    target_alnum = re.sub(r'[^a-z0-9]+', '', target)
    target_sig = set(_significant_tokens(target))
    preferred_pid = 167 if (platform or '').upper() == 'PS5' else (48 if (platform or '').upper() == 'PS4' else None)
    scored = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict) or not row.get('name'):
            continue
        name_f = fold(str(row.get('name') or ''))
        name_alnum = re.sub(r'[^a-z0-9]+', '', name_f)
        pids = {p.get('id') if isinstance(p, dict) else p for p in (row.get('platforms') or []) if isinstance(p, (int, dict))}
        if not pids & {48, 167}:
            continue
        exact = 0 if name_f == target else (1 if target_alnum and name_alnum == target_alnum else 2)
        similarity_penalty = 0
        if exact == 2:
            row_sig = set(_significant_tokens(name_f))
            if not target_sig or not row_sig:
                continue
            overlap = len(target_sig & row_sig)
            if overlap == 0:
                continue
            target_cov = overlap / len(target_sig)
            row_cov = overlap / len(row_sig)
            if target_cov < 0.6 or row_cov < 0.5:
                continue
            dice = (2.0 * overlap) / (len(target_sig) + len(row_sig))
            similarity_penalty = round((1.0 - dice) * 100)
        plat_score = 0 if (preferred_pid and preferred_pid in pids) else (1 if 167 in pids else 2)
        scored.append((exact, similarity_penalty, plat_score, idx, row))
    if not scored:
        return None
    scored.sort()
    return scored[0][4]


def _sanitize_igdb_search(title: str) -> str:
    cleaned = ' '.join((title or '').replace('®', '').replace('™', '').replace(';', ' ').split())
    return cleaned.replace('\\', '\\\\').replace('"', '\\"')


def _apply_selected_title(entry: dict | None, clean_title: str) -> dict | None:
    if entry is None:
        return None
    out = dict(entry)
    if clean_title:
        out['title'] = clean_title[:100]
        out['slug'] = slugify_title(clean_title, fallback=f"jogo-{out['external_id']}")
    return out


def fetch_igdb_metadata(
    *,
    external_id: str | None = None,
    title: str | None = None,
    platform: str | None = None,
    request=None,
    clock=time.monotonic,
    use_cache: bool = True,
) -> dict | None:
    clean_ext = str(external_id).strip() if external_id is not None else ''
    clean_title = ' '.join((title or '').split())
    clean_plat = (platform or '').strip().upper() or None
    if clean_ext and not re.fullmatch(r'\d{1,20}', clean_ext):
        raise CatalogError('invalid_external_id')
    if not clean_ext and not clean_title:
        raise CatalogError('invalid_title')

    cache_key = ('id', clean_ext) if clean_ext else ('search', fold(clean_title), clean_plat or '')
    now = clock()
    if use_cache:
        with _metadata_lock:
            entry = _metadata_cache.get(cache_key)
            if entry and entry[0] > now:
                return _apply_selected_title(entry[1], clean_title)

    with _rate_limit_lock:
        if _rate_limit_until > now:
            raise CatalogError('external_rate_limited')

    client_id, secret = os.getenv('IGDB_CLIENT_ID', ''), os.getenv('IGDB_CLIENT_SECRET', '')
    if not client_id or not secret:
        raise CatalogError('credentials_missing')

    # Single-flight para consultas idênticas em voo.
    leader = False
    slot: dict | None = None
    if use_cache:
        with _inflight_lock:
            existing = _inflight_lookups.get(cache_key)
            if existing is not None:
                slot = existing
            else:
                slot = {'event': threading.Event(), 'result': None, 'error': None}
                _inflight_lookups[cache_key] = slot
                leader = True
    else:
        leader = True

    if not leader and slot is not None:
        if not slot['event'].wait(timeout=10.0):
            raise CatalogError('external_unavailable')
        if slot['error'] is not None:
            raise slot['error']
        return _apply_selected_title(slot['result'], clean_title)

    try:
        if clean_ext:
            query = f'fields {IGDB_METADATA_FIELDS}; where id = {int(clean_ext)}; limit 1;'
        else:
            safe_q = _sanitize_igdb_search(clean_title)
            query = f'search "{safe_q}"; fields {IGDB_METADATA_FIELDS}; where platforms = [48,167]; limit 10;'

        if not _igdb_concurrency.acquire(timeout=2.0):
            raise CatalogError('external_unavailable')
        try:
            token, from_cache = _get_igdb_token(client_id, secret, request_fn=request, clock=clock)
            resp_headers: dict = {}
            for attempt in range(2):
                try:
                    status, body, resp_headers = _interactive_http(
                        request,
                        'POST',
                        'https://api.igdb.com/v4/games',
                        {'Client-ID': client_id, 'Authorization': f'Bearer {token}', 'Content-Type': 'text/plain'},
                        query.encode(),
                    )
                except Exception:
                    raise CatalogError('external_unavailable')
                if status == 401 and from_cache and attempt == 0:
                    token, from_cache = _get_igdb_token(
                        client_id,
                        secret,
                        request_fn=request,
                        clock=clock,
                        force_refresh=True,
                        rejected_token=token,
                    )
                    continue
                break
        finally:
            _igdb_concurrency.release()

        if status == 429:
            _record_rate_limit(resp_headers, clock)
            raise CatalogError('external_rate_limited')
        if status in (500, 502, 503, 504):
            raise CatalogError('external_unavailable')
        if not 200 <= status < 300:
            raise CatalogError('external_rejected')
        if not isinstance(body, list):
            raise CatalogError('external_invalid_response')

        if clean_ext:
            chosen = body[0] if body and isinstance(body[0], dict) else None
        else:
            chosen = _pick_search_candidate(body, clean_title, clean_plat)

        normalized = normalize_igdb_metadata(chosen, selected_title=None) if chosen else None
        if normalized is not None:
            _ensure_pt_br_descriptions(
                normalized,
                source_lang='pt' if normalized.get('description_language') == 'pt-BR' else None,
                request=request,
            )
        if use_cache:
            with _metadata_lock:
                if len(_metadata_cache) >= METADATA_CACHE_MAX:
                    expired = [k for k, (exp, _) in _metadata_cache.items() if exp <= now]
                    for k in expired:
                        _metadata_cache.pop(k, None)
                    if len(_metadata_cache) >= METADATA_CACHE_MAX:
                        _metadata_cache.pop(next(iter(_metadata_cache)), None)
                _metadata_cache[cache_key] = (clock() + METADATA_CACHE_TTL, dict(normalized) if normalized is not None else None)
        if slot is not None:
            slot['result'] = normalized
        return _apply_selected_title(normalized, clean_title)
    except Exception as exc:
        if slot is not None:
            slot['error'] = exc
        raise
    finally:
        if leader and slot is not None:
            with _inflight_lock:
                _inflight_lookups.pop(cache_key, None)
            slot['event'].set()


def code_lookup_enabled() -> bool:
    """Resolução externa de nome/capa por código PlayStation (desligada em testes via env var)."""
    raw = os.getenv('TITLE_CODE_LOOKUP_ENABLED')
    if raw is None:
        return True
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def _normalize_title_code(value: str | None) -> str:
    if not isinstance(value, str):
        return ''
    match = _TITLE_CODE_RE.fullmatch(value.strip().upper())
    return match.group(1) if match else ''


def _platform_for_code(code: str) -> str:
    return 'PS5' if code.startswith('PPSA') else 'PS4'


def _strip_html(text: str | None) -> str:
    if not isinstance(text, str):
        return ''
    cleaned = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    cleaned = re.sub(r'</p\s*>', '\n\n', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'<[^>]+>', ' ', cleaned)
    cleaned = cleaned.replace('&nbsp;', ' ').replace('&amp;', '&').replace('&quot;', '"').replace('&#39;', "'")
    paragraphs = [' '.join(part.split()) for part in cleaned.splitlines()]
    return '\n\n'.join(p for p in paragraphs if p)


def _clean_store_name(value: object) -> str:
    if not isinstance(value, str):
        return ''
    cleaned = ''.join(ch for ch in value if ch.isprintable())
    return ' '.join(cleaned.split())[:120]


def _pick_store_images(images: object) -> tuple[str | None, str | None]:
    if not isinstance(images, list):
        return None, None
    cover_candidates: list[tuple[int, int, str]] = []
    banner_candidates: list[tuple[int, int, str]] = []
    for idx, item in enumerate(images):
        if not isinstance(item, dict):
            continue
        url = validate_store_image_url(item.get('url'))
        if not url:
            continue
        img_type = item.get('type')
        type_str = str(img_type or '').upper()
        if img_type in (1, 10) or any(tok in type_str for tok in ('MASTER', 'COVER', 'ICON')):
            cover_candidates.append((0 if img_type == 1 or 'MASTER' in type_str else 1, idx, url))
        elif img_type in (2, 13, 14) or any(tok in type_str for tok in ('BACKGROUND', 'HERO', 'SCREENSHOT', 'BANNER')):
            banner_candidates.append((0 if img_type in (2, 13) or 'HERO' in type_str else 1, idx, url))
        else:
            cover_candidates.append((2, idx, url))
    cover_candidates.sort()
    banner_candidates.sort()
    cover = cover_candidates[0][2] if cover_candidates else None
    banner = banner_candidates[0][2] if banner_candidates else None
    if banner == cover:
        banner = None
    return cover, banner


def _parse_store_release_date(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    match = re.match(r'^(\d{4}-\d{2}-\d{2})', raw.strip())
    if not match:
        return None
    try:
        year = int(match.group(1)[:4])
        if 1970 <= year <= 2100:
            return match.group(1)
    except ValueError:
        return None
    return None


def _parse_sony_store_container(body: object, code: str, *, lang: str = 'pt') -> dict | None:
    """Interpreta resposta da API 'chihiro' da Sony PlayStation Store (não oficial / não documentada).

    Qualquer mudança de formato ou estrutura inesperada retorna None de forma segura (fallback).
    """
    if not isinstance(body, dict):
        return None
    target = body
    name = _clean_store_name(body.get('name') or body.get('title_name'))
    if body.get('top_category') == 'add_on':
        return None
    if not name and isinstance(body.get('links'), list):
        candidates = []
        for entry in body['links']:
            if not isinstance(entry, dict):
                continue
            cand_name = _clean_store_name(entry.get('name') or entry.get('title_name'))
            entry_id = str(entry.get('id') or '').upper()
            category = entry.get('top_category')
            if category not in (None, '', 'downloadable_game'):
                continue
            if cand_name and re.search(rf'(?<![A-Z0-9]){re.escape(code)}(?![0-9])', entry_id):
                # A Sony mistura jogo, edições e créditos no mesmo título.
                # Prefere jogo explicitamente classificado e o nome mais curto,
                # sem remover palavras nem inventar um nome fora da resposta.
                candidates.append((category != 'downloadable_game', len(cand_name), entry_id, entry, cand_name))
        if candidates:
            _, _, _, target, name = min(candidates, key=lambda item: item[:3])
    if not name:
        return None
    cover_url, banner_url = _pick_store_images(target.get('images') or body.get('images'))
    raw_desc = _strip_html(target.get('long_desc') or body.get('long_desc') or target.get('short_desc') or body.get('short_desc'))
    short_description = _truncate_text(raw_desc, 140) if raw_desc else ''
    description = _truncate_text(raw_desc, 5000) if raw_desc else ''
    release_date = _parse_store_release_date(target.get('release_date') or body.get('release_date'))
    meta_obj = target.get('metadata') if isinstance(target.get('metadata'), dict) else {}
    genre_obj = meta_obj.get('genre') if isinstance(meta_obj.get('genre'), dict) else {}
    raw_genres = genre_obj.get('values') if isinstance(genre_obj.get('values'), list) else []
    genres = _extract_genres({'genres': raw_genres})
    return {
        'code': code,
        'name': name,
        'cover_url': cover_url,
        'banner_url': banner_url,
        'short_description': short_description,
        'description': description,
        'description_lang': lang,
        'release_date': release_date,
        'genres': genres,
        'platform_codes': [_platform_for_code(code)],
        'source': 'sony_store',
    }


def _lookup_sony_store_code(code: str, *, request=None, timeout: float = CODE_LOOKUP_TIMEOUT) -> dict | None:
    """Consulta a API pública 'chihiro' da Sony PlayStation Store (API NÃO OFICIAL / não documentada).

    Pode mudar de formato ou ser descontinuada pela Sony sem aviso; falhas, timeouts ou formatos
    inesperados são tratados de forma fechada com log seguro (sem dados sensíveis) e fallback para IGDB/código.
    """
    eff_timeout = max(0.5, min(float(timeout), float(CODE_LOOKUP_TIMEOUT)))
    deadline = time.monotonic() + eff_timeout
    for region, lang in SONY_STORE_LOCALES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        url = f'https://store.playstation.com/store/api/chihiro/00_09_000/container/{region}/{lang}/999/{code}_00'
        try:
            if request is not None:
                status, body, _ = request('GET', url, {'Accept': 'application/json'}, None)
            elif _request is not _DEFAULT_REQUEST:
                status, body, _ = _request('GET', url, {'Accept': 'application/json'}, None)
            else:
                status, body, _ = _http_call(
                    'GET',
                    url,
                    {'Accept': 'application/json', 'User-Agent': 'LocaPlay/1.0'},
                    None,
                    timeout=remaining,
                )
        except TimeoutError:
            log.warning('sony_store_code_lookup_falhou origem=chihiro regiao=%s motivo=timeout', region)
            break
        except ValueError:
            log.warning('sony_store_code_lookup_falhou origem=chihiro regiao=%s motivo=json_invalido', region)
            continue
        except Exception as exc:
            log.warning('sony_store_code_lookup_falhou origem=chihiro regiao=%s motivo=%s', region, type(exc).__name__)
            continue
        if 200 <= status < 300:
            try:
                parsed = _parse_sony_store_container(body, code, lang=lang)
            except Exception:
                log.warning('sony_store_code_lookup_falhou origem=chihiro regiao=%s motivo=formato_inesperado', region)
                continue
            if parsed:
                return parsed
            if not isinstance(body, dict):
                log.warning('sony_store_code_lookup_falhou origem=chihiro regiao=%s motivo=formato_inesperado', region)
                continue
        elif status in (429, 500, 502, 503, 504):
            log.warning('sony_store_code_lookup_falhou origem=chihiro regiao=%s motivo=http_%d', region, status)
            break
        elif status != 404:
            log.warning('sony_store_code_lookup_falhou origem=chihiro regiao=%s motivo=http_%d', region, status)
            break
    return None


def _lookup_igdb_external_code(code: str, *, request=None, clock=time.monotonic, timeout: float = CODE_LOOKUP_TIMEOUT) -> dict | None:
    now = clock()
    with _rate_limit_lock:
        if _rate_limit_until > now:
            return None
    client_id, secret = os.getenv('IGDB_CLIENT_ID', ''), os.getenv('IGDB_CLIENT_SECRET', '')
    if not client_id or not secret:
        return None
    query = (
        'fields uid,url,name,game.id,game.name,game.cover.image_id,game.cover.url,game.platforms; '
        f'where uid ~ *"{code}"*; limit 5;'
    )
    eff_timeout = max(0.5, min(float(timeout), float(CODE_LOOKUP_TIMEOUT)))
    if not _igdb_concurrency.acquire(timeout=min(1.0, eff_timeout)):
        return None
    try:
        token, from_cache = _get_igdb_token(client_id, secret, request_fn=request, clock=clock)
        status, body, resp_headers = 503, {}, {}
        for attempt in range(2):
            try:
                if request is not None or _request is not _DEFAULT_REQUEST:
                    status, body, resp_headers = _interactive_http(
                        request,
                        'POST',
                        'https://api.igdb.com/v4/external_games',
                        {'Client-ID': client_id, 'Authorization': f'Bearer {token}', 'Content-Type': 'text/plain'},
                        query.encode(),
                    )
                else:
                    status, body, resp_headers = _http_call(
                        'POST',
                        'https://api.igdb.com/v4/external_games',
                        {'Client-ID': client_id, 'Authorization': f'Bearer {token}', 'Content-Type': 'text/plain'},
                        query.encode(),
                        timeout=eff_timeout,
                    )
            except Exception:
                return None
            if status == 401 and from_cache and attempt == 0:
                token, from_cache = _get_igdb_token(
                    client_id,
                    secret,
                    request_fn=request,
                    clock=clock,
                    force_refresh=True,
                    rejected_token=token,
                )
                continue
            break
    except CatalogError:
        return None
    finally:
        _igdb_concurrency.release()

    if status == 429:
        _record_rate_limit(resp_headers, clock)
        return None
    if not (200 <= status < 300) or not isinstance(body, list):
        return None

    preferred_pid = 167 if code.startswith('PPSA') else 48
    candidates = []
    for idx, row in enumerate(body):
        if not isinstance(row, dict):
            continue
        uid = str(row.get('uid') or '').upper()
        url = str(row.get('url') or '').upper()
        if code not in uid and code not in url:
            continue
        game = row.get('game') if isinstance(row.get('game'), dict) else {}
        name = _clean_store_name(game.get('name') or row.get('name'))
        if not name:
            continue
        pids = {p.get('id') if isinstance(p, dict) else p for p in (game.get('platforms') or []) if isinstance(p, (int, dict))}
        plat_rank = 0 if preferred_pid in pids else (1 if pids & {48, 167} else 2)
        ext_id = str(game.get('id')).strip() if isinstance(game.get('id'), int) and not isinstance(game.get('id'), bool) else None
        cover_url = _build_igdb_image_url(game.get('cover'), 't_cover_big')
        platforms = _extract_platforms(game) or [_platform_for_code(code)]
        candidates.append((plat_rank, idx, {
            'code': code,
            'name': name,
            'cover_url': cover_url,
            'external_id': ext_id,
            'platform_codes': platforms,
            'source': 'igdb',
        }))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def get_cached_title_by_code(code: str, *, clock=time.monotonic) -> tuple[bool, dict | None]:
    """Lê apenas o cache em memória (positivo ou negativo com TTL), sem qualquer chamada de rede."""
    norm = _normalize_title_code(code)
    if not norm:
        return False, None
    now = clock()
    with _code_lock:
        cached = _code_cache.get(norm)
        if cached and cached[0] > now:
            return True, (dict(cached[1]) if cached[1] is not None else None)
    return False, None


def schedule_title_code_lookup(code: str):
    """Agenda rede sem bloquear a lista; fila limitada e deduplicada por código normalizado."""
    norm = _normalize_title_code(code)
    if not norm or not code_lookup_enabled():
        return None
    with _code_background_lock:
        if get_cached_title_by_code(norm)[0]:
            return None
        if norm in _code_background:
            return _code_background[norm]
        if len(_code_background) >= CODE_BACKGROUND_MAX:
            return None
        future = _code_executor.submit(resolve_title_by_code, norm)
        _code_background[norm] = future

    def completed(done):
        with _code_background_lock:
            if _code_background.get(norm) is done:
                _code_background.pop(norm, None)

    # Fora do lock: uma tarefa curta pode já ter terminado ao registrar o callback.
    future.add_done_callback(completed)
    return future


def lookup_igdb_external_id(conn, title: str, platform: str | None = None) -> str | None:
    """Consulta o external_id IGDB no catálogo local `game_title_catalog` (helper compartilhado)."""
    from ..core.db import one
    clean_plat = (platform or '').strip().upper()
    row = one(
        conn,
        """select external_id from game_title_catalog
           where source='igdb' and name_folded=%s
           order by case when %s <> '' and %s = any(platforms) then 0
                         when 'PS5' = any(platforms) then 1 else 2 end, external_id
           limit 1""",
        (fold(title), clean_plat, clean_plat),
    )
    if row and re.fullmatch(r'\d{1,20}', str(row['external_id'])):
        return str(row['external_id'])
    return None


def resolve_title_by_code(
    code: str,
    *,
    request=None,
    clock=time.monotonic,
    use_cache: bool = True,
    timeout: float = CODE_LOOKUP_TIMEOUT,
) -> dict | None:
    """Resolve nome e capa de um código PlayStation (PPSA/CUSA) via Sony Store e fallback IGDB.

    Usa cache em memória (positivo e negativo com TTL) e deduplicação em voo. Nunca levanta exceção de rede.
    """
    norm = _normalize_title_code(code)
    if not norm:
        return None
    now = clock()
    if use_cache:
        hit, cached_val = get_cached_title_by_code(norm, clock=clock)
        if hit:
            return cached_val

    leader = False
    slot: dict | None = None
    if use_cache:
        with _code_inflight_lock:
            existing = _code_inflight.get(norm)
            if existing is not None:
                slot = existing
            else:
                slot = {'event': threading.Event(), 'result': None}
                _code_inflight[norm] = slot
                leader = True
    else:
        leader = True

    eff_timeout = max(0.5, min(float(timeout), float(CODE_LOOKUP_TIMEOUT)))
    if not leader and slot is not None:
        if not slot['event'].wait(timeout=eff_timeout + 1.0):
            return None
        return dict(slot['result']) if slot['result'] is not None else None

    try:
        resolved = _lookup_sony_store_code(norm, request=request, timeout=eff_timeout)
        if not resolved:
            resolved = _lookup_igdb_external_code(norm, request=request, clock=clock, timeout=eff_timeout)
        if use_cache:
            ttl = CODE_LOOKUP_TTL if resolved is not None else CODE_NEGATIVE_TTL
            with _code_lock:
                if len(_code_cache) >= CODE_CACHE_MAX:
                    expired = [k for k, (exp, _) in _code_cache.items() if exp <= now]
                    for k in expired:
                        _code_cache.pop(k, None)
                    if len(_code_cache) >= CODE_CACHE_MAX:
                        _code_cache.pop(next(iter(_code_cache)), None)
                _code_cache[norm] = (clock() + ttl, dict(resolved) if resolved is not None else None)
        if slot is not None:
            slot['result'] = resolved
        return dict(resolved) if resolved is not None else None
    except Exception:
        return None
    finally:
        if leader and slot is not None:
            with _code_inflight_lock:
                _code_inflight.pop(norm, None)
            slot['event'].set()


def fetch_metadata_by_code(
    code: str,
    *,
    conn=None,
    detected_name: str | None = None,
    catalog_lookup=None,
    title_hint: str | None = None,
    platform: str | None = None,
    request=None,
    clock=time.monotonic,
    use_cache: bool = True,
) -> dict | None:
    """Resolve metadados completos para cadastro a partir de um código PlayStation (PPSA/CUSA).

    Combina: (1) reconhecimento aprovado local, (2) Sony PlayStation Store / IGDB external_games,
    e (3) enriquecimento completo via IGDB (descrição, gêneros, capa, banner, trailer, classificação).
    """
    from ..core.db import one
    norm = _normalize_title_code(code)
    if not norm:
        raise CatalogError('invalid_title')
    clean_plat = (platform or '').strip().upper() or _platform_for_code(norm)
    clean_hint = ' '.join((title_hint or '').split())

    local_detected = ' '.join((detected_name or '').split())[:120]
    if not clean_hint and not local_detected and conn is not None:
        row = one(
            conn,
            """select title_name from game_launch_scripts
               where title_id=%s and detected_by is not null and detection_approved_at is not null
                 and coalesce(title_name, '') <> ''
               order by updated_at desc limit 1""",
            (norm,),
        )
        if row:
            local_detected = ' '.join(str(row['title_name'] or '').split())[:120]

    code_info = None
    if code_lookup_enabled() or request is not None or _request is not _DEFAULT_REQUEST:
        code_info = resolve_title_by_code(norm, request=request, clock=clock, use_cache=use_cache)

    resolved_title = clean_hint or (code_info.get('name') if code_info else '') or local_detected
    resolved_ext = str(code_info.get('external_id') or '').strip() if code_info else ''
    if not resolved_ext and resolved_title:
        if catalog_lookup is not None:
            cand_ext = str(catalog_lookup(resolved_title, clean_plat) or '').strip()
            if re.fullmatch(r'\d{1,20}', cand_ext):
                resolved_ext = cand_ext
        elif conn is not None:
            resolved_ext = lookup_igdb_external_id(conn, resolved_title, clean_plat) or ''

    igdb_meta = None
    if resolved_ext or resolved_title:
        try:
            igdb_meta = fetch_igdb_metadata(
                external_id=resolved_ext or None,
                title=resolved_title or None,
                platform=clean_plat,
                request=request,
                clock=clock,
                use_cache=use_cache,
            )
        except CatalogError:
            igdb_meta = None

    if igdb_meta:
        merged = dict(igdb_meta)
        merged['code'] = norm
        if (
            code_info
            and code_info.get('description_lang') == 'pt'
            and (code_info.get('description') or code_info.get('short_description'))
        ):
            merged['short_description'] = code_info.get('short_description') or merged.get('short_description') or ''
            merged['description'] = code_info.get('description') or merged.get('description') or ''
            merged['description_language'] = 'pt-BR'
            merged['description_translated'] = False
            merged['description_translation_failed'] = False
            merged['description_notice'] = None
        if not merged.get('cover_url') and code_info and code_info.get('cover_url'):
            merged['cover_url'] = code_info['cover_url']
            merged['source'] = 'mixed'
        if not merged.get('banner_url') and code_info and code_info.get('banner_url'):
            merged['banner_url'] = code_info['banner_url']
            merged['source'] = 'mixed'
        if not merged.get('genres') and code_info and code_info.get('genres'):
            merged['genres'] = list(code_info['genres'])
        plats = list(merged.get('platform_codes') or [])
        if clean_plat in ('PS4', 'PS5') and clean_plat not in plats:
            plats.insert(0, clean_plat)
        merged['platform_codes'] = plats or [clean_plat]
        return merged

    if code_info:
        title_value = (code_info.get('name') or resolved_title)[:100]
        plats = list(code_info.get('platform_codes') or [clean_plat])
        if clean_plat in ('PS4', 'PS5') and clean_plat not in plats:
            plats.insert(0, clean_plat)
        result = {
            'found': True,
            'code': norm,
            'source': code_info.get('source') or 'sony_store',
            'external_id': code_info.get('external_id') or norm,
            'title': title_value,
            'slug': slugify_title(title_value, fallback=norm.lower()),
            'short_description': code_info.get('short_description') or '',
            'description': code_info.get('description') or '',
            'cover_url': code_info.get('cover_url'),
            'banner_url': code_info.get('banner_url'),
            'trailer_url': None,
            'platform_codes': plats,
            'genres': code_info.get('genres') or [],
            'age_rating': None,
            'release_date': code_info.get('release_date'),
            'requirements': '',
            'source_url': None,
            'rights_notice': 'Dados obtidos da PlayStation Store pelo código do jogo. Complete e confira todos os campos antes de salvar.',
        }
        return _ensure_pt_br_descriptions(
            result,
            source_lang=code_info.get('description_lang'),
            request=request,
        )

    if local_detected:
        title_value = local_detected[:100]
        return {
            'found': True,
            'code': norm,
            'source': 'console_detection',
            'external_id': norm,
            'title': title_value,
            'slug': slugify_title(title_value, fallback=norm.lower()),
            'short_description': '',
            'description': '',
            'cover_url': None,
            'banner_url': None,
            'trailer_url': None,
            'platform_codes': [clean_plat],
            'genres': [],
            'age_rating': None,
            'release_date': None,
            'requirements': '',
            'source_url': None,
            'rights_notice': 'Nome obtido de reconhecimento aprovado em console. Complete os demais dados do cadastro antes de salvar.',
        }

    return None
