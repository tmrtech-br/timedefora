"""Card 396 fase 3: a equipe não edita o cadastro do proprietário; só agente e manutenção. Alerta de console sem agente."""
import uuid

from app.core.db import tx
from conftest import admin_api, login, make_user
from test_owner import _create_existing_ps4_console, _owner
from test_owner_agent_draft import _agent


def test_equipe_nao_edita_cadastro_de_console_de_proprietario(world):
    admin, _ = admin_api('chefe_readonly')
    _, user = _owner('dono_readonly')
    cid = str(_create_existing_ps4_console(user['id'], 'RO-01', 'PS4 do dono')['id'])
    r = admin.patch(f'/admin/consoles/{cid}', json={'name': 'Renomeado pela equipe'})
    assert r.status_code == 403
    # console da plataforma (sem dono) segue editável
    assert admin.patch(f"/admin/consoles/{world['console']['id']}", json={'name': 'Sala 01'}).status_code == 200


def test_equipe_ainda_escolhe_agente_e_coloca_em_manutencao_no_console_do_proprietario(world):
    admin, _ = admin_api('chefe_agente_ro')
    _, user = _owner('dono_agente_ro')
    agent = _agent('agente-equipe', released=False)
    cid = str(_create_existing_ps4_console(user['id'], 'RO-02', 'PS4 manutencao')['id'])
    assert admin.put(f'/admin/console-onboardings/{cid}/owner-agent', json={'agent_id': agent}).status_code == 200
    r = admin.post(f'/admin/consoles/{cid}/status', json={'status': 'maintenance', 'reason': 'Teste de manutencao'})
    assert r.status_code == 200, r.text


def test_alerta_lista_consoles_de_proprietarios_sem_agente(world):
    admin, _ = admin_api('chefe_alerta')
    _, user = _owner('dono_alerta')
    cid = str(_create_existing_ps4_console(user['id'], 'AL-01', 'PS4 sem agente')['id'])
    data = admin.get('/admin/owner-reviews/agent-pending').json()
    assert cid in {c['id'] for c in data['consoles']} and data['released_agents'] == 0
    agent = _agent('liberado-alerta')
    assert admin.get('/admin/owner-reviews/agent-pending').json()['released_agents'] == 1
    assert admin.put(f'/admin/console-onboardings/{cid}/owner-agent', json={'agent_id': agent}).status_code == 200
    assert cid not in {c['id'] for c in admin.get('/admin/owner-reviews/agent-pending').json()['consoles']}


def test_todas_as_rotas_admin_de_cadastro_recusam_console_de_proprietario(world):
    admin, _ = admin_api('chefe_rotas_ro')
    _, user = _owner('dono_rotas_ro')
    cid = str(_create_existing_ps4_console(user['id'], 'RO-03', 'PS4 rotas')['id'])
    acc, opt, change = str(uuid.uuid4()), 'x' * 24, str(uuid.uuid4())
    calls = [
        ('put', f'/admin/consoles/{cid}/connection', {'method': 'unconfigured'}),
        ('post', f'/admin/consoles/{cid}/connection/rollback/{change}', None),
        ('post', f'/admin/consoles/{cid}/ps5-options', {'account_id': acc}),
        ('post', f'/admin/consoles/{cid}/ps5-cloud-options', {'account_id': acc}),
        ('put', f'/admin/consoles/{cid}/ps5-cloud-binding', {'account_id': acc, 'option_id': opt, 'confirmed': True}),
        ('delete', f'/admin/consoles/{cid}/ps5-cloud-binding', {'reason': 'teste de bloqueio'}),
        ('put', f'/admin/consoles/{cid}/hours', {'hours': []}),
        ('post', f'/admin/consoles/{cid}/diagnostic-runs', None),
        ('post', f'/admin/consoles/{cid}/diagnostics/run-all', None),
        ('post', f'/admin/consoles/{cid}/tests/connection', None),
        ('delete', f'/admin/consoles/{cid}/tests', {'reason': 'teste de bloqueio'}),
    ]
    for method, path, body in calls:
        r = getattr(admin, method)(path, **({'json': body} if body is not None else {}))
        assert r.status_code == 403, (method, path, r.status_code, r.text)
    # nada foi alterado
    with tx() as conn:
        assert conn.execute('select method from console_connection_configs where console_id=%s', (cid,)).fetchone()['method'] == 'unconfigured'


def test_console_da_plataforma_segue_editavel_pela_equipe(world):
    admin, _ = admin_api('chefe_plataforma_ro')
    cid = world['console']['id']
    assert admin.put(f'/admin/consoles/{cid}/hours', json={'hours': []}).status_code == 200
    assert admin.patch(f'/admin/consoles/{cid}', json={'name': 'Sala editavel'}).status_code == 200


def test_status_de_console_de_proprietario_so_manutencao(world):
    admin, _ = admin_api('chefe_status_ro')
    op = login(make_user('operador_status_ro', roles=('client', 'operator')))
    _, user = _owner('dono_status_ro')
    cid = str(_create_existing_ps4_console(user['id'], 'RO-04', 'PS4 status')['id'])
    assert admin.post(f'/admin/consoles/{cid}/status', json={'status': 'disabled', 'reason': 'desativar'}).status_code == 403
    r = admin.post(f'/admin/consoles/{cid}/status', json={'status': 'online', 'reason': 'religar sem manutencao'})
    assert r.status_code == 409 and r.json()['code'] == 'not_in_maintenance'
    assert admin.post(f'/admin/consoles/{cid}/status', json={'status': 'maintenance', 'reason': 'manutencao'}).status_code == 200
    with tx() as conn:
        assert conn.execute('select status from consoles where id=%s', (cid,)).fetchone()['status'] == 'maintenance'
    assert admin.post(f'/admin/consoles/{cid}/status', json={'status': 'online', 'reason': 'fim da manutencao'}).status_code == 200
    # console da plataforma: continua podendo desativar
    assert admin.post(f"/admin/consoles/{world['console']['id']}/status", json={'status': 'disabled', 'reason': 'plataforma'}).status_code == 200


def test_alerta_so_para_admin_e_inclui_console_publicado_sem_agente(world):
    owner_api, user = _owner('dono_alerta_pub')
    cid = str(_create_existing_ps4_console(user['id'], 'AL-02', 'PS4 publicado')['id'])
    with tx() as conn:
        conn.execute('''update console_connection_configs set video_validated_at=now(), audio_validated_at=now(), control_validated_at=now(),
                        heartbeat_validated_at=now(), validated_at=now() where console_id=%s''', (cid,))
        conn.execute('update consoles set is_published=true where id=%s', (cid,))
    assert owner_api.get('/admin/owner-reviews/agent-pending').status_code == 403
    client = login(make_user('cliente_alerta', roles=('client',)))
    assert client.get('/admin/owner-reviews/agent-pending').status_code in (401, 403)
    admin, _ = admin_api('chefe_alerta_pub')
    assert cid in {c['id'] for c in admin.get('/admin/owner-reviews/agent-pending').json()['consoles']}
