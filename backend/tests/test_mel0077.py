"""MEL-0077: publicação do console de proprietário exige internet mínima."""
import pytest

from app.core import timeutil
from app.core.db import one, tx
from conftest import add_pix, admin_api
from test_card473_publicar_exige_pix import _owner_console


@pytest.mark.parametrize('download,upload,tested,allowed', [
    (None, None, False, False),
    (100, 50, False, False),
    (49.9, 15, True, False),
    (50, 14.9, True, False),
    (50, 15, True, True),
])
def test_publish_enforces_owner_network(world, download, upload, tested, allowed):
    # Só o proprietário publica o console dele; as rotas da equipe recusam (test_proprietario_somente_leitura).
    owner, user, cid = _owner_console(world, 'network_owner')
    with tx() as conn:
        conn.execute('''update consoles set network_download_mbps=%s, network_upload_mbps=%s, network_tested_at=%s
                        where id=%s''', (download, upload, timeutil.now() if tested else None, cid))
        add_pix(conn, user['id'])
    response = owner.post(f'/owner/consoles/{cid}/publish')
    assert response.status_code == (200 if allowed else 409), response.text
    if not allowed:
        assert response.json()['code'] == 'network_too_slow'
        assert '50 Mbps' in response.json()['detail'] and '15 Mbps' in response.json()['detail']
        assert 'aba Teste de internet' in response.json()['detail']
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
