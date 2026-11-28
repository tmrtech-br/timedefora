"""Perfis de permissão (telas liberadas) e visualização do portal do proprietário pelo superadministrador."""
from app.core.db import tx
from conftest import admin_api, login, make_user  # noqa: F401


def test_perfil_personalizado_limita_telas_do_usuario(world):
    sup, _ = admin_api('chefe_perfis')
    op, op_user = admin_api('operador_perfil', role='operator')
    other, _ = admin_api('operador_perfil2', role='operator')
    listed = sup.get('/admin/permission-profiles').json()
    assert {p['role_code'] for p in listed['profiles']} >= {'operator', 'admin', 'superadmin'}
    r = sup.post('/admin/permission-profiles', json={'name': 'Somente agenda', 'description': 'x',
                                                    'overrides': {'menu:jogos': False, 'menu:agenda': True}})
    assert r.status_code == 201, r.text
    profile = r.json()
    assert profile['overrides'] == {'menu:jogos': False}
    assert sup.post('/admin/permission-profiles', json={'name': 'somente AGENDA'}).status_code == 409
    assert sup.post('/admin/permission-profiles', json={'name': 'Ruim', 'overrides': {'menu:nao-existe': False}}).status_code == 422

    doc = sup.get(f"/admin/users/{op_user['id']}/permissions").json()
    assert any(p['id'] == profile['id'] for p in doc['profiles'])
    assert sup.put(f"/admin/users/{op_user['id']}/permissions",
                   json={'version': doc['version'], 'overrides': {}, 'profile_id': profile['id']}).status_code == 200
    assert op.get('/me').json()['permission_overrides'].get('menu:jogos') is False
    assert op.get('/admin/games').status_code == 403      # com o perfil, a API bloqueia
    assert op.get('/admin/calendar?date_from=2026-12-01T00:00:00Z&date_to=2026-12-02T00:00:00Z').status_code == 200
    assert other.get('/admin/games').status_code == 200   # operador sem perfil continua vendo


def test_perfil_do_papel_vale_para_todos_e_protege_superadmin(world):
    sup, _ = admin_api('chefe_perfis2')
    op, _ = admin_api('operador_papel', role='operator')
    profiles = {p['role_code']: p for p in sup.get('/admin/permission-profiles').json()['profiles']}
    oper = profiles['operator']
    assert sup.put(f"/admin/permission-profiles/{oper['id']}", json={'name': 'qualquer', 'description': 'Operadores',
                                                                    'overrides': {'menu:jogos': False}, 'version': oper['version']}).status_code == 200
    assert op.get('/admin/games').status_code == 403
    assert op.get('/admin/consoles').status_code == 200
    supr = profiles['superadmin']
    r = sup.put(f"/admin/permission-profiles/{supr['id']}", json={'name': 'x', 'overrides': {'menu:usuarios': False}})
    assert r.status_code == 422
    assert sup.delete(f"/admin/permission-profiles/{oper['id']}", json={'reason': 'teste'}).status_code == 409


def test_superadmin_visualiza_portal_do_proprietario_somente_leitura(world):
    sup, _ = admin_api('chefe_portal')
    owner = make_user('dono_portal', roles=('owner',))
    api = login(owner)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json={'policy_version_id': policy['id'], 'accepted': True}).status_code == 200
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
    assert sup.get('/owner/consoles').status_code == 422
    view = {'X-View-Owner': str(owner['id'])}
    rows = sup.get('/owner/consoles', headers=view)
    assert rows.status_code == 200 and [r['id'] for r in rows.json()] == [str(world['console']['id'])]
    assert sup.post('/owner/consoles', json={'code': 'XX-01', 'name': 'Novo', 'platform_code': 'PS4'}, headers=view).status_code == 403
    other = make_user('nao_dono')
    assert sup.get('/owner/consoles', headers={'X-View-Owner': str(other['id'])}).status_code == 404
