"""AUD-016: o teste de internet do proprietário vale por 30 dias para publicar e republicar."""
from datetime import timedelta

import pytest

from app.core import timeutil
from app.core.db import one, tx
from app.services import console_profiles as profiles
from conftest import add_pix, login
from test_card473_publicar_exige_pix import _owner_console, _published

MEASURE = {'download_mbps': 100, 'upload_mbps': 50, 'latency_ms': 20}


def _tested_console(username):
    """Console pronto para publicar, com o teste de internet gravado pela própria rota, agora."""
    def build(world):
        owner, user, cid = _owner_console(world, username)
        with tx() as conn:
            add_pix(conn, user['id'])
            # O período do jogo precisa continuar valendo depois de avançar o relógio.
            conn.execute("update console_game_assignments set ends_at=ends_at+interval '60 days' where console_id=%s", (cid,))
        assert owner.post(f'/owner/consoles/{cid}/network-test', json=MEASURE).status_code == 200
        return owner, user, cid
    return build


def _advance(user, delta):
    """Avança o relógio e entra de novo (a sessão de login vence junto)."""
    timeutil.set_now(timeutil.now() + delta)
    return login(user)


@pytest.mark.parametrize('age', [timedelta(days=29), timedelta(days=30)])
def test_network_test_within_30_days_still_publishes(world, age):
    _, user, cid = _tested_console('rede_recente')(world)
    owner = _advance(user, age)
    network = owner.get(f'/owner/consoles/{cid}/review').json()['network']
    assert network['passed'] is True and network['expired'] is False
    response = owner.post(f'/owner/consoles/{cid}/publish')
    assert response.status_code == 200, response.text


def test_expired_network_test_blocks_publication_until_retested(world):
    _, user, cid = _tested_console('rede_vencida')(world)
    owner = _advance(user, timedelta(days=31))

    network = owner.get(f'/owner/consoles/{cid}/review').json()['network']
    assert network['passed'] is False and network['expired'] is True and network['max_age_days'] == 30
    refused = owner.post(f'/owner/consoles/{cid}/publish')
    assert refused.status_code == 409 and refused.json()['code'] == 'network_test_expired', refused.text
    assert '30 dias' in refused.json()['detail'] and 'aba Teste de internet' in refused.json()['detail']
    assert not _published(cid)

    assert owner.post(f'/owner/consoles/{cid}/network-test', json=MEASURE).status_code == 200
    accepted = owner.post(f'/owner/consoles/{cid}/publish')
    assert accepted.status_code == 200, accepted.text
    assert _published(cid)


def test_published_console_stays_online_but_cannot_be_republished_with_expired_test(world):
    owner, user, cid = _tested_console('rede_publicado')(world)
    assert owner.post(f'/owner/consoles/{cid}/publish').status_code == 200
    owner = _advance(user, timedelta(days=31))

    assert owner.get(f'/owner/consoles/{cid}/review').json()['is_published'] is True
    assert _published(cid)
    assert owner.post(f'/owner/consoles/{cid}/unpublish').status_code == 200
    refused = owner.post(f'/owner/consoles/{cid}/publish')
    assert refused.status_code == 409 and refused.json()['code'] == 'network_test_expired', refused.text


@pytest.mark.parametrize('age,republished', [(29, True), (31, False)])
def test_automatic_republication_requires_recent_network_test(world, age, republished):
    """Desligar a exigência de perfil republica o console: com teste vencido ele continua fora do ar."""
    _, _, cid = _tested_console('rede_republica')(world)
    with tx() as conn:
        conn.execute('update consoles set is_published=true where id=%s', (cid,))
        state = profiles.activate_deadline(conn, cid)
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
        assert profiles.expire_deadlines(conn, state['deadline'] + timedelta(seconds=1), strict=True)['expired'] == 1
        assert not one(conn, 'select is_published from consoles where id=%s', (cid,))['is_published']
    timeutil.set_now(timeutil.now() + timedelta(days=age))
    with tx() as conn:
        profiles.deactivate_requirement(conn, cid)
    assert _published(cid) is republished
