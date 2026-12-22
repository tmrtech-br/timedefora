"""Equipe na área do proprietário: só consulta. Console de proprietário não é editado nem excluído pela equipe."""
from app.core.db import one, tx
from conftest import admin_api, login, make_user
from test_owner import _create_existing_ps4_console, _owner


def test_equipe_nao_exclui_console_de_proprietario(world):
    admin, _ = admin_api('chefe_exclui_ro')
    owner_api, user = _owner('dono_exclui_ro')
    cid = str(_create_existing_ps4_console(user['id'], 'EX-01', 'PS4 do dono')['id'])
    for body in (None, {'reason': 'teste de bloqueio'}):
        r = admin.delete(f'/admin/consoles/{cid}', **({'json': body} if body else {}))
        assert r.status_code == 403, r.text
    view = {'X-View-Owner': str(user['id'])}
    assert admin.delete(f'/owner/consoles/{cid}', headers=view).status_code == 403
    assert admin.patch(f'/owner/consoles/{cid}', json={'name': 'Trocado'}, headers=view).status_code == 403
    with tx() as conn:
        row = one(conn, 'select name, deleted_at from consoles where id=%s', (cid,))
    assert row == {'name': 'PS4 do dono', 'deleted_at': None}
    # o proprietário continua excluindo o próprio console
    assert owner_api.delete(f'/owner/consoles/{cid}').status_code == 200


def test_equipe_nao_troca_pix_nem_pede_codigo_pelo_proprietario(world):
    admin, _ = admin_api('chefe_pix_ro')
    _, user = _owner('dono_pix_ro')
    view = {'X-View-Owner': str(user['id'])}
    body = {'kind': 'pix', 'pix_key': 'equipe@teste.local', 'pix_key_type': 'email', 'current_password': 'x'}
    staff = [admin, login(make_user('operador_pix_ro', roles=('client', 'operator')))]
    for api in staff:
        assert api.put('/owner/payout-destination', json=body, headers=view).status_code == 403
        assert api.post('/owner/payout-destination/confirmation', headers=view).status_code == 403
    with tx() as conn:
        assert not one(conn, 'select 1 from owner_payout_destinations where user_id=%s', (user['id'],))
