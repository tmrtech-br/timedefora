"""Card 396 fase 3: a equipe não edita o cadastro do proprietário; só agente e manutenção. Alerta de console sem agente."""
from conftest import admin_api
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
