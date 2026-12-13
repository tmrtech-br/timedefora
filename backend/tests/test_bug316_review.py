"""Revisão #316: consultas em lote, integridade CT-08 e contagens públicas."""
from datetime import timedelta

import psycopg
import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from app.services import catalog, game_offerings
from conftest import Api, admin_api
from test_assignment_delete import reservation, session


@pytest.mark.parametrize('path', ['/catalog/home', '/catalog/games'])
def test_cache_version_queries_are_batched_for_one_and_thirteen_games(world, monkeypatch, path):
    api = Api()
    queries = []
    original = psycopg.Connection.execute

    def counted(conn, query, *args, **kwargs):
        queries.append(str(query))
        return original(conn, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, 'execute', counted)

    def measure():
        assert api.get(path).status_code == 200  # aquece os cards
        queries.clear()
        assert api.get(path).status_code == 200
        total = len(queries)
        assert sum('assignment_version' in q for q in queries) == 1
        return total

    single = measure()
    with tx() as conn:
        for i in range(12):
            insert(conn, 'games', {'slug': f'editorial-{i}', 'title': f'Editorial {i}',
                                  'status': 'published', 'is_coming_soon': True})
    multiple = measure()
    assert multiple == single  # nem o total de queries do cache hit cresce por card
    with tx() as conn:
        games = catalog.published_games(conn)
        queries.clear()
        for game in games:
            game_offerings.offer_cache_key(conn, game['id'])
        legacy_versions = sum('assignment_version' in q for q in queries)
    assert legacy_versions == 13
    print(f'{path}: versões antes=13 depois=1; total hit 1 jogo={single}, 13 jogos={multiple}')


def test_pending_review_changes_the_batched_cache_key(world):
    gid, aid = world['game']['id'], world['assignment']['id']
    with tx() as conn:
        conn.execute("update console_game_assignments set status='pending_review' where id=%s", (aid,))
    with tx() as conn:
        before = game_offerings.offer_cache_keys(conn, [gid])
        assert len(before[str(gid)]) == 1
    with tx() as conn:
        conn.execute("update console_game_assignments set status='cancelled' where id=%s", (aid,))
    with tx() as conn:
        assert game_offerings.offer_cache_keys(conn, [gid]) == {str(gid): ()}


@pytest.mark.parametrize('removal', ['console', 'assignment'])
def test_ct08_active_usage_blocks_delete_and_legacy_removal_only_hides_offer(world, removal):
    api, _ = admin_api()
    r = reservation(world, status='active')
    with tx() as conn:
        s = session(conn, r)
        payment = insert(conn, 'payments', {'reservation_id': r['id'], 'user_id': r['user_id'],
                         'provider': 'simulated', 'method': 'pix', 'status': 'approved',
                         'amount_cents': 3000, 'idempotency_key': 'ct08-active', 'approved_at': timeutil.now()})
        event = insert(conn, 'payment_events', {'payment_id': payment['id'], 'from_status': 'pending',
                       'to_status': 'approved', 'source': 'webhook'})
        historical = insert(conn, 'reservations', {
            **{k: r[k] for k in ('user_id', 'game_id', 'console_id', 'assignment_id', 'mode',
                                 'minutes', 'price_cents', 'total_cents')},
            'code': 'CT08-HISTORY', 'status': 'completed',
            **{k: r[k] - timedelta(days=1) for k in ('starts_at', 'ends_at', 'blocked_until')}})
        historical_session = session(conn, historical, status='ended', ended_at=historical['ends_at'], end_reason='time_up')
        historical_payment = insert(conn, 'payments', {'reservation_id': historical['id'], 'user_id': r['user_id'],
                                    'provider': 'simulated', 'status': 'approved', 'amount_cents': 3000,
                                    'idempotency_key': 'ct08-history', 'approved_at': historical['starts_at']})
    cid, aid = world['console']['id'], world['assignment']['id']
    assert api.get('/catalog/games/gta-vi').status_code == 200
    path = f'/admin/consoles/{cid}' if removal == 'console' else f'/admin/assignments/{aid}'
    assert api.delete(path).status_code == 409  # não permitir cancelamento silencioso
    with tx() as conn:
        assert one(conn, 'select deleted_at from consoles where id=%s', (cid,))['deleted_at'] is None
        assert one(conn, 'select status from console_game_assignments where id=%s', (aid,))['status'] == 'active'
        # Resíduo legado: a leitura deve ocultá-lo mesmo com uso ativo preservado.
        # A simulação SQL é exclusiva do banco descartável; a API acima não permite essa escrita.
        if removal == 'console':
            conn.execute('update consoles set deleted_at=%s where id=%s', (timeutil.now(), cid))
        else:
            conn.execute("update console_game_assignments set status='cancelled' where id=%s", (aid,))
    assert api.get('/catalog/games').json() == []
    assert api.get('/catalog/home').json()['featured_games'] == []
    assert api.get('/catalog/games/gta-vi').status_code == 404
    with tx() as conn:
        for table, row in [('reservations', r), ('game_sessions', s), ('payments', payment), ('payment_events', event),
                           ('reservations', historical), ('game_sessions', historical_session), ('payments', historical_payment)]:
            assert one(conn, f'select * from {table} where id=%s', (row['id'],)) == row
        assert not one(conn, 'select id from refunds where reservation_id=%s', (r['id'],))
        assert not one(conn, 'select id from cancellation_requests where reservation_id=%s', (r['id'],))


def test_listing_count_and_page_slices_exclude_removed_offer(world):
    api, _ = admin_api()
    with tx() as conn:
        for i in range(3):
            insert(conn, 'games', {'slug': f'soon-{i}', 'title': f'Z Editorial {i}',
                                  'status': 'published', 'is_coming_soon': True})
    before = api.get('/catalog/games?sort=title').json()
    assert len(before) == 4
    assert before[0]['id'] == str(world['game']['id'])
    assert len([before[i:i + 2] for i in range(0, len(before), 2)]) == 2
    assert api.delete(f"/admin/assignments/{world['assignment']['id']}").status_code == 200
    after = api.get('/catalog/games?sort=title').json()
    assert len(after) == 3
    pages = [after[i:i + 2] for i in range(0, len(after), 2)]
    assert [len(page) for page in pages] == [2, 1]
    assert {g['id'] for page in pages for g in page} == {g['id'] for g in before[1:]}
    assert api.get('/catalog/games?q=GTA').json() == []
    assert len(api.get('/catalog/home').json()['featured_games']) == 3
