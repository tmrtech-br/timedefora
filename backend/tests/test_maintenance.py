"""Testes da programação e alteração do período de manutenção do sistema."""
from datetime import timedelta, timezone

from conftest import admin_api, at

MSG_END_BEFORE_START = 'A data e hora final não podem ser anteriores à data e hora inicial.'


def test_rejects_end_before_start_same_day(freeze):
    freeze(at(2, 10, 0))
    api, _ = admin_api()

    r = api.put('/admin/maintenance', json={
        'starts_at': at(2, 14, 0).isoformat(),
        'ends_at': at(2, 13, 30).isoformat(),
        'message': 'Manutenção programada',
    })

    assert r.status_code == 422
    assert r.json()['detail'] == MSG_END_BEFORE_START
    assert api.get('/maintenance').json()['state'] == 'off'


def test_rejects_end_date_before_start_date(freeze):
    freeze(at(2, 10, 0))
    api, _ = admin_api()

    r = api.put('/admin/maintenance', json={
        'starts_at': at(5, 10, 0).isoformat(),
        'ends_at': at(4, 22, 0).isoformat(),
        'message': 'Manutenção programada',
    })

    assert r.status_code == 422
    assert r.json()['detail'] == MSG_END_BEFORE_START

    # Mesmo comparando fusos diferentes, a comparação ocorre no mesmo instante/fuso.
    ends_utc_earlier = at(5, 9, 59).astimezone(timezone.utc)
    r_tz = api.put('/admin/maintenance', json={
        'starts_at': at(5, 10, 0).isoformat(),
        'ends_at': ends_utc_earlier.isoformat(),
        'message': 'Manutenção programada',
    })

    assert r_tz.status_code == 422
    assert r_tz.json()['detail'] == MSG_END_BEFORE_START


def test_allows_valid_period_across_different_days(freeze):
    freeze(at(2, 10, 0))
    api, _ = admin_api()

    starts = at(2, 23, 0)
    ends = at(3, 2, 0)
    r = api.put('/admin/maintenance', json={
        'starts_at': starts.isoformat(),
        'ends_at': ends.isoformat(),
        'message': 'Manutenção na madrugada',
    })

    assert r.status_code == 200, r.text
    body = r.json()
    assert body['state'] == 'scheduled'
    assert body['starts_at'] == starts.isoformat()
    assert body['ends_at'] == ends.isoformat()


def test_edit_existing_scheduled_maintenance(freeze):
    freeze(at(2, 10, 0))
    api, _ = admin_api()

    starts = at(2, 14, 0)
    r_create = api.put('/admin/maintenance', json={
        'starts_at': starts.isoformat(),
        'ends_at': at(2, 16, 0).isoformat(),
        'message': 'Manutenção inicial',
    })
    assert r_create.status_code == 200, r_create.text

    # Tentar editar para término anterior ao início no mesmo dia.
    r_same_day = api.patch('/admin/maintenance', json={
        'ends_at': (starts - timedelta(minutes=15)).isoformat(),
        'message': 'Manutenção inicial',
    })
    assert r_same_day.status_code == 422
    assert r_same_day.json()['detail'] == MSG_END_BEFORE_START

    # Tentar editar para data anterior ao início.
    r_prev_day = api.patch('/admin/maintenance', json={
        'ends_at': at(1, 20, 0).isoformat(),
        'message': 'Manutenção inicial',
    })
    assert r_prev_day.status_code == 422
    assert r_prev_day.json()['detail'] == MSG_END_BEFORE_START

    # Edição válida estendendo para o dia seguinte.
    new_end = at(3, 1, 0)
    r_ok = api.patch('/admin/maintenance', json={
        'ends_at': new_end.isoformat(),
        'message': 'Manutenção estendida',
    })
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body['state'] == 'scheduled'
    assert body['starts_at'] == starts.isoformat()
    assert body['ends_at'] == new_end.isoformat()
    assert body['message'] == 'Manutenção estendida'
