"""MEL-0077: publicação administrativa exige internet mínima do proprietário."""
import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from conftest import add_pix, admin_api, make_user


@pytest.mark.parametrize('route', ['consoles', 'console-onboardings'])
@pytest.mark.parametrize('download,upload,tested,allowed', [
    (None, None, False, False),
    (100, 50, False, False),
    (49.9, 15, True, False),
    (50, 14.9, True, False),
    (50, 15, True, True),
])
def test_direct_admin_api_enforces_owner_network(world, route, download, upload, tested, allowed):
    api, _ = admin_api()
    owner = make_user('network_owner', roles=('owner',))
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('''update consoles set is_published=false, agent_capacity_released=true, owner_user_id=%s,
                        network_download_mbps=%s, network_upload_mbps=%s, network_tested_at=%s where id=%s''',
                     (owner['id'], download, upload, timeutil.now() if tested else None, cid))
        insert(conn, 'owner_console_rates', {'console_id': cid, 'min_minutes': 10, 'max_minutes': 120,
                                             'rate_unit': 'minute', 'rate_cents': 100})
        add_pix(conn, owner['id'])
    response = api.post(f'/admin/{route}/{cid}/publish')
    assert response.status_code == (200 if allowed else 409), response.text
    if allowed:
        assert response.json()['is_published'] is True
    else:
        assert response.json()['code'] == 'network_too_slow'
        assert '50 Mbps' in response.json()['detail'] and '15 Mbps' in response.json()['detail']
    with tx() as conn:
        console = one(conn, 'select is_published, agent_capacity_released from consoles where id=%s', (cid,))
        assert console['is_published'] is allowed
        assert console['agent_capacity_released'] is (not allowed)


@pytest.mark.parametrize('route', ['consoles', 'console-onboardings'])
def test_house_console_can_publish_without_network_test(world, route):
    api, _ = admin_api()
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update consoles set is_published=false where id=%s', (cid,))
    response = api.post(f'/admin/{route}/{cid}/publish')
    assert response.status_code == 200, response.text
    assert response.json()['is_published'] is True
