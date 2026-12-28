"""Card 590: disponibilidade por console em lote dá resposta idêntica e elimina N+1 por console e pacote."""
import json
import random
from collections import Counter
from datetime import time, timedelta

import psycopg
import pytest

from app.core import timeutil
from app.core.db import all_, insert, tx
from app.services import catalog, scheduling
from app.services.catalog_batch import LiveBatch
from conftest import Api, at, login, make_user, pay, reserve

DETAIL = '/catalog/games/gta-vi'


class _Rollback(Exception):
    pass


def _try(conn, table, row):
    try:
        with conn.transaction():
            return insert(conn, table, row)
    except psycopg.Error:
        return None


def _setting(conn, key, value):
    conn.execute(
        '''insert into global_settings(key, value) values (%s,%s)
           on conflict (key) do update set value=excluded.value''',
        (key, json.dumps(value)),
    )


def _random_scenario(conn, rnd, world, users):
    now = at(2, 7)
    minute = lambda low, high: now + timedelta(minutes=rnd.randrange(low, high, 5))
    _setting(conn, 'setup_minutes', rnd.choice([0, 2, 10]))
    _setting(conn, 'join_bonus_seconds', rnd.choice([0, 15]))
    _setting(conn, 'queue_lead_minutes', rnd.choice([0, 5, 30]))
    _setting(conn, 'scheduled_lead_minutes', rnd.choice([5, 15]))
    _setting(conn, 'booking_rate_cents_per_minute', rnd.choice([0, 0, 50]))
    conn.execute(
        'update console_agents set max_simultaneous_consoles=%s where id=%s',
        (rnd.choice([1, 1, 2, 5]), world['agent']['id']),
    )
    if rnd.random() < 0.2:
        starts = minute(-60, 180)
        _setting(conn, 'system_maintenance', {
            'starts_at': starts.isoformat(),
            'ends_at': (starts + timedelta(minutes=rnd.choice([30, 120]))).isoformat(),
            'immediate': rnd.random() < 0.3,
            'message': 'Manutenção de teste',
        })

    platform = world['platform']['id']
    consoles = [world['console']]
    for i in range(rnd.randrange(0, 4)):
        agent = world['agent']['id'] if rnd.random() < 0.75 else None
        owner = rnd.choice([None, None, users[0], users[1]])
        console = insert(conn, 'consoles', {
            'code': f'PS5-M{i + 2:02d}', 'name': f'Console {i + 2}', 'platform_id': platform,
            'status': rnd.choice(['online', 'online', 'online', 'maintenance', 'offline']),
            'agent_id': agent, 'owner_user_id': owner,
        })
        insert(conn, 'console_connection_configs', {
            'console_id': console['id'], 'method': 'simulated', 'agent_id': agent,
            'connection_status': 'online', 'validated_at': now,
            'video_validated_at': now, 'audio_validated_at': now,
            'control_validated_at': now, 'heartbeat_validated_at': now,
        })
        conn.execute('update consoles set is_published=true where id=%s', (console['id'],))
        if owner:
            _try(conn, 'owner_console_rates', {
                'console_id': console['id'],
                'min_minutes': rnd.choice([10, 15, 30]),
                'max_minutes': rnd.choice([60, 120, 180]),
                'rate_unit': rnd.choice(['minute', 'hour']),
                'rate_cents': rnd.choice([100, 3000, 6000]),
                'paused': rnd.random() < 0.2,
            })
        consoles.append(console)

    if len(consoles) >= 3 and rnd.random() < 0.2:
        try:
            with conn.transaction():
                conn.execute(
                    '''update consoles set physical_device_id=
                       (select physical_device_id from consoles where id=%s) where id=%s''',
                    (consoles[1]['id'], consoles[2]['id']),
                )
        except psycopg.Error:
            pass

    for console in consoles:
        if rnd.random() < 0.25:
            start = minute(-120, 300)
            conn.execute(
                'update consoles set operating_starts_at=%s, operating_ends_at=%s where id=%s',
                (start, start + timedelta(minutes=rnd.choice([30, 180, 900])), console['id']),
            )
        if rnd.random() < 0.35:
            for weekday in range(7):
                if rnd.random() < 0.85:
                    opens = rnd.choice([6, 8, 12])
                    _try(conn, 'console_operating_hours', {
                        'console_id': console['id'], 'weekday': weekday,
                        'opens_at': time(opens), 'closes_at': time(opens + rnd.choice([2, 6, 10])),
                    })

    other_game = insert(conn, 'games', {
        'slug': 'outro-590', 'title': 'Outro 590', 'status': 'published', 'is_demo': True,
        'min_minutes': 10, 'max_minutes': 120,
    })
    insert(conn, 'game_platforms', {'game_id': other_game['id'], 'platform_id': platform})
    games = [world['game'], other_game]

    assignments = []
    for console in consoles:
        for game in games:
            for _ in range(rnd.choice([0, 1, 1, 2])):
                start = minute(-180, 600)
                row = _try(conn, 'console_game_assignments', {
                    'console_id': console['id'], 'game_id': game['id'], 'starts_at': start,
                    'ends_at': start + timedelta(minutes=rnd.choice([20, 90, 300, 2000])),
                    'status': rnd.choice(['active'] * 8 + ['cancelled']),
                })
                if row:
                    assignments.append(row)

    for _ in range(rnd.randrange(0, 12)):
        if not assignments:
            break
        a = rnd.choice(assignments)
        start = minute(-30, 360)
        end = start + timedelta(minutes=rnd.choice([10, 30, 60]))
        status = rnd.choice(['confirmed', 'confirmed', 'active', 'pending_payment', 'cancelled'])
        row = _try(conn, 'reservations', {
            'code': f'Q{rnd.randrange(10 ** 9)}', 'user_id': rnd.choice(users), 'game_id': a['game_id'],
            'console_id': a['console_id'], 'assignment_id': a['id'], 'mode': 'queue', 'minutes': 10,
            'starts_at': start, 'ends_at': end, 'blocked_until': end + timedelta(minutes=rnd.choice([0, 5])),
            'status': status, 'price_cents': 100, 'discount_cents': 0, 'total_cents': 100,
            'hold_expires_at': minute(-30, 60) if status == 'pending_payment' else None,
        })
        if not row:
            continue
        if rnd.random() < 0.25:
            _try(conn, 'game_sessions', {
                'reservation_id': row['id'], 'user_id': row['user_id'], 'console_id': a['console_id'],
                'status': rnd.choice(['ready', 'active', 'ended']), 'adapter_method': 'simulated',
                'contract_starts_at': start, 'contract_ends_at': end,
            })
        if rnd.random() < 0.15:
            _try(conn, 'console_preparations', {
                'reservation_id': row['id'], 'console_id': a['console_id'],
                'attempt_until': now + timedelta(minutes=rnd.choice([-10, 5, 30])),
            })

    for _ in range(rnd.randrange(0, 4)):
        start = minute(-60, 240)
        _try(conn, 'blackout_windows', {
            'console_id': rnd.choice(consoles)['id'], 'starts_at': start,
            'ends_at': start + timedelta(minutes=rnd.choice([30, 120, 400])),
            'kind': 'blocked', 'status': rnd.choice(['active', 'active', 'cancelled']),
        })

    if rnd.random() < 0.2:
        _try(conn, 'console_diagnostic_runs', {
            'console_id': rnd.choice(consoles)['id'], 'requested_by': users[0],
            'status': 'running', 'started_at': minute(-15, 20),
        })

    for i in range(rnd.randrange(0, 6)):
        local_band = rnd.choice([None, (time(6, 0), time(12, 0)), (time(12, 0), time(20, 0))])
        vf = minute(-120, 120) if rnd.random() < 0.3 else None
        vu = (vf or now) + timedelta(minutes=rnd.choice([30, 300, 1500])) if rnd.random() < 0.3 else None
        _try(conn, 'price_packages', {
            'name': f'pkg-{i}',
            'minutes': rnd.choice([10, 20, 30, 60, 120]),
            'price_cents': rnd.choice([500, 1500, 3000, 4500]),
            'game_id': rnd.choice([None, world['game']['id'], other_game['id']]),
            'console_id': rnd.choice([None, None, rnd.choice(consoles)['id']]),
            'platform_id': rnd.choice([None, platform]),
            'valid_from': vf,
            'valid_until': vu,
            'local_start_time': local_band[0] if local_band else None,
            'local_end_time': local_band[1] if local_band else None,
            'is_promotion': rnd.random() < 0.4,
            'active': rnd.random() < 0.9,
        })


def test_availability_summary_lote_identico_ao_original_em_cenarios_aleatorios(world):
    """Prova equivalência byte a byte de `availability_summary` (batch=None vs batch=LiveBatch)."""
    users = [make_user(f'eq590_{i}')['id'] for i in range(3)]
    states = Counter()
    had_packages = had_owner = had_queue = had_blackout_off = 0

    for seed in range(90):
        try:
            with tx() as conn:
                rnd = random.Random(seed)
                _random_scenario(conn, rnd, world, users)
                game = all_(conn, "select * from games where slug='gta-vi'")[0]
                viewer = rnd.choice([None, users[0], users[1]])
                target_date = rnd.choice([None, at(2, 7).date(), at(3, 7).date()])

                scheduling.clear_availability_cache()
                expected = scheduling.availability_summary(
                    conn, game, viewer_id=viewer, target_date=target_date, batch=None,
                )
                scheduling.clear_availability_cache()
                batch = LiveBatch(conn, [game], include_detail=True)
                # Exercita também o compartilhamento após `catalog.card(..., batch=batch)`.
                catalog.clear_card_cache()
                catalog.card(conn, game, batch=batch)
                offers = batch.offers(game, batch.consoles(game['id']))
                got = scheduling.availability_summary(
                    conn, game, offers=offers, viewer_id=viewer, target_date=target_date, batch=batch,
                )
                assert got == expected, f'Divergência no seed={seed}'

                for c in expected['consoles']:
                    states[c['now_status']['state']] += 1
                    had_packages += bool(c['packages'])
                    had_owner += c['owner_label'] != 'Time de Fora'
                    had_queue += bool(c['queue'])
                    if c['now_status']['state'] == 'off':
                        had_blackout_off += 1
                raise _Rollback
        except _Rollback:
            pass

    assert set(states) >= {'free', 'busy', 'off'}, states
    assert had_packages > 10 and had_owner > 5 and had_queue > 5 and had_blackout_off > 5


def _more_consoles_with_owner(world, *, platform_extra=2, with_owner=True, with_packages=True):
    owner = make_user('dono590', roles=('client', 'owner')) if with_owner else None
    with tx() as conn:
        now = timeutil.now()
        if with_packages:
            for mins, price in [(60, 6000), (120, 12000), (180, 18000)]:
                insert(conn, 'price_packages', {'name': f'{mins} min', 'minutes': mins, 'price_cents': price})
        for i in range(platform_extra):
            c = insert(conn, 'consoles', {
                'code': f'PS5-P590-{i}', 'name': f'PS5 Plataforma {i}', 'platform_id': world['platform']['id'],
                'status': 'online', 'agent_id': world['agent']['id'],
            })
            insert(conn, 'console_connection_configs', {
                'console_id': c['id'], 'method': 'simulated', 'agent_id': world['agent']['id'],
                'connection_status': 'online', 'validated_at': now, 'video_validated_at': now,
                'audio_validated_at': now, 'control_validated_at': now, 'heartbeat_validated_at': now,
            })
            conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
            insert(conn, 'console_game_assignments', {
                'console_id': c['id'], 'game_id': world['game']['id'],
                'starts_at': at(2, 8), 'ends_at': at(2, 20),
            })
        if owner:
            c = insert(conn, 'consoles', {
                'code': 'PS5-D590-0', 'name': 'PS5 Proprietário', 'platform_id': world['platform']['id'],
                'status': 'online', 'agent_id': world['agent']['id'], 'owner_user_id': owner['id'],
            })
            insert(conn, 'console_connection_configs', {
                'console_id': c['id'], 'method': 'simulated', 'agent_id': world['agent']['id'],
                'connection_status': 'online', 'validated_at': now, 'video_validated_at': now,
                'audio_validated_at': now, 'control_validated_at': now, 'heartbeat_validated_at': now,
            })
            conn.execute('update consoles set is_published=true where id=%s', (c['id'],))
            insert(conn, 'owner_console_rates', {
                'console_id': c['id'], 'min_minutes': 10, 'max_minutes': 120,
                'rate_unit': 'hour', 'rate_cents': 6000, 'paused': False,
            })
            insert(conn, 'console_game_assignments', {
                'console_id': c['id'], 'game_id': world['game']['id'],
                'starts_at': at(2, 8), 'ends_at': at(2, 20),
            })


def _call_detail(client, monkeypatch, url):
    catalog.clear_card_cache()
    scheduling.clear_availability_cache()
    count = [0]
    original = psycopg.Cursor.execute

    def counted(self, *a, **kw):
        count[0] += 1
        return original(self, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(psycopg.Cursor, 'execute', counted)
        resp = client.get(url)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    data['availability'].pop('server_time')
    return data, count[0]


def test_detalhe_elimina_n_mais_1_em_availability_summary(world, monkeypatch):
    """Com 4 consoles (3 plataforma + 1 proprietário), o detalhe fica em contagem fixa de consultas."""
    _more_consoles_with_owner(world, platform_extra=2, with_owner=True, with_packages=True)
    client = login(make_user('perf590'))
    url = DETAIL + '?date=' + at(2, 8).date().isoformat()

    # Caminho antigo em `availability_summary` (força batch=None).
    orig_avail = scheduling.availability_summary
    with monkeypatch.context() as m:
        m.setattr(scheduling, 'availability_summary', lambda *a, **kw: orig_avail(*a, **{**kw, 'batch': None}))
        old_data, old_queries = _call_detail(client, monkeypatch, url)

    new_data, new_queries = _call_detail(client, monkeypatch, url)
    assert new_data == old_data
    assert len(new_data['availability']['consoles']) == 4
    # Antes: N+1 por console + N*M em price_packages (>90 consultas). Depois: contagem fixa (<=25).
    assert old_queries >= 90, old_queries
    assert new_queries <= 25, (old_queries, new_queries)


def test_availability_summary_nao_faz_consultas_extras_apos_card_frio(world, monkeypatch):
    """Após `catalog.card(..., batch=batch)` no detalhe frio, `availability_summary` faz 0 consultas."""
    _more_consoles_with_owner(world, platform_extra=2, with_owner=True, with_packages=True)
    with tx() as conn:
        game = all_(conn, "select * from games where slug='gta-vi'")[0]
        catalog.clear_card_cache()
        scheduling.clear_availability_cache()
        batch = LiveBatch(conn, [game], include_detail=True)
        catalog.card(conn, game, batch=batch)
        offers = batch.offers(game, batch.consoles(game['id']))
        avail_queries = [0]
        original = psycopg.Cursor.execute

        def counted(self, *a, **kw):
            avail_queries[0] += 1
            return original(self, *a, **kw)

        with monkeypatch.context() as m:
            m.setattr(psycopg.Cursor, 'execute', counted)
            got = scheduling.availability_summary(conn, game, offers=offers, offer_key=(), batch=batch)
        assert avail_queries[0] == 0, avail_queries[0]
        assert len(got['consoles']) == 4


def test_detalhe_stream_e_favorito_e_politica_identicos_ao_antigo(world, monkeypatch):
    """Confere `public_stream`, `is_favorite`, `cancellation_policy` (com/sem placeholder IA) e `cancellation_accepted`."""
    user = make_user('stream590')
    client = login(user)
    with tx() as conn:
        conn.execute('update games set stream_rights_allowed=true where id=%s', (world['game']['id'],))
        insert(conn, 'streaming_channels', {
            'game_id': world['game']['id'], 'provider': 'twitch', 'channel_name': 'timedefora', 'status': 'live',
        })
        insert(conn, 'favorites', {'user_id': user['id'], 'game_id': world['game']['id']})
    r = reserve(client, world, 10)
    assert r.status_code == 201 and pay(client, r.json()['id']).status_code == 200

    orig_avail = scheduling.availability_summary
    with monkeypatch.context() as m:
        m.setattr(scheduling, 'availability_summary', lambda *a, **kw: orig_avail(*a, **{**kw, 'batch': None}))
        old_data, _ = _call_detail(client, monkeypatch, DETAIL)
    new_data, _ = _call_detail(client, monkeypatch, DETAIL)
    assert new_data == old_data
    assert new_data['is_favorite'] is True
    assert new_data['cancellation_accepted'] is True
    assert new_data['public_stream'] is not None and new_data['public_stream']['channel_name'] == 'timedefora'
