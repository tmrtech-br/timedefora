"""Catálogo local PS4/PS5. Credenciais somente em memória; transporte injetável."""
import csv
import hashlib
import json
import os
import time
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

SYNC_LOCK = 96_2026
SOURCES = {'igdb', 'rawg', 'import'}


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


def _request(method, url, headers, data):
    # urllib não registra URLs/headers/corpos, diferentemente do logger INFO do httpx.
    try:
        with build_opener(_NoRedirect()).open(Request(url, data=data, headers=headers, method=method), timeout=30) as response:
            return response.status, json.load(response), dict(response.headers)
    except HTTPError as exc:
        # Não ler nem propagar corpo/URL: podem conter tokens e credenciais.
        status, response_headers = exc.code, dict(exc.headers)
        exc.close()
        return status, {}, response_headers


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
