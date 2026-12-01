"""MFA na visão do proprietário e preservação do acesso do titular via HTTP."""
from conftest import admin_api, login, make_user


def test_superadmin_owner_view_requires_enabled_and_verified_mfa():
    owner = make_user('seg_portal_owner', roles=('owner',))
    owner_api = login(owner)
    headers = {'X-View-Owner': str(owner['id'])}
    no_factor = login(make_user('seg_portal_no_mfa', roles=('superadmin',)))
    response = no_factor.get('/owner/terms', headers=headers)
    assert response.status_code == 403 and response.json()['code'] == 'mfa_setup_required'
    verified, staff = admin_api('seg_portal_verified')
    pending = login(staff)
    response = pending.get('/owner/terms', headers=headers)
    assert response.status_code == 403 and response.json()['code'] == 'mfa_required'
    assert verified.get('/owner/terms', headers=headers).status_code == 200
    terms = owner_api.get('/owner/terms')
    assert terms.status_code == 200
    enrollment = {'policy_version_id': terms.json()['id'], 'accepted': True}
    assert verified.post('/owner/enrollment', json=enrollment, headers=headers).status_code == 403
    assert owner_api.post('/owner/enrollment', json=enrollment).status_code == 200
