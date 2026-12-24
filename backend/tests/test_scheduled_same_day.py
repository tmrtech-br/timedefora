"""Regra de dia atual (America/Fortaleza / Horário de Brasília) para reservas em horário fixo (mode='scheduled')."""
from datetime import datetime

from app.core import timeutil
from app.core.db import tx
from conftest import at, login, make_user, reserve


def _extend_assignment(world, ends_at, starts_at=None):
    with tx() as conn:
        if starts_at is not None:
            conn.execute('update console_game_assignments set starts_at=%s, ends_at=%s where id=%s',
                         (starts_at, ends_at, world['assignment']['id']))
        else:
            conn.execute('update console_game_assignments set ends_at=%s where id=%s',
                         (ends_at, world['assignment']['id']))


def _enable_per_minute():
    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('booking_rate_cents_per_minute', '100') "
                     "on conflict (key) do update set value='100'")


def test_scheduled_allows_today_and_caps_duration_at_end_of_day(world, freeze):
    _enable_per_minute()
    _extend_assignment(world, at(3, 10))
    freeze(at(2, 22, 0))
    api = login(make_user('jogador_hoje'))

    # Janela de disponibilidade exibida para horário fixo deve parar no fim do dia atual (00:00 do dia 3).
    detail = api.get('/catalog/games/gta-vi')
    assert detail.status_code == 200
    windows = detail.json()['availability']['consoles'][0]['scheduled_windows']
    assert len(windows) == 1
    assert timeutil.local(datetime.fromisoformat(windows[0]['ends_at'])) == at(3, 0)

    # duration_limit às 23:00 deve limitar a 60 min (até 00:00), não até 10:00 do dia seguinte.
    limit = api.get('/catalog/games/gta-vi/quote', params={
        'mode': 'scheduled',
        'minutes': 1,
        'start_at': at(2, 23).isoformat(),
        'duration_limit': 'true',
    })
    assert limit.status_code == 200
    assert limit.json()['max_minutes'] == 60

    # Reserva dentro do dia atual (23:00 -> 23:30) funciona.
    ok = reserve(api, world, 30, mode='scheduled', start_at=at(2, 23))
    assert ok.status_code == 201, ok.text


def test_scheduled_rejects_next_day_and_crossing_midnight(world, freeze):
    _enable_per_minute()
    _extend_assignment(world, at(3, 10))
    freeze(at(2, 22, 0))
    api = login(make_user('jogador_amanha'))

    # Cotação para o dia seguinte deve ser recusada.
    q_tomorrow = api.get('/catalog/games/gta-vi/quote', params={
        'mode': 'scheduled',
        'minutes': 30,
        'start_at': at(3, 8).isoformat(),
    })
    assert q_tomorrow.status_code == 200
    assert q_tomorrow.json()['available'] is False
    assert 'dia atual' in q_tomorrow.json()['message'].lower()

    # Criação de reserva para o dia seguinte deve ser recusada no servidor.
    r_tomorrow = reserve(api, world, 30, mode='scheduled', start_at=at(3, 8))
    assert r_tomorrow.status_code == 409
    assert 'dia atual' in r_tomorrow.json()['detail'].lower()

    # Cotação começando hoje (23:00) e terminando amanhã (01:00) deve ser recusada.
    q_cross = api.get('/catalog/games/gta-vi/quote', params={
        'mode': 'scheduled',
        'minutes': 120,
        'start_at': at(2, 23).isoformat(),
    })
    assert q_cross.status_code == 200
    assert q_cross.json()['available'] is False
    assert 'dia atual' in q_cross.json()['message'].lower()

    # Criação começando hoje e terminando amanhã deve ser recusada.
    r_cross = reserve(api, world, 120, mode='scheduled', start_at=at(2, 23))
    assert r_cross.status_code == 409
    assert 'dia atual' in r_cross.json()['detail'].lower()


def test_scheduled_day_without_availability_returns_zero(world, freeze):
    _enable_per_minute()
    _extend_assignment(world, at(3, 10), starts_at=at(3, 8))
    freeze(at(2, 7, 0))
    api = login(make_user('jogador_sem_disp'))

    detail = api.get('/catalog/games/gta-vi')
    assert detail.status_code == 200
    assert detail.json()['availability']['consoles'][0]['scheduled_windows'] == []

    limit = api.get('/catalog/games/gta-vi/quote', params={
        'mode': 'scheduled',
        'minutes': 1,
        'start_at': at(3, 8).isoformat(),
        'duration_limit': 'true',
    })
    assert limit.status_code == 200
    assert limit.json()['max_minutes'] == 0


def test_scheduled_respects_existing_reservations_and_current_time(world, freeze):
    _enable_per_minute()
    freeze(at(2, 8, 30))
    u1 = make_user('jogador_1')
    u2 = make_user('jogador_2')
    api1 = login(u1)
    api2 = login(u2)

    # Horário no passado é recusado.
    past = reserve(api1, world, 10, mode='scheduled', start_at=at(2, 8, 0))
    assert past.status_code == 409

    # Reserva existente às 09:00–09:30 bloqueia o limite e sobreposições.
    r1 = reserve(api1, world, 30, mode='scheduled', start_at=at(2, 9, 0))
    assert r1.status_code == 201, r1.text

    limit = api2.get('/catalog/games/gta-vi/quote', params={
        'mode': 'scheduled',
        'minutes': 1,
        'start_at': at(2, 8, 45).isoformat(),
        'duration_limit': 'true',
    })
    assert limit.status_code == 200
    assert limit.json()['max_minutes'] == 15

    overlap = reserve(api2, world, 30, mode='scheduled', start_at=at(2, 8, 45))
    assert overlap.status_code == 409


def test_scheduled_windows_follow_weekly_operating_hours(world, freeze):
    """Card 509: "Digitar início e fim" anunciava até 23:59 um console que funciona das 08:00 às 22:00."""
    _enable_per_minute()
    _extend_assignment(world, at(3, 10), starts_at=at(2, 0))
    freeze(at(2, 7, 0))
    weekday = at(2, 7).isoweekday() % 7  # 0=domingo
    with tx() as conn:
        for day, opens, closes in ((weekday, '08:00', '12:00'), (weekday, '13:00', '22:00'),
                                   ((weekday + 1) % 7, '00:00', '23:00')):
            conn.execute('insert into console_operating_hours(console_id, weekday, opens_at, closes_at) values (%s,%s,%s,%s)',
                         (world['console']['id'], day, opens, closes))
    api = login(make_user('jogador_horario'))

    windows = api.get('/catalog/games/gta-vi').json()['availability']['consoles'][0]['scheduled_windows']
    assert [(timeutil.local(datetime.fromisoformat(w['starts_at'])), timeutil.local(datetime.fromisoformat(w['ends_at'])))
            for w in windows] == [(at(2, 8), at(2, 12)), (at(2, 13), at(2, 22))]
