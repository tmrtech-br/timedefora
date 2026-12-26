"""Card 537 (parte 2): a leitura em lote dos cards dá o mesmo resultado que a leitura jogo a jogo."""
import json
import random
from collections import Counter
from datetime import time, timedelta

import psycopg

from app.core.db import all_, insert, one, tx
from app.services import catalog, scheduling
from app.services.catalog_batch import LiveBatch
from conftest import Api, at, make_user

SEEDS = 150


class _Rollback(Exception):
    pass


def _try(conn, table, row):
    """Combinações aleatórias esbarram em travas do banco (sobreposição etc.): descarta só a linha."""
    try:
        with conn.transaction():
            return insert(conn, table, row)
    except psycopg.Error:
        return None


def _setting(conn, key, value):
    conn.execute('''insert into global_settings(key, value) values (%s,%s)
        on conflict (key) do update set value=excluded.value''', (key, json.dumps(value)))


def _scenario(conn, rnd, world, users):
    now = at(2, 7)
    minute = lambda low, high: now + timedelta(minutes=rnd.randrange(low, high, 5))
    _setting(conn, 'setup_minutes', rnd.choice([0, 3, 10]))
    _setting(conn, 'join_bonus_seconds', rnd.choice([0, 15]))
    _setting(conn, 'queue_lead_minutes', rnd.choice([0, 2, 30]))
    _setting(conn, 'booking_rate_cents_per_minute', rnd.choice([0, 0, 50]))
    conn.execute('update console_agents set max_simultaneous_consoles=%s where id=%s',
                 (rnd.choice([1, 1, 2, 5]), world['agent']['id']))
    if rnd.random() < 0.15:
        starts = minute(-60, 200)
        _setting(conn, 'maintenance', {'starts_at': starts.isoformat(),
                                       'ends_at': (starts + timedelta(minutes=rnd.choice([30, 120]))).isoformat(),
                                       'immediate': rnd.random() < 0.3, 'message': 'x'})

    platform = world['platform']['id']
    consoles = [world['console']]
    for i in range(3):
        agent = world['agent']['id'] if rnd.random() < 0.7 else None
        owner = rnd.choice([None, None, users[0], users[1]])
        console = insert(conn, 'consoles', {'code': f'PS5-{i + 2:02d}', 'name': f'C{i}', 'platform_id': platform,
                                            'status': rnd.choice(['online', 'online', 'online', 'maintenance']),
                                            'agent_id': agent, 'owner_user_id': owner})
        insert(conn, 'console_connection_configs', {'console_id': console['id'], 'method': 'simulated', 'agent_id': agent,
                                                    'connection_status': 'online', 'validated_at': now,
                                                    'video_validated_at': now, 'audio_validated_at': now,
                                                    'control_validated_at': now, 'heartbeat_validated_at': now})
        conn.execute('update consoles set is_published=true where id=%s', (console['id'],))
        if owner:
            _try(conn, 'owner_console_rates', {'console_id': console['id'], 'min_minutes': rnd.choice([5, 15, 60]),
                                               'max_minutes': rnd.choice([60, 240]), 'rate_unit': rnd.choice(['minute', 'hour']),
                                               'rate_cents': rnd.choice([100, 3000]), 'paused': rnd.random() < 0.2})
        consoles.append(console)
    if rnd.random() < 0.15:  # dois cadastros do mesmo aparelho físico
        try:
            with conn.transaction():
                conn.execute('''update consoles set physical_device_id=
                    (select physical_device_id from consoles where id=%s) where id=%s''',
                             (consoles[1]['id'], consoles[2]['id']))
        except psycopg.Error:
            pass

    for console in consoles:
        if rnd.random() < 0.25:
            start = minute(-120, 300)
            conn.execute('update consoles set operating_starts_at=%s, operating_ends_at=%s where id=%s',
                         (start, start + timedelta(minutes=rnd.choice([30, 180, 900])), console['id']))
        if rnd.random() < 0.3:
            for weekday in range(7):
                if rnd.random() < 0.85:
                    opens = rnd.choice([6, 8, 12])
                    _try(conn, 'console_operating_hours', {'console_id': console['id'], 'weekday': weekday,
                                                           'opens_at': time(opens), 'closes_at': time(opens + rnd.choice([1, 4, 10]))})

    games = [world['game']]
    for i in range(4):
        game = insert(conn, 'games', {'slug': f'jogo-{i}', 'title': f'Jogo {i}', 'status': 'published', 'is_demo': True,
                                      'min_minutes': rnd.choice([5, 10, 30]), 'max_minutes': rnd.choice([60, 120]),
                                      'is_coming_soon': rnd.random() < 0.1})
        insert(conn, 'game_platforms', {'game_id': game['id'], 'platform_id': platform})
        games.append(game)

    assignments = []
    for console in consoles:
        for game in games[:-1] if rnd.random() < 0.5 else games:
            for _ in range(rnd.choice([0, 1, 1, 2])):
                start = minute(-180, 600)
                row = _try(conn, 'console_game_assignments', {
                    'console_id': console['id'], 'game_id': game['id'], 'starts_at': start,
                    'ends_at': start + timedelta(minutes=rnd.choice([15, 60, 240, 2000])),
                    'status': rnd.choice(['active'] * 9 + ['cancelled'])})
                if row:
                    assignments.append(row)

    for _ in range(rnd.randrange(0, 14)):
        if not assignments:
            break
        a = rnd.choice(assignments)
        start = minute(-60, 400)
        end = start + timedelta(minutes=rnd.choice([10, 30, 90]))
        status = rnd.choice(['confirmed', 'confirmed', 'active', 'pending_payment', 'cancelled'])
        row = _try(conn, 'reservations', {
            'code': f'R{rnd.randrange(10 ** 9)}', 'user_id': rnd.choice(users), 'game_id': a['game_id'],
            'console_id': a['console_id'], 'assignment_id': a['id'], 'mode': 'queue', 'minutes': 10,
            'starts_at': start, 'ends_at': end, 'blocked_until': end + timedelta(minutes=rnd.choice([0, 5])),
            'status': status, 'price_cents': 100, 'discount_cents': 0, 'total_cents': 100,
            'hold_expires_at': minute(-30, 60) if status == 'pending_payment' else None})
        if not row:
            continue
        if rnd.random() < 0.4:
            _try(conn, 'queue_entries', {'reservation_id': row['id'], 'console_id': a['console_id'],
                                         'user_id': row['user_id'], 'position': 1,
                                         'status': rnd.choice(['playing', 'next', 'waiting', 'done']),
                                         'estimated_start_at': start, 'estimated_end_at': end})
        if rnd.random() < 0.15:
            _try(conn, 'game_sessions', {'reservation_id': row['id'], 'user_id': row['user_id'], 'console_id': a['console_id'],
                                         'status': rnd.choice(['ready', 'active', 'ended']), 'adapter_method': 'simulated',
                                         'contract_starts_at': start, 'contract_ends_at': end})
        if rnd.random() < 0.15:
            _try(conn, 'console_preparations', {'reservation_id': row['id'], 'console_id': a['console_id'],
                                                'attempt_until': now + timedelta(days=rnd.choice([-1, 0, 400]),
                                                                                 minutes=rnd.choice([1, 45]))})
    for _ in range(rnd.randrange(0, 4)):
        start = minute(-60, 500)
        _try(conn, 'blackout_windows', {'console_id': rnd.choice(consoles)['id'], 'starts_at': start,
                                        'ends_at': start + timedelta(minutes=rnd.choice([15, 120, 600])),
                                        'kind': 'blocked', 'status': rnd.choice(['active', 'active', 'cancelled'])})
    if rnd.random() < 0.2:
        _try(conn, 'console_diagnostic_runs', {'console_id': rnd.choice(consoles)['id'], 'requested_by': users[0],
                                               'status': 'running', 'started_at': minute(-20, 40)})
    for i in range(rnd.randrange(0, 4)):
        _try(conn, 'price_packages', {'name': f'p{i}', 'minutes': rnd.choice([5, 10, 60]), 'price_cents': rnd.choice([10, 900]),
                                      'game_id': rnd.choice([None, rnd.choice(games)['id']]),
                                      'is_promotion': rnd.random() < 0.5, 'active': rnd.random() < 0.9})


def test_lote_igual_ao_jogo_a_jogo_em_cenarios_aleatorios(world):
    users = [make_user(f'dono{i}')['id'] for i in range(3)]
    statuses, waits = Counter(), set()
    for seed in range(SEEDS):
        try:
            with tx() as conn:
                _scenario(conn, random.Random(seed), world, users)
                games = all_(conn, "select * from games where status='published' order by title")
                batch = LiveBatch(conn, games)
                for game in games:
                    expected = catalog.game_live(conn, game)
                    assert catalog.game_live(conn, game, batch=batch) == expected, (seed, game['slug'])
                    consoles = scheduling.eligible_consoles(conn, game['id'])
                    assert batch.consoles(game['id']) == consoles, (seed, game['slug'])
                    assert batch.offers(game, consoles) == scheduling.offered_minutes(conn, game, consoles), seed
                    statuses[expected['status']] += 1
                    waits.add(expected.get('estimated_wait_minutes'))
                raise _Rollback
        except _Rollback:
            pass
    # Sem variedade a comparação não prova nada.
    assert set(statuses) >= {'available', 'unavailable', 'scheduled', 'queue_open', 'maintenance'}, statuses
    assert len(waits) > 15, waits


def test_consultas_nao_crescem_com_o_numero_de_jogos(world, monkeypatch):
    count = [0]
    original = psycopg.Cursor.execute

    def execute(self, *a, **kw):
        count[0] += 1
        return original(self, *a, **kw)

    def add_game(i):
        with tx() as conn:
            game = insert(conn, 'games', {'slug': f'extra-{i}', 'title': f'Extra {i}', 'status': 'published',
                                          'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
            insert(conn, 'game_platforms', {'game_id': game['id'], 'platform_id': world['platform']['id']})
            insert(conn, 'console_game_assignments', {'console_id': world['console']['id'], 'game_id': game['id'],
                                                      'starts_at': at(2, 8), 'ends_at': at(2, 10)})

    def queries(path):
        catalog.clear_card_cache()
        api = Api()
        monkeypatch.setattr(psycopg.Cursor, 'execute', execute)
        count[0] = 0
        assert api.get(path).status_code == 200
        monkeypatch.setattr(psycopg.Cursor, 'execute', original)
        return count[0]

    for path in ('/catalog/home', '/catalog/games'):
        before = queries(path)
        for i in range(6):
            add_game(f'{path[-4:]}-{i}')
        assert queries(path) == before, path
    with tx() as conn:
        assert one(conn, "select count(*) n from games where status='published'")['n'] == 13
