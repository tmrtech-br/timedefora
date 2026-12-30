"""Card 597 S2b: isolamento e segurança do Pix na API real."""
from datetime import timedelta

import pyotp

from app.core import timeutil
from app.core.db import one, tx
from conftest import admin_api, enrollment_payload, login, make_user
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


def test_pix_two_users_and_owner_streamer(world, freeze):
    admin, _ = admin_api('pix_admin_s2b')
    outsider = login(make_user('pix_sem_vinculo'))
    assert outsider.post('/me/mfa/setup').status_code == 403
    first, first_user, a = _linked(admin, 'pix_primeiro')
    second, second_user, b = _linked(admin, 'pix_segundo')
    owner, owner_user, c = _linked(admin, 'pix_proprietario')
    with tx() as conn:
        conn.execute("insert into role_assignments(user_id,role_id) select %s,id from roles where code='owner'", (owner_user['id'],))
    c = login(owner_user)
    policy = c.get('/owner/terms').json()
    assert c.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    owner_key = 'donox@example.test'
    owner_saved = c.put('/owner/payout-destination', json={
        'kind': 'pix', 'pix_key': owner_key, 'current_password': 'SenhaForte123'})
    assert owner_saved.status_code == 200
    assert owner_key not in owner_saved.text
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
    assert a.put('/streamer/pix', json=_body('novaa@example.test')).json()['code'] == 'mfa_cooldown'
    freeze(timeutil.now() + timedelta(hours=25))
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
        assert result['same_as_owner_pix'] is (True if api is c else None)
        fetched = api.get('/streamer/pix')
        assert fetched.json()['same_as_owner_pix'] is (True if api is c else None)
        assert key not in fetched.text
        access = api.get('/streamer/access')
        assert access.json()['has_pix'] and access.json()['pix_masked'] == '••••st'
        assert access.json()['same_as_owner_pix'] is (True if api is c else None)
        assert key not in access.text
    different = 'outro@example.test'  # Mesma máscara do destino do proprietário.
    changed = c.put('/streamer/pix', json=_body(different))
    assert changed.status_code == 200 and changed.json()['same_as_owner_pix'] is False
    for response in (changed, c.get('/streamer/pix'), c.get('/streamer/access')):
        assert response.json()['same_as_owner_pix'] is False
        assert response.json()['pix_masked'] == '••••st'
        assert owner_key not in response.text and different not in response.text
    assert b.get('/streamer/pix').json() == old_b
    with tx() as conn:
        rows = conn.execute("select record_id, details::text details from audit_logs where action='streamer.pix_changed'").fetchall()
        assert {str(r['record_id']) for r in rows} == {str(first['id']), str(owner['id'])}
        assert 'novaa@example.test' not in str(rows)
        assert one(conn, 'select destination_masked from streamers where id=%s', (second['id'],))['destination_masked'] == old_b['pix_masked']
        conn.execute("update streamers set status='archived' where id=%s", (first['id'],))
    assert a.put('/streamer/pix', json=_body('outra@example.test')).status_code == 403


def test_code_by_email_is_single_use_and_attempts_limited(world, freeze):
    import re
    from app.services import notifications
    from test_card597_streamer_s1 import _mail
    admin, _ = admin_api('pix_codigo_admin')
    streamer, user, api = _linked(admin, 'pix_codigo')
    assert _accept(api).status_code == 200
    _mfa(api)
    freeze(timeutil.now() + timedelta(hours=25))
    with tx() as conn:
        conn.execute('update users set password_hash=null where id=%s', (user['id'],))
    assert api.post('/streamer/pix/confirmation').status_code == 200
    notifications.process_deliveries()
    code = re.search(r'\b\d{8}\b', _mail(user['email'])).group()
    payload = {'pix_key_type': 'email', 'pix_key': 'codigo@example.test', 'confirmation_code': code}
    saved = api.put('/streamer/pix', json=payload)
    assert saved.status_code == 200, saved.text
    reused = api.put('/streamer/pix', json=payload)
    assert (reused.status_code, reused.json()['code']) == (403, 'invalid_confirmation')
    for _ in range(3):
        wrong = api.put('/streamer/pix', json={**payload, 'confirmation_code': '00000000'})
        assert (wrong.status_code, wrong.json()['code']) == (403, 'invalid_confirmation')
    limited = api.put('/streamer/pix', json=payload)
    assert (limited.status_code, limited.json()['code']) == (429, 'rate_limited')


def test_pix_update_works_when_stripe_required_but_inactive(world, freeze, monkeypatch):
    from app.services import streamers, stripe_readiness
    from test_card499_streamers import _coupon
    admin, _ = admin_api('pix_stripe_admin')
    streamer, user, api = _linked(admin, 'pix_stripe')
    assert _accept(api).status_code == 200
    assert _coupon(admin, streamer, code='PIXSTRIPE').status_code == 201
    _mfa(api)
    freeze(timeutil.now() + timedelta(hours=25))
    monkeypatch.setattr(stripe_readiness, 'required', lambda conn, uid: True)
    def unavailable(*args, **kwargs):
        raise AssertionError('A troca Pix não pode exigir Stripe')
    monkeypatch.setattr(streamers, '_require_receiving', unavailable)
    result = api.put('/streamer/pix', json=_body('alterado@example.test'))
    assert result.status_code == 200, result.text


def test_pay_rejects_same_mask_after_key_change(world):
    admin, _ = admin_api('pix_repassa_admin')
    streamer, user, api = _linked(admin, 'pix_repassa')
    detail = admin.get(f"/admin/streamers/{streamer['id']}").json()
    changed = admin.patch(f"/admin/streamers/{streamer['id']}",
                          json={'pix_key_type': 'email', 'pix_key': 'outra@exemplo.com'})
    assert changed.status_code == 200, changed.text
    fresh = admin.get(f"/admin/streamers/{streamer['id']}").json()
    assert detail['destination_masked'] == fresh['destination_masked']
    assert detail['pix_updated_at'] != fresh['pix_updated_at']
    payload = {'expected_amount_cents': 100, 'expected_pix_updated_at': detail['pix_updated_at'],
               'idempotency_key': 'pix-mudou-0001'}
    stale = admin.post(f"/admin/streamers/{streamer['id']}/payouts", json=payload)
    assert (stale.status_code, stale.json()['code']) == (409, 'destination_changed')
    current = admin.post(f"/admin/streamers/{streamer['id']}/payouts",
                         json={**payload, 'expected_pix_updated_at': fresh['pix_updated_at']})
    assert (current.status_code, current.json()['code']) == (409, 'nothing_to_pay')
