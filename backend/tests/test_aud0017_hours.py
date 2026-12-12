"""Testes de integração QA (AUD-0017 / Card #255) para PUT /owner/consoles/{console_id}/hours."""
import pytest

from app.core.db import all_, tx
from conftest import enrollment_payload, login, make_user


def _enrolled_owner_with_console(world):
    user = make_user('qa255_owner', roles=('owner',))
    api = login(user)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    cid = str(world['console']['id'])
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], cid))
    return api, cid


@pytest.mark.parametrize(
    'invalid_time',
    ['10:00+03:00', '10:00:30', '25:00', '10:75', 'abc'],
)
def test_put_owner_console_hours_rejects_invalid_payloads_with_422(world, invalid_time: str):
    api, cid = _enrolled_owner_with_console(world)

    ok = api.put(
        f'/owner/consoles/{cid}/hours',
        json={'hours': [{'weekday': 1, 'opens_at': '09:00', 'closes_at': '18:00'}]},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()['hours'] == [{'weekday': 1, 'opens_at': '09:00', 'closes_at': '18:00'}]

    resp_open = api.put(
        f'/owner/consoles/{cid}/hours',
        json={'hours': [{'weekday': 1, 'opens_at': invalid_time, 'closes_at': '18:00'}]},
    )
    assert resp_open.status_code == 422, f'{invalid_time} em opens_at retornou {resp_open.status_code}: {resp_open.text}'
    assert resp_open.json() == {'detail': 'Horário inválido (use HH:MM).', 'code': 'validation_error'}

    resp_close = api.put(
        f'/owner/consoles/{cid}/hours',
        json={'hours': [{'weekday': 1, 'opens_at': '09:00', 'closes_at': invalid_time}]},
    )
    assert resp_close.status_code == 422, f'{invalid_time} em closes_at retornou {resp_close.status_code}: {resp_close.text}'
    assert resp_close.json() == {'detail': 'Horário inválido (use HH:MM).', 'code': 'validation_error'}

    with tx() as conn:
        rows = all_(
            conn,
            "select weekday, to_char(opens_at, 'HH24:MI') opens_at, to_char(closes_at, 'HH24:MI') closes_at "
            'from console_operating_hours where console_id=%s order by weekday, opens_at',
            (cid,),
        )
    assert rows == [{'weekday': 1, 'opens_at': '09:00', 'closes_at': '18:00'}]
