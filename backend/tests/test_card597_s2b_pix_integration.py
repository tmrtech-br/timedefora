"""Card 597 S2b: isolamento e segurança do Pix na API real."""
import pyotp

from app.core import timeutil
from app.core.db import one, tx
from conftest import admin_api, login, make_user
from test_card597_streamer_s1 import _accept, _linked


def _mfa(api):
    response = api.post('/me/mfa/setup')
    assert response.status_code == 200, response.text
    code = pyotp.TOTP(response.json()['secret']).at(timeutil.now())
    response = api.post('/me/mfa/confirm', json={'code': code})
    assert response.status_code == 200, response.text
    return response.json()['recovery_codes'][0]


def _body(key):
    return {'pix_key_type': 'email', 'pix_key': key, 'current_password': 'SenhaForte123'}


def test_pix_two_users_and_owner_streamer(world):
    admin, _ = admin_api('pix_admin_s2b')
    outsider = login(make_user('pix_sem_vinculo'))
    assert outsider.post('/me/mfa/setup').status_code == 403
    first, first_user, a = _linked(admin, 'pix_primeiro')
    second, second_user, b = _linked(admin, 'pix_segundo')
    owner, owner_user, c = _linked(admin, 'pix_proprietario')
    with tx() as conn:
        conn.execute("insert into role_assignments(user_id,role_id) select %s,id from roles where code='owner'", (owner_user['id'],))
    c = login(owner_user)
    assert a.put('/streamer/pix', json=_body('novaa@example.test')).json()['code'] == 'terms_required'
    for api in (a, b, c):
        assert _accept(api).status_code == 200
    assert a.put('/streamer/pix', json=_body('novaa@example.test')).json()['code'] == 'mfa_required'
    recovery_a = _mfa(a)
    for api in (b, c):
        _mfa(api)
    a = login(first_user)
    assert a.put('/streamer/pix', json=_body('novaa@example.test')).json()['code'] == 'mfa_required'
    verified = a.post('/auth/mfa/verify', json={'code': recovery_a})
    assert verified.status_code == 200, verified.text
    bad = a.put('/streamer/pix', json=_body('invalido'))
    assert (bad.status_code, bad.json()['code']) == (422, 'invalid_pix_key')
    wrong = a.put('/streamer/pix', json={**_body('novaa@example.test'), 'current_password': 'incorreta'})
    assert (wrong.status_code, wrong.json()['code']) == (403, 'invalid_password')
    old_b = b.get('/streamer/pix').json()
    for api, key in ((a, 'novaa@example.test'), (c, 'donox@example.test')):
        response = api.put('/streamer/pix', json=_body(key))
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['has_pix'] and result['pix_key_type'] == 'email' and result['updated_at']
        assert result['pix_masked'] == '••••st' and key not in response.text
        access = api.get('/streamer/access')
        assert access.json()['has_pix'] and access.json()['pix_masked'] == '••••st'
        assert key not in access.text
    assert b.get('/streamer/pix').json() == old_b
    with tx() as conn:
        rows = conn.execute("select record_id, details::text details from audit_logs where action='streamer.pix_changed'").fetchall()
        assert {str(r['record_id']) for r in rows} == {str(first['id']), str(owner['id'])}
        assert 'novaa@example.test' not in str(rows)
        assert one(conn, 'select destination_masked from streamers where id=%s', (second['id'],))['destination_masked'] == old_b['pix_masked']
        conn.execute("update streamers set status='archived' where id=%s", (first['id'],))
    assert a.put('/streamer/pix', json=_body('outra@example.test')).status_code == 403
