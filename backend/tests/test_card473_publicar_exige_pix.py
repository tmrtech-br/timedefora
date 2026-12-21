"""Card 473: console de proprietário só é publicado com chave Pix cadastrada (os repasses são por Pix)."""
from datetime import timedelta

import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from app.services import console_profiles as profiles
from conftest import add_pix, admin_api, enrollment_payload, login, make_user


def _owner_console(world, username):
    """Console de proprietário com todos os outros requisitos de publicação atendidos."""
    cid = world['console']['id']
    user = make_user(username, roles=('client', 'owner'))
    api = login(user)
    terms = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(terms)).status_code == 200
    with tx() as conn:
        conn.execute('''update consoles set is_published=false, agent_capacity_released=true, owner_user_id=%s,
                        owner_review_status='approved', owner_approved_at=%s, network_download_mbps=100,
                        network_upload_mbps=50, network_tested_at=%s where id=%s''',
                     (user['id'], timeutil.now(), timeutil.now(), cid))
        insert(conn, 'owner_console_rates', {'console_id': cid, 'min_minutes': 10, 'max_minutes': 120,
                                             'rate_unit': 'minute', 'rate_cents': 100})
    return api, user, cid


def _published(cid):
    with tx() as conn:
        return one(conn, 'select is_published from consoles where id=%s', (cid,))['is_published']


@pytest.mark.parametrize('destination', [None, 'bank'])
@pytest.mark.parametrize('route', ['owner', 'consoles', 'console-onboardings'])
def test_publish_requires_pix_key_on_every_route(world, route, destination):
    owner, user, cid = _owner_console(world, 'dono_sem_pix')
    if destination:
        with tx() as conn:
            add_pix(conn, user['id'], kind=destination)
    api = owner if route == 'owner' else admin_api()[0]
    path = f'/owner/consoles/{cid}/publish' if route == 'owner' else f'/admin/{route}/{cid}/publish'

    refused = api.post(path)
    assert refused.status_code == 409 and refused.json()['code'] == 'pix_required', refused.text
    assert 'Pix' in refused.json()['detail']
    assert not _published(cid)

    with tx() as conn:
        add_pix(conn, user['id'])
    accepted = api.post(path)
    assert accepted.status_code == 200, accepted.text
    assert _published(cid)


def test_published_console_without_pix_stays_online_but_cannot_be_republished(world):
    owner, user, cid = _owner_console(world, 'dono_publicado')
    with tx() as conn:
        add_pix(conn, user['id'])
    assert owner.post(f'/owner/consoles/{cid}/publish').status_code == 200
    with tx() as conn:
        conn.execute('delete from owner_payout_destinations where user_id=%s', (user['id'],))
    assert owner.get(f'/owner/consoles/{cid}/review').json()['is_published'] is True
    assert owner.post(f'/owner/consoles/{cid}/unpublish').status_code == 200
    refused = owner.post(f'/owner/consoles/{cid}/publish')
    assert refused.status_code == 409 and refused.json()['code'] == 'pix_required', refused.text


@pytest.mark.parametrize('destination,republished', [(None, False), ('bank', False), ('pix', True)])
def test_automatic_republication_requires_pix_key(world, destination, republished):
    """Desligar a exigência de perfil republica o console: sem Pix ele continua fora do ar."""
    _, user, cid = _owner_console(world, 'dono_republica')
    with tx() as conn:
        conn.execute('update consoles set is_published=true where id=%s', (cid,))
        if destination:
            add_pix(conn, user['id'], kind=destination)
        state = profiles.activate_deadline(conn, cid)
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
        assert profiles.expire_deadlines(conn, state['deadline'] + timedelta(seconds=1), strict=True)['expired'] == 1
        assert not one(conn, 'select is_published from consoles where id=%s', (cid,))['is_published']
        profiles.deactivate_requirement(conn, cid)
    assert _published(cid) is republished


@pytest.mark.parametrize('existing', [None, 'pix', 'bank'])
def test_payout_destination_refuses_bank_account(world, existing):
    """Novo cadastro ou alteração para conta bancária é recusado; dados já gravados não são alterados."""
    owner, user, _ = _owner_console(world, f'dono_banco_{existing or "vazio"}')
    if existing:
        with tx() as conn:
            add_pix(conn, user['id'], kind=existing)
    before = owner.get('/owner/payout-destination').json()
    bank = {
        'kind': 'bank', 'bank_code': '001', 'branch': '1234', 'account_number': '987654-1',
        'account_type': 'checking', 'holder_document': '12345678909',
        'current_password': user['password'],
    }
    refused = owner.put('/owner/payout-destination', json=bank)
    assert refused.status_code == 422 and refused.json()['code'] == 'pix_only', refused.text
    assert 'Pix' in refused.json()['detail']
    assert owner.get('/owner/payout-destination').json() == before


def test_legacy_bank_owner_can_register_pix_and_publish(world):
    """Proprietário com conta bancária legada não pode publicar, mas pode cadastrar Pix e publicar em seguida."""
    owner, user, cid = _owner_console(world, 'dono_legado_banco')
    with tx() as conn:
        add_pix(conn, user['id'], kind='bank')
    assert owner.get('/owner/payout-destination').json()['kind'] == 'bank'
    assert owner.post(f'/owner/consoles/{cid}/publish').status_code == 409

    saved = owner.put('/owner/payout-destination', json={
        'kind': 'pix', 'pix_key': 'dono.legado@exemplo.com', 'pix_key_type': 'email',
        'current_password': user['password'],
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()['kind'] == 'pix'
    assert owner.post(f'/owner/consoles/{cid}/publish').status_code == 200
    assert _published(cid)


def test_platform_console_without_owner_still_publishes(world):
    """Console da própria plataforma (sem owner_user_id) não exige chave Pix."""
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update consoles set is_published=false, owner_user_id=null where id=%s', (cid,))
    admin, _ = admin_api('admin_plataforma_473')
    res = admin.post(f'/admin/consoles/{cid}/publish')
    assert res.status_code == 200, res.text
    assert _published(cid)
