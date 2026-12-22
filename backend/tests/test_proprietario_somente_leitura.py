"""Equipe na área do proprietário: só consulta. Console e conta PSN de proprietário ativo não são alterados pela equipe."""
import pytest

from app.core.db import all_, one, tx
from conftest import add_pix, admin_api, login, make_user
from test_card473_publicar_exige_pix import _owner_console, _published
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


@pytest.mark.parametrize('gone', ['usuario_excluido', 'sem_papel'])
def test_equipe_exclui_console_orfao(world, gone):
    admin, _ = admin_api('chefe_orfao')
    _, user = _owner('dono_orfao')
    cid = str(_create_existing_ps4_console(user['id'], 'OR-01', 'PS4 orfao')['id'])

    def listed():
        return next(c for c in admin.get('/admin/consoles').json() if c['id'] == cid)

    assert listed()['owner_active'] is True
    assert admin.delete(f'/admin/consoles/{cid}').status_code == 403
    with tx() as conn:
        if gone == 'usuario_excluido':
            conn.execute('update users set deleted_at=now() where id=%s', (user['id'],))
        else:
            conn.execute("""update role_assignments set revoked_at=now() where user_id=%s
                            and role_id=(select id from roles where code='owner')""", (user['id'],))
    assert listed()['owner_active'] is False
    r = admin.delete(f'/admin/consoles/{cid}', json={'reason': 'console orfao'})
    assert r.status_code == 200, r.text
    with tx() as conn:
        assert one(conn, 'select deleted_at from consoles where id=%s', (cid,))['deleted_at']


@pytest.mark.parametrize('route', ['consoles', 'console-onboardings'])
def test_equipe_nao_publica_console_de_proprietario(world, route):
    admin, _ = admin_api('chefe_publica_ro')
    owner, user, cid = _owner_console(world, 'dono_publica_ro')
    with tx() as conn:
        add_pix(conn, user['id'])
    r = admin.post(f'/admin/{route}/{cid}/publish')
    assert r.status_code == 403, r.text
    assert not _published(cid)
    assert owner.post(f'/owner/consoles/{cid}/publish').status_code == 200
    assert _published(cid)


_STAFF_ACCOUNT_WRITES = [
    ('patch', '', {'label': 'Trocado'}), ('delete', '', {'reason': 'teste de bloqueio'}), ('post', '/recover', None),
    ('post', '/login/start', None), ('post', '/login/finish', {'redirect_url': 'https://exemplo.invalid/retorno'}),
    ('post', '/test', None), ('post', '/import/chiaki', None), ('post', '/devices', None), ('post', '/devices/ps4-lan', None),
    ('post', '/diagnose/ps4-psn', None), ('post', '/app-link/start', {}), ('post', '/app-link/identify', {}),
    ('post', '/app-link/confirm', {}), ('post', '/app-link/revoke', {}), ('post', '/games/refresh?console_id={c}', None),
    ('post', '/games/register?console_id={c}', {'code': 'PPSA11111'}),
]


@pytest.mark.parametrize('role', ['admin', 'superadmin'])
def test_equipe_nao_escreve_na_conta_psn_do_proprietario(world, role):
    admin, _ = admin_api('chefe_psn_ro', role=role)
    owner_api, user = _owner('dono_psn_ro')
    created = owner_api.post('/owner/psn-accounts', json={'label': 'Conta do dono'})
    assert created.status_code == 201, created.text
    aid = created.json()['id']
    row = next(a for a in admin.get('/admin/psn-accounts').json() if a['id'] == aid)   # consulta continua
    assert row['owner_active'] is True
    for method, suffix, body in _STAFF_ACCOUNT_WRITES:
        if role == 'superadmin' and suffix == '/recover':
            continue   # exceção do dono (contenção de incidente), coberta no teste próprio
        path = f"/admin/psn-accounts/{aid}{suffix.format(c=world['console']['id'])}"
        r = getattr(admin, method)(path, **({'json': body} if body is not None else {}))
        # corpo incompleto pode ser recusado antes (422); o que não pode é a escrita acontecer
        assert r.status_code == 403 or (body == {} and r.status_code == 422), (method, suffix, r.status_code, r.text)
    with tx() as conn:
        assert one(conn, 'select label from psn_accounts where id=%s', (aid,))['label'] == 'Conta do dono'
    # o proprietário continua mexendo na própria conta
    assert owner_api.post(f'/owner/psn-accounts/{aid}/login/start').status_code == 200
    assert owner_api.delete(f'/owner/psn-accounts/{aid}', json={'reason': 'teste'}).status_code == 200


def test_equipe_nao_cria_vinculo_em_console_de_proprietario_mas_cancela(world):
    admin, _ = admin_api('chefe_vinculo_ro')
    _, user, cid = _owner_console(world, 'dono_vinculo_ro')
    body = {'console_id': str(cid), 'game_id': str(world['game']['id']),
            'starts_at': '2027-03-01T10:00:00-03:00', 'ends_at': '2027-03-01T23:00:00-03:00'}
    r = admin.post('/admin/assignments', json=body)
    assert r.status_code == 403 and r.json()['code'] == 'owner_window_create', r.text
    with tx() as conn:
        assert not one(conn, "select 1 from console_game_assignments where console_id=%s and starts_at='2027-03-01T10:00:00-03:00'", (cid,))
    # cancelar (moderação) continua com a equipe
    assert admin.post(f"/admin/assignments/{world['assignment']['id']}/cancel", json={'reason': 'moderacao'}).status_code == 200
    # órfão deixa de ser protegido; console da plataforma também aceita vínculo novo
    with tx() as conn:
        conn.execute('update users set deleted_at=now() where id=%s', (user['id'],))
    assert admin.post('/admin/assignments', json=body).status_code == 201


def test_superadmin_contem_incidente_na_conta_psn_do_proprietario(world):
    superadmin, staff = admin_api('chefe_incidente')
    admin, _ = admin_api('admin_incidente', role='admin')
    owner_api, user = _owner('dono_incidente')
    aid = owner_api.post('/owner/psn-accounts', json={'label': 'Conta do incidente'}).json()['id']
    path = f'/admin/psn-accounts/{aid}'

    def status():
        with tx() as conn:
            return one(conn, 'select status, label from psn_accounts where id=%s', (aid,))

    # admin comum: nem desativar, nem reativar, nem recuperar
    for r in (admin.patch(path, json={'status': 'disabled'}), admin.patch(path, json={'status': 'pending'}),
              admin.post(f'{path}/recover')):
        assert r.status_code == 403, r.text
    # superadmin não edita dados (nem junto com o status), não exclui nem usa a conta
    for r in (superadmin.patch(path, json={'label': 'Trocado'}), superadmin.patch(path, json={}),
              superadmin.patch(path, json={'status': 'disabled', 'label': 'Trocado'}),
              superadmin.delete(path), superadmin.post(f'{path}/login/start')):
        assert r.status_code == 403, r.text
    assert status() == {'status': 'pending', 'label': 'Conta do incidente'}

    assert superadmin.patch(path, json={'status': 'disabled'}).status_code == 200
    assert status()['status'] == 'disabled'
    assert superadmin.post(f'{path}/recover').status_code == 200
    assert superadmin.patch(path, json={'status': 'pending'}).status_code == 200
    assert status()['status'] == 'pending'
    assert owner_api.post(f'/owner/psn-accounts/{aid}/login/start').status_code == 200   # conta destravada para o dono

    with tx() as conn:
        rows = all_(conn, """select actor_user_id, details from audit_logs
                             where action='psn.account_owner_moderated' and record_id=%s order by occurred_at, id""", (aid,))
    assert [r['details']['action'] for r in rows] == ['disabled', 'recover', 'pending']
    assert {str(r['actor_user_id']) for r in rows} == {str(staff['id'])}
    assert {r['details']['owner_user_id'] for r in rows} == {str(user['id'])}
