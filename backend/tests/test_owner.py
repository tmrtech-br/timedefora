from uuid import uuid4

import pytest

from app.core.db import tx
from conftest import add_pix, enrollment_payload, admin_api, login, make_user


def test_owner_invitation_acceptance_and_inventory(world):
    admin, _ = admin_api()
    user = make_user('locador')
    api = login(user)
    assert api.get('/owner/terms').status_code == 403
    assert admin.post(f"/admin/users/{user['id']}/roles", json={'role': 'owner', 'grant': True}).status_code == 200
    assert api.get('/admin/overview').status_code == 403
    assert api.get('/owner/consoles').status_code == 403
    policy = api.get('/owner/terms').json()
    assert policy['accepted_at'] is None
    # MEL-0039: o formato antigo não pode mais criar um aceite sem senha/cláusulas.
    assert api.post('/owner/enrollment', json={'policy_version_id': policy['id'], 'accepted': True}).status_code == 422
    assert api.post('/owner/enrollment', json={'policy_version_id': policy['id'], 'accepted': False}).status_code == 422
    assert api.post('/owner/enrollment', json={**enrollment_payload(policy), 'policy_version_id': str(uuid4())}).status_code == 409

    body = enrollment_payload(policy)
    assert api.post('/owner/enrollment', json=body).status_code == 200
    assert api.post('/owner/enrollment', json=body).status_code == 200
    assert api.get('/owner/consoles').json() == []
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (user['id'], world['console']['id']))
        assert conn.execute("select count(*) n from audit_logs where action='owner.terms_accepted'").fetchone()['n'] == 1
    assert [row['id'] for row in api.get('/owner/consoles').json()] == [str(world['console']['id'])]
    other = login(make_user('outra_locadora', roles=('owner',)))
    assert other.post('/owner/enrollment', json=body).status_code == 200
    assert other.get('/owner/consoles').json() == []
    assert admin.post(f"/admin/users/{user['id']}/roles", json={'role': 'operator', 'grant': True}).status_code == 409


def test_diagnostics_batch(world):
    api, _ = admin_api()
    path = f"/admin/consoles/{world['console']['id']}/diagnostics/run-all"
    assert login(make_user('locador', roles=('owner',))).post(path).status_code == 403
    response = api.post(path)
    assert response.status_code == 200, response.text
    results = {item['test_type']: item for item in response.json()['results']}
    assert set(results) == {'discover', 'pair', 'connection', 'video_audio', 'controls', 'heartbeat', 'latency'}
    assert results['connection']['result'] == 'passed'
    assert results['connection']['duration_ms'] >= 0
    assert results['latency']['result'] == 'not_available'


def test_diagnostico_psn_aguarda_tentativa_e_usa_o_motivo_da_falha(world, monkeypatch):
    from app.diagnostic_worker import process_one
    from app.gamebridge import AdapterResult, get_adapter

    api, _ = admin_api()
    cid = world['console']['id']
    with tx() as conn:
        conn.execute("update console_connection_configs set network_route='internet_psn' where console_id=%s", (cid,))
    adapter = get_adapter('simulated')
    calls = []

    def connect(_):
        calls.append('start')
        return AdapterResult(ok=False, simulated=True, message='Tentando conectar', data={'running': True})

    def poll(_):
        calls.append('poll')
        return AdapterResult(ok=False, simulated=True, message='Console não respondeu à PSN')

    monkeypatch.setattr(adapter, 'connect', connect)
    monkeypatch.setattr(adapter, 'poll_connection', poll)
    monkeypatch.setattr(adapter, 'test_video_audio', lambda _: calls.append('video'))
    monkeypatch.setattr(adapter, 'test_controls', lambda _: calls.append('controls'))
    path = f'/admin/consoles/{cid}/diagnostic-runs'
    queued = api.post(path)
    assert queued.status_code == 202
    assert process_one()
    results = {item['test_type']: item for item in api.get(f"{path}/{queued.json()['id']}").json()['results']}
    assert calls == ['start', 'poll']
    assert results['connection']['result'] == 'failed'
    assert results['connection']['message'] == 'Console não respondeu à PSN'
    assert results['video_audio']['result'] == results['controls']['result'] == 'not_available'


def test_painel_de_filas_oculta_consoles_vazios_e_reservas_canceladas(world):
    from conftest import pay, reserve

    admin, _ = admin_api()
    assert admin.get('/admin/queues').json() == []
    player = login(make_user('jogador_fila'))
    booking = reserve(player, world, 30)
    assert booking.status_code == 201, booking.text
    rid = booking.json()['id']
    pay(player, rid)
    queues = admin.get('/admin/queues').json()
    assert queues[0]['queue'][0]['reservation_id'] == rid
    with tx() as conn:
        conn.execute("update reservations set status='cancelled' where id=%s", (rid,))
    assert admin.get('/admin/queues').json() == []


def _owner(username='dono_valida'):
    from conftest import login, make_user
    user = make_user(username, roles=('client', 'owner'))
    api = login(user)
    policy = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    return api, user


def _staff_apply_connection(admin, cid, payload):
    """Cenário de teste: aplica a conexão como a equipe fazia antes do card 396 (hoje a rota admin recusa console de proprietário).
    Desliga só o guard durante a chamada para exercitar o serviço de conexão; o guard tem testes próprios."""
    from app.routers import admin as admin_routes
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(admin_routes, '_deny_owner_console', lambda *a, **k: None)
        return admin.put(f'/admin/consoles/{cid}/connection', json=payload)


def _create_existing_ps4_console(user_id, code, name):
    from app.routers import admin

    return admin.register_console(admin.ConsoleIn(code=code, name=name, platform_code='PS4'), user_id, user_id)


def test_fluxo_de_validacao_do_console_do_proprietario(world, freeze, monkeypatch):
    from conftest import at
    freeze(at(2, 7, 0))
    admin, _ = admin_api('chefe_valida')
    api, user = _owner()
    from app.core import security
    from app.core.db import insert
    with tx() as conn:   # agente real liberado para proprietários
        agent = str(insert(conn, 'console_agents', {'name': 'agente-dono', 'host_name': 'pc', 'is_simulated': False, 'status': 'online',
                                                    'endpoint_url': 'https://agente.exemplo', 'outbound_token_enc': security.encrypt('tok'),
                                                    'available_to_owners': True})['id'])
    assert [a['id'] for a in api.get('/owner/agents').json()] == [agent]
    assert api.get('/owner/consoles/code-check', params={'code': 'x'}).json()['valid'] is False
    assert api.get('/owner/consoles/code-check', params={'code': 'PS5-01'}).json()['available'] is False
    assert api.get('/owner/consoles/code-check', params={'code': 'DONO-01'}).json()['available'] is True
    with tx() as conn:   # o jogo do cenário também roda no PS4 (rota PSN do proprietário é só PS4)
        conn.execute("insert into game_platforms(game_id, platform_id) select %s, id from platforms where code='PS4'", (world['game']['id'],))
    cid = str(_create_existing_ps4_console(user['id'], 'DONO-01', 'PS4 do dono')['id'])
    # incompleto: não envia
    r = api.post(f'/owner/consoles/{cid}/submit')
    assert r.status_code == 422 and r.json()['code'] == 'incomplete'
    assert api.put(f'/owner/consoles/{cid}/availability', json={'min_minutes': 10, 'max_minutes': 60, 'rate_unit': 'minute', 'rate_cents': 100}).status_code == 200
    w = api.post(f'/owner/consoles/{cid}/games', json={'game_id': str(world['game']['id']), 'starts_at': at(3, 8).isoformat(), 'ends_at': at(3, 12).isoformat()})
    assert w.status_code == 201, w.text
    missing = api.get(f'/owner/consoles/{cid}/review').json()['missing']
    assert len(missing) == 2 and any('conexão' in m for m in missing) and any('PSN' in m for m in missing)
    r = api.put(f'/owner/consoles/{cid}/connection-settings', json={'console_identifier': 'DONO-01', 'resolution': '720p', 'fps': 30})
    assert r.status_code == 200, r.text
    with tx() as conn:   # conta PSN conectada pelo agente escolhido (login Sony simulado no banco)
        acc = insert(conn, 'psn_accounts', {'agent_id': None, 'label': 'conta-dono', 'status': 'pending', 'owner_user_id': user['id']})
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc['id'])}).status_code == 200
    assert api.put(f'/owner/consoles/{cid}/hours', json={'hours': [{'weekday': 1, 'opens_at': '08:00', 'closes_at': '22:00'}]}).json()['pending'] is False
    assert api.get(f'/owner/consoles/{cid}/review').json()['missing'] == ['Conclua o login Sony em Contas PSN.']
    with tx() as conn:
        conn.execute("update psn_accounts set status='linked', credentials_enc=%s where id=%s", (security.encrypt('{}'), acc['id']))
    assert api.get(f'/owner/consoles/{cid}/review').json()['missing'] == ['Teste o login Sony em Contas PSN antes de enviar.']
    with tx() as conn:
        conn.execute('update psn_accounts set sony_tested_at=now() where id=%s', (acc['id'],))
    assert api.get(f'/owner/consoles/{cid}/review').json()['missing'] == [], api.get(f'/owner/consoles/{cid}/review').json()['missing']
    # sem aprovação não publica
    assert api.post(f'/owner/consoles/{cid}/publish').status_code == 409
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
    # em análise: edição bloqueada
    assert api.put(f'/owner/consoles/{cid}/availability', json={'min_minutes': 10, 'max_minutes': 60, 'rate_unit': 'minute', 'rate_cents': 200}).status_code == 409
    queue = admin.get('/admin/owner-reviews').json()
    assert [q['id'] for q in queue] == [cid] and queue[0]['status'] == 'submitted'
    # pedir ajustes exige observação
    assert admin.post(f'/admin/owner-reviews/{cid}/reject', json={'notes': ''}).status_code == 422
    assert admin.post(f'/admin/owner-reviews/{cid}/reject', json={'notes': 'Ajuste as artes do jogo.'}).json()['status'] == 'rejected'
    assert api.get(f'/owner/consoles/{cid}/review').json()['status'] == 'rejected'
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
    # antes da aprovação não testa
    assert api.post(f'/owner/consoles/{cid}/diagnostics').status_code == 409
    with tx() as conn:
        conn.execute("update games set status='draft' where id=%s", (world['game']['id'],))
        conn.execute("update psn_accounts set status='expired', credentials_enc=null where id=%s", (acc['id'],))
    approve = f'/admin/owner-reviews/{cid}/approve'
    assert admin.post(approve, json={'agent_id': agent}).json()['code'] == 'game_pending_review'
    assert admin.patch(f"/admin/games/{world['game']['id']}", json={'status': 'published'}).status_code == 200
    assert admin.post(approve, json={'agent_id': agent}).json()['code'] == 'psn_login_required'
    with tx() as conn:
        conn.execute("update psn_accounts set status='linked', sony_tested_at=now(), credentials_enc=%s where id=%s", (security.encrypt('{}'), acc['id']))
    assert admin.post(f'/admin/owner-reviews/{cid}/approve', json={'agent_id': agent, 'notes': 'ok'}).status_code == 200
    # aprovado: a conta passou a usar o agente; se o login vencer, o diagnóstico é bloqueado
    with tx() as conn:
        assert str(conn.execute('select agent_id from psn_accounts where id=%s', (acc['id'],)).fetchone()['agent_id']) == agent
        conn.execute("update psn_accounts set status='expired', credentials_enc=null where id=%s", (acc['id'],))
    assert api.post(f'/owner/consoles/{cid}/diagnostics').json()['code'] == 'psn_login_required'
    with tx() as conn:   # login Sony concluído (simulado no banco)
        conn.execute("update psn_accounts set status='linked' where id=%s", (acc['id'],))
    d = api.post(f'/owner/consoles/{cid}/diagnostics')
    assert d.status_code == 202, d.text
    with tx() as conn:
        cfg = conn.execute('select method, agent_id, internal_host from console_connection_configs where console_id=%s', (cid,)).fetchone()
    assert cfg['method'] == 'remote_play_native' and str(cfg['agent_id']) == agent
    assert api.get(f'/owner/consoles/{cid}/diagnostics').json()['run']['status'] == 'queued'
    diag_cancel = f"/owner/consoles/{cid}/diagnostics/{d.json()['id']}/cancel"
    assert api.post(diag_cancel).json()['status'] == 'cancelled'
    assert api.post(diag_cancel).json()['status'] == 'cancelled'
    st = api.get(f'/owner/consoles/{cid}/review').json()
    assert st['status'] == 'approved' and st['approved_at'] and st['agent_linked'] is True
    # edição de console aprovado: fica pendente (tarifa atual continua)
    assert api.put(f'/owner/consoles/{cid}/availability', json={'min_minutes': 10, 'max_minutes': 90, 'rate_unit': 'minute', 'rate_cents': 150}).json()['pending'] is True
    assert api.get(f'/owner/consoles/{cid}/availability').json()['rate_cents'] == 100
    w2 = api.post(f'/owner/consoles/{cid}/games', json={'game_id': str(world['game']['id']), 'starts_at': at(4, 8).isoformat(), 'ends_at': at(4, 12).isoformat()})
    assert w2.status_code == 201 and w2.json()['status'] == 'pending_review'
    st = api.get(f'/owner/consoles/{cid}/review').json()
    assert st['status'] == 'changes_pending' and st['pending']['rate']['rate_cents'] == 150 and len(st['pending_windows']) == 1
    freeze(at(3, 13))
    blocked = api.post(f'/owner/consoles/{cid}/publish')
    assert blocked.status_code == 409 and blocked.json()['code'] == 'assignment_pending_review'
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
    assert admin.post(f'/admin/owner-reviews/{cid}/approve', json={'notes': ''}).status_code == 200
    assert api.get(f'/owner/consoles/{cid}/availability').json()['rate_cents'] == 150
    # reprovar um console já aprovado: fica "reprovado" (testes bloqueados) até reenviar e a equipe aprovar
    assert admin.post(f'/admin/owner-reviews/{cid}/reject', json={'notes': 'Refaça o teste de imagem.'}).json()['status'] == 'rejected'
    st = api.get(f'/owner/consoles/{cid}/review').json()
    assert st['status'] == 'rejected' and st['notes'] == 'Refaça o teste de imagem.'
    assert api.get('/owner/consoles').json()[0]['review_status'] == 'rejected'
    assert api.post(f'/owner/consoles/{cid}/diagnostics').json()['code'] == 'configuration_pending_review'
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
    assert admin.post(f'/admin/owner-reviews/{cid}/approve', json={'notes': ''}).status_code == 200
    with tx() as conn:
        assert conn.execute("select count(*) n from console_game_assignments where console_id=%s and status='active'", (cid,)).fetchone()['n'] == 2
    assert api.get(f'/owner/consoles/{cid}/history').status_code == 200
    assert api.get('/owner/report').status_code == 200
    # horários num console aprovado: ficam pendentes
    assert api.put(f'/owner/consoles/{cid}/hours', json={'hours': [{'weekday': 2, 'opens_at': '10:00', 'closes_at': '20:00'}]}).json()['pending'] is True
    # exclusão sem reservas futuras
    delete_psn_path = f"/owner/psn-accounts/{acc['id']}"
    assert api.delete(delete_psn_path).json()['code'] == 'account_in_use'
    assert api.delete(f'/owner/consoles/{cid}', json={'reason': 'Vendi o console'}).status_code == 200
    with tx() as conn:   # a conta PSN fica livre para outro PS4
        assert conn.execute('select psn_account_id from console_connection_configs where console_id=%s', (cid,)).fetchone()['psn_account_id'] is None
    assert api.get('/owner/consoles').json() == []
    assert cid not in {c['id'] for c in admin.get('/admin/queues').json()}
    assert cid not in {a['console_id'] for a in admin.get('/admin/assignments').json()}
    from app.routers import psn_accounts

    calls = []
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda target, suffix, payload, method: calls.append(method))
    removed = api.delete(delete_psn_path)
    assert removed.status_code == 200, removed.text
    assert calls == ['DELETE']
    assert api.get('/owner/psn-accounts').json() == []
    assert str(acc['id']) not in {a['id'] for a in admin.get('/admin/psn-accounts').json()}
    with tx() as conn:
        cfg = conn.execute('select psn_account_id, method from console_connection_configs where console_id=%s', (cid,)).fetchone()
        assert cfg == {'psn_account_id': None, 'method': 'unconfigured'}


def test_proprietario_pode_corrigir_plataforma_e_refazer_a_conexao():
    api, user = _owner()
    registered = _create_existing_ps4_console(user['id'], 'PS-EDIT', 'Console')
    path = f"/owner/consoles/{registered['id']}"
    assert api.put(path + '/connection-settings', json={'console_identifier': 'PS-EDIT'}).status_code == 200
    changed = api.patch(path, json={'platform_code': 'PS5'})
    assert changed.status_code == 200, changed.text
    assert api.get('/owner/consoles').json()[0]['platform_code'] == 'PS5'
    assert api.get(path + '/connection-settings').json()['pending'] is None
    rejected = api.patch(path, json={'platform_code': 'PS4'})
    assert rejected.status_code == 422
    assert rejected.json()['detail'] == 'No momento aceitamos apenas PS5.'


def test_exclusoes_do_proprietario(world, freeze):
    from conftest import at
    from app.core.db import insert
    freeze(at(2, 7, 0))
    api, user = _owner('dono_exclui')
    admin, _ = admin_api('chefe_exclui')
    with tx() as conn:
        conn.execute("insert into game_platforms(game_id, platform_id) select %s, id from platforms where code='PS4'", (world['game']['id'],))
    cid = str(_create_existing_ps4_console(user['id'], 'EXCL-01', 'PS4 exclui')['id'])
    # conta PSN (sem agente) associada e depois excluída
    acc = api.post('/owner/psn-accounts', json={'label': 'conta-x', 'console_id': cid})
    assert acc.status_code == 201, acc.text
    assert api.delete(f"/owner/psn-accounts/{acc.json()['id']}", json={'reason': 'Conta cadastrada errada'}).status_code == 200
    assert api.get('/owner/psn-accounts').json() == []
    # jogo em revisão + período, depois exclusões
    g = api.post(f'/owner/consoles/{cid}/game-drafts', json={'title': 'Jogo do dono', 'min_minutes': 10, 'max_minutes': 60, 'genres': []})
    assert g.status_code == 201, g.text
    w = api.post(f'/owner/consoles/{cid}/games', json={'game_id': g.json()['id'], 'starts_at': at(3, 8).isoformat(), 'ends_at': at(3, 12).isoformat()})
    assert w.status_code == 201, w.text
    assert api.delete(f"/owner/consoles/{cid}/games/{w.json()['id']}", json={'reason': 'Não vou mais oferecer'}).status_code == 200
    assert api.get(f'/owner/consoles/{cid}/games').json()['assignments'] == []
    agenda = admin.get('/admin/calendar', params={'date_from': at(3, 0).isoformat(), 'date_to': at(4, 0).isoformat()}).json()
    assert w.json()['id'] not in {event['id'] for event in agenda['events']}
    assert admin.patch(f"/admin/games/{g.json()['id']}", json={'status': 'published'}).status_code == 200
    assert api.delete(f"/owner/consoles/{cid}/game-drafts/{g.json()['id']}", json={'reason': 'Não vou mais oferecer'}).status_code == 200
    assert api.get(f'/owner/consoles/{cid}/games').json()['drafts'] == []
    assert g.json()['id'] not in {game['id'] for game in admin.get('/admin/games').json()}
    # só PSN (PS4): rota local é recusada
    assert api.put(f'/owner/consoles/{cid}/connection-settings', json={'network_route': 'lan'}).status_code == 422


def test_login_sony_do_proprietario_antes_da_aprovacao(world, freeze, monkeypatch):
    from conftest import add_pix, at
    from app.core import security
    from app.core.db import insert
    from app.routers import psn_accounts
    from app.services import psn_oauth
    freeze(at(2, 7, 0))
    admin, _ = admin_api('chefe_login')
    api, user = _owner('dono_login')
    with tx() as conn:
        agent = str(insert(conn, 'console_agents', {'name': 'agente-login', 'host_name': 'pc', 'is_simulated': False, 'status': 'online',
                                                    'endpoint_url': 'https://agente.exemplo', 'outbound_token_enc': security.encrypt('tok')})['id'])
    cid = str(_create_existing_ps4_console(user['id'], 'DONO-LOG', 'PS4 login')['id'])
    acc = api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-login'}).json()
    sent = []
    def send_agent(target, suffix, payload=None, method='POST'):
        sent.append((target[0], suffix, payload))
        return {'ok': True, 'account': {'account_id': 'QUJD', 'online_id': 'dono_psn'}}

    monkeypatch.setattr(psn_accounts, '_send_agent', send_agent)
    # sem iniciar: não conclui
    assert api.post(f"/owner/psn-accounts/{acc['id']}/login/finish", json={'redirect_url': 'https://x.example/abc'}).json()['code'] == 'login_expired'
    start = api.post(f"/owner/psn-accounts/{acc['id']}/login/start")
    assert start.status_code == 200 and start.json()['login_url'].startswith(psn_oauth.AUTHORIZE_URL)
    assert api.post(f"/owner/psn-accounts/{acc['id']}/login/finish", json={'redirect_url': 'https://evil.example/redirect?code=abc'}).status_code == 422
    creds = {'access_token': 'AT', 'refresh_token': 'RT', 'expires_at': 99}
    monkeypatch.setattr(psn_oauth, 'login', lambda url: (creds, {'account_id': 'QUJD', 'online_id': 'dono_psn'}))
    r = api.post(f"/owner/psn-accounts/{acc['id']}/login/finish", json={'redirect_url': f'{psn_oauth.REDIRECT}?code=abc'})
    assert r.status_code == 200, r.text
    assert r.json() == {'id': acc['id'], 'label': 'conta-login', 'status': 'linked', 'online_id': 'dono_psn'}
    assert sent == []   # ainda sem agente: guardado cifrado no servidor
    with tx() as conn:
        row = conn.execute('select agent_id, credentials_enc from psn_accounts where id=%s', (acc['id'],)).fetchone()
        assert row['agent_id'] is None
        assert '"refresh_token": "RT"' in security.decrypt(row['credentials_enc'])
        assert '"refresh_token"' not in row['credentials_enc']
        logged = conn.execute("select new_data from audit_logs where table_name='psn_accounts' and new_data->>'credentials_enc' is not null").fetchall()
        assert all(x['new_data']['credentials_enc'] == '[REDACTED]' for x in logged)
    # teste da conta sem agente: renova pela Sony
    monkeypatch.setattr(psn_oauth, 'refresh', lambda rt: ({**creds, 'access_token': 'AT2'}, {'account_id': 'QUJD', 'online_id': 'dono_psn'}) if rt == 'RT' else None)
    assert api.post(f"/owner/psn-accounts/{acc['id']}/test").json()['ok'] is True
    # Aprovação e novo login funcionam sem comunicação com o agente.
    with tx() as conn:
        conn.execute("insert into game_platforms(game_id, platform_id) select %s, id from platforms where code='PS4'", (world['game']['id'],))
    assert api.put(f'/owner/consoles/{cid}/connection-settings', json={'console_identifier': 'DONO-LOG'}).status_code == 200
    assert api.put(f'/owner/consoles/{cid}/availability', json={'min_minutes': 10, 'max_minutes': 60, 'rate_unit': 'minute', 'rate_cents': 100}).status_code == 200
    assert api.post(f'/owner/consoles/{cid}/games', json={'game_id': str(world['game']['id']), 'starts_at': at(3, 8).isoformat(), 'ends_at': at(3, 12).isoformat()}).status_code == 201
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
    assert admin.post(f'/admin/owner-reviews/{cid}/approve', json={'agent_id': agent, 'notes': 'ok'}).status_code == 200
    assert api.post(f"/owner/psn-accounts/{acc['id']}/login/start").status_code == 200
    assert api.post(f"/owner/psn-accounts/{acc['id']}/login/finish", json={'redirect_url': f'{psn_oauth.REDIRECT}?code=novo'}).status_code == 200
    assert sent == []

    # O teste da conta entrega o acesso antes de pedir a validação ao agente.
    assert api.post(f"/owner/psn-accounts/{acc['id']}/test").json()['ok'] is True
    assert [call[1] for call in sent] == ['/import/credentials', '/test']
    assert sent[0][2]['refresh_token'] == 'RT' and sent[0][2]['label'] == 'conta-login'
    with tx() as conn:
        row = conn.execute('select agent_id, status, credentials_enc from psn_accounts where id=%s', (acc['id'],)).fetchone()
    assert str(row['agent_id']) == agent and row['status'] == 'linked' and row['credentials_enc'] is None


def _approved_owner_console(world, freeze, username='dono_teste'):
    from conftest import add_pix, at
    from app.core import security
    from app.core.db import insert

    freeze(at(2, 7, 0))
    admin, _ = admin_api(f'chefe_{username}')
    api, user = _owner(username)
    with tx() as conn:
        add_pix(conn, user['id'])
        agent = str(insert(conn, 'console_agents', {
            'name': f'ag-{username}', 'host_name': 'pc', 'is_simulated': False, 'status': 'online',
            'endpoint_url': 'https://agente.exemplo', 'outbound_token_enc': security.encrypt('tok'),
            'available_to_owners': True,
        })['id'])
        conn.execute("insert into game_platforms(game_id, platform_id) select %s, id from platforms where code='PS4' on conflict do nothing",
                     (world['game']['id'],))
        acc = insert(conn, 'psn_accounts', {
            'agent_id': None, 'label': f'conta-{username}', 'status': 'linked', 'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc),
            'owner_user_id': user['id'], 'credentials_enc': security.encrypt('{}'),
        })
    code = f"TST-{username.upper().replace('_', '-')[:6]}"
    cid = str(_create_existing_ps4_console(user['id'], code, 'PS4 teste')['id'])
    assert api.put(f'/owner/consoles/{cid}/availability', json={'min_minutes': 10, 'max_minutes': 60, 'rate_unit': 'minute', 'rate_cents': 100}).status_code == 200
    assert api.post(f'/owner/consoles/{cid}/games', json={'game_id': str(world['game']['id']), 'starts_at': at(3, 8).isoformat(), 'ends_at': at(3, 12).isoformat()}).status_code == 201
    assert api.put(f'/owner/consoles/{cid}/connection-settings', json={'console_identifier': 'PS4-TESTE', 'resolution': '720p', 'fps': 30}).status_code == 200
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc['id'])}).status_code == 200
    assert api.put(f'/owner/consoles/{cid}/hours', json={'hours': [{'weekday': 1, 'opens_at': '08:00', 'closes_at': '22:00'}]}).status_code == 200
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
    assert admin.post(f'/admin/owner-reviews/{cid}/approve', json={'agent_id': agent, 'notes': 'ok'}).status_code == 200
    assert api.post(f'/owner/consoles/{cid}/network-test', json={'download_mbps': 100, 'upload_mbps': 50, 'latency_ms': 10}).status_code == 200
    return api, admin, user, cid, agent, str(acc['id'])


def test_sem_teste_aprovado_recusa_deteccao_envio_e_publicacao(world, freeze):
    api, _, _, cid, _, _ = _approved_owner_console(world, freeze, 'sem_teste')
    gid = str(world['game']['id'])
    assert api.get(f'/owner/consoles/{cid}/review').json()['tests_validated'] is False

    r_detect = api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect')
    assert r_detect.status_code == 409 and r_detect.json()['code'] == 'not_validated'

    r_title = api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title', json={'title_id': 'CUSA05904', 'title_name': 'Jogo', 'from_detection': True})
    assert r_title.status_code == 409 and r_title.json()['code'] == 'not_validated'

    r_submit = api.post(f'/owner/consoles/{cid}/launch-scripts/submit')
    assert r_submit.status_code == 409 and r_submit.json()['code'] == 'not_validated'

    r_publish = api.post(f'/owner/consoles/{cid}/publish')
    assert r_publish.status_code == 409 and r_publish.json()['code'] == 'not_validated'
    assert 'aba Teste de conexão com o console' in r_publish.json()['detail']


def test_com_teste_aprovado_segue_e_alterar_conexao_invalida(world, freeze, monkeypatch):
    from app.core import security, timeutil
    from app.core.db import insert
    from app.gamebridge import get_adapter

    api, admin, user, cid, agent, acc1 = _approved_owner_console(world, freeze, 'com_teste')
    gid = str(world['game']['id'])
    now = timeutil.now()
    configured = _staff_apply_connection(admin, cid, {
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': agent, 'psn_account_id': acc1, 'console_identifier': 'PS4-TESTE',
        'resolution': '720p', 'fps': 30,
    })
    assert configured.status_code == 200, configured.text
    with tx() as conn:
        conn.execute('''update console_connection_configs
                        set connection_status='online', video_validated_at=%s, audio_validated_at=%s,
                            control_validated_at=%s, heartbeat_validated_at=%s, validated_at=%s
                        where console_id=%s''', (now, now, now, now, now, cid))
        acc2 = insert(conn, 'psn_accounts', {
            'agent_id': agent, 'label': 'conta-2', 'status': 'linked', 'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc),
            'owner_user_id': user['id'],
        })

    assert api.get(f'/owner/consoles/{cid}/review').json()['tests_validated'] is True
    monkeypatch.setattr(get_adapter('remote_play_native'), 'script_test', lambda ref, payload: {'ok': True, 'message': 'ok', 'state': 'idle', 'data': {}})
    monkeypatch.setattr(get_adapter('remote_play_native'), 'disconnect', lambda ref: None)

    assert api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect').status_code == 200
    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title', json={'title_id': 'CUSA05904', 'title_name': 'Jogo', 'from_detection': True}).status_code == 200
    assert api.post(f'/owner/consoles/{cid}/launch-scripts/submit').status_code == 200
    assert admin.post(f'/admin/consoles/{cid}/launch-scripts/{gid}/review', json={'approve': True}).status_code == 200
    published = api.post(f'/owner/consoles/{cid}/publish')
    assert published.status_code == 200 and published.json()['is_published'] is True

    # Propor alteração num console já aprovado e publicado mantém no ar e validado até aplicar
    assert api.put(f'/owner/consoles/{cid}/connection-settings', json={'console_identifier': 'PS4-NOVO', 'resolution': '1080p', 'fps': 60}).status_code == 200
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc2['id'])}).status_code == 200
    rev = api.get(f'/owner/consoles/{cid}/review').json()
    assert rev['tests_validated'] is True
    assert rev['is_published'] is True
    assert api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect').status_code == 200

    # Após aprovar e aplicar a mudança (diagnostics), o teste anterior fica inválido e sai do ar
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
    assert admin.post(f'/admin/owner-reviews/{cid}/approve', json={'notes': 'ok'}).status_code == 200
    diag = api.post(f'/owner/consoles/{cid}/diagnostics')
    assert diag.status_code == 202, diag.text
    rev = api.get(f'/owner/consoles/{cid}/review').json()
    assert rev['tests_validated'] is False
    assert rev['is_published'] is False
    assert api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect').json()['code'] == 'not_validated'


def test_proposta_em_console_nunca_aprovado_invalida_apenas_quando_muda(world):
    from app.core.db import insert
    from app.core import security, timeutil

    api, user = _owner('nunca_aprovado')
    admin, _ = admin_api('chefe_nunca_aprovado')
    cid = str(_create_existing_ps4_console(user['id'], 'NUNCA-01', 'PS4 novo')['id'])
    assert api.put(f'/owner/consoles/{cid}/connection-settings', json={'console_identifier': 'PS4-1', 'resolution': '720p', 'fps': 30}).status_code == 200
    now = timeutil.now()
    with tx() as conn:
        agent = insert(conn, 'console_agents', {'name': 'ag-nunca-aprovado', 'host_name': 'pc', 'is_simulated': False})
        acc1 = insert(conn, 'psn_accounts', {'agent_id': agent['id'], 'label': 'psn-1', 'status': 'linked', 'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc), 'owner_user_id': user['id'], 'credentials_enc': security.encrypt('{}')})
        acc2 = insert(conn, 'psn_accounts', {'agent_id': agent['id'], 'label': 'psn-2', 'status': 'linked', 'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc), 'owner_user_id': user['id'], 'credentials_enc': security.encrypt('{}')})
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc1['id'])}).status_code == 200
    configured = _staff_apply_connection(admin, cid, {
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': str(agent['id']), 'psn_account_id': str(acc1['id']),
        'console_identifier': 'PS4-1', 'resolution': '720p', 'fps': 30,
    })
    assert configured.status_code == 200, configured.text
    with tx() as conn:
        conn.execute('''update console_connection_configs
                        set video_validated_at=%s, audio_validated_at=%s, control_validated_at=%s,
                            heartbeat_validated_at=%s, validated_at=%s
                        where console_id=%s''', (now, now, now, now, now, cid))
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc1['id'])}).status_code == 200
    # Mesmos valores não invalidam
    assert api.put(f'/owner/consoles/{cid}/connection-settings', json={'console_identifier': 'PS4-1', 'resolution': '720p', 'fps': 30}).status_code == 200
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc1['id'])}).status_code == 200
    assert api.get(f'/owner/consoles/{cid}/review').json()['tests_validated'] is True
    # Trocar valor ou conta PSN em console nunca aprovado invalida o teste
    assert api.put(f'/owner/consoles/{cid}/connection-settings', json={'console_identifier': 'PS4-2', 'resolution': '1080p', 'fps': 60}).status_code == 200
    assert api.get(f'/owner/consoles/{cid}/review').json()['tests_validated'] is False
    with tx() as conn:
        conn.execute('''update console_connection_configs set validated_at=%s where console_id=%s''', (now, cid))
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc2['id'])}).status_code == 200
    assert api.get(f'/owner/consoles/{cid}/review').json()['tests_validated'] is False
    assert api.post(f'/owner/consoles/{cid}/publish').status_code == 409


@pytest.mark.parametrize('proposal', ['psn_only', 'identical', 'identical_psn_change', 'host_change'])
def test_diagnostics_preserva_configuracao_ao_aplicar_conta_psn(world, freeze, monkeypatch, proposal):
    from app.core import timeutil
    from app.core.db import insert
    from app.gamebridge import get_adapter

    api, admin, user, cid, agent, acc1 = _approved_owner_console(world, freeze, 'preserva_psn')
    settings = {
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': agent, 'psn_account_id': acc1, 'console_identifier': 'PS4-TESTE',
        'resolution': '720p', 'fps': 30,
        'internal_host': '192.0.2.1' if proposal in ('psn_only', 'host_change') else None,
        'low_latency': False, 'audio_enabled': False, 'video_encoder': 'software',
    }
    configured = _staff_apply_connection(admin, cid, settings)
    assert configured.status_code == 200, configured.text
    with tx() as conn:
        conn.execute("update consoles set owner_pending=owner_pending - 'connection' where id=%s", (cid,))
        conn.execute('''update console_connection_configs set connection_status='online',
                        video_validated_at=%s, audio_validated_at=%s, control_validated_at=%s,
                        heartbeat_validated_at=%s, validated_at=%s where console_id=%s''',
                     (timeutil.now(),) * 5 + (cid,))
        conn.execute('update psn_accounts set credentials_enc=null where id=%s', (acc1,))
        before = conn.execute('select * from console_connection_configs where console_id=%s', (cid,)).fetchone()
        acc2 = insert(conn, 'psn_accounts', {
            'agent_id': agent, 'label': 'psn-substituta', 'status': 'linked', 'sony_tested_at': __import__('datetime').datetime.now(__import__('datetime').timezone.utc), 'owner_user_id': user['id'],
        })
    # Proposta idêntica não deve reaplicar defaults nem invalidar o teste já aprovado.
    if proposal != 'psn_only':
        assert api.put(f'/owner/consoles/{cid}/connection-settings', json={
            'console_identifier': 'PS4-TESTE', 'resolution': '720p', 'fps': 30,
        }).status_code == 200
    if proposal in ('psn_only', 'identical_psn_change'):
        assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc2['id'])}).status_code == 200
    if proposal != 'identical':
        assert api.post(f'/owner/consoles/{cid}/submit').status_code == 200
        assert admin.post(f'/admin/owner-reviews/{cid}/approve', json={'notes': 'ok'}).status_code == 200
    disconnected = []
    monkeypatch.setattr(get_adapter('remote_play_native'), 'disconnect', lambda ref: disconnected.append(ref))
    # O agente é simulado apenas na liberação da conexão anterior; o diagnóstico fica na fila.
    result = api.post(f'/owner/consoles/{cid}/diagnostics')
    assert result.status_code == 202, result.text
    with tx() as conn:
        after = conn.execute('select * from console_connection_configs where console_id=%s', (cid,)).fetchone()
    for field in ('low_latency', 'audio_enabled', 'video_encoder'):
        assert after[field] == before[field], field
    if proposal == 'psn_only':
        assert after['internal_host'] == before['internal_host']
    if proposal == 'identical':
        assert after['validated_at'] == before['validated_at']
        assert after['version'] == before['version']
        assert disconnected == []
    elif proposal == 'host_change':
        assert after['internal_host'] is None
        assert after['validated_at'] is None
        assert after['version'] == before['version'] + 1
    else:
        assert str(after['psn_account_id']) == str(acc2['id'])
        assert after['validated_at'] is None
        assert after['version'] == before['version'] + 1
    if proposal != 'identical':
        assert len(disconnected) == 1
    assert api.get(f'/owner/consoles/{cid}/connection-settings').json()['pending'] is None


def test_lista_reconhecimentos_pendentes_para_aprovacao(world, freeze):
    from app.core import timeutil

    api, admin, _, cid, agent, acc1 = _approved_owner_console(world, freeze, 'lista_det')
    gid = str(world['game']['id'])
    now = timeutil.now()
    assert _staff_apply_connection(admin, cid, {
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': agent, 'psn_account_id': acc1, 'console_identifier': 'PS4-TESTE',
        'resolution': '720p', 'fps': 30,
    }).status_code == 200
    with tx() as conn:
        conn.execute('''update console_connection_configs
                        set connection_status='online', video_validated_at=%s, audio_validated_at=%s,
                            control_validated_at=%s, heartbeat_validated_at=%s, validated_at=%s
                        where console_id=%s''', (now, now, now, now, now, cid))

    # Usuário comum e proprietário recebem negativa
    player = login(make_user('comum_det'))
    assert player.get('/admin/owner-reviews/detections').status_code == 403
    assert api.get('/admin/owner-reviews/detections').status_code == 403

    # Reconhecido mas ainda não enviado: não aparece
    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title', json={'title_id': 'CUSA05904', 'title_name': 'Jogo', 'from_detection': True}).status_code == 200
    assert admin.get('/admin/owner-reviews/detections').json() == []

    # Enviado e pendente: aparece sem a imagem do print
    assert api.post(f'/owner/consoles/{cid}/launch-scripts/submit').status_code == 200
    rows = admin.get('/admin/owner-reviews/detections').json()
    assert len(rows) == 1
    item = rows[0]
    assert item['id'] == cid
    assert 'evidence_png' not in item
    assert len(item['games']) == 1
    assert item['games'][0]['game_id'] == gid
    assert item['games'][0]['submitted_at'] is not None
    assert 'evidence_png' not in item['games'][0]

    # Aprovado: não aparece mais
    assert admin.post(f'/admin/consoles/{cid}/launch-scripts/{gid}/review', json={'approve': True}).status_code == 200
    assert admin.get('/admin/owner-reviews/detections').json() == []

    # Reenviado em console excluído: não aparece
    assert api.put(f'/owner/consoles/{cid}/launch-scripts/{gid}/title', json={'title_id': 'CUSA05904', 'title_name': 'Jogo', 'from_detection': True}).status_code == 200
    assert api.post(f'/owner/consoles/{cid}/launch-scripts/submit').status_code == 200
    with tx() as conn:
        conn.execute('update consoles set deleted_at=%s where id=%s', (timeutil.now(), cid))
    assert admin.get('/admin/owner-reviews/detections').json() == []


def test_diagnostico_recusa_com_sessao_ativa_e_aceita_sem_sessao(world, freeze):
    from app import worker
    from conftest import at, pay, reserve

    admin, _ = admin_api()
    owner_api, owner = _owner('dono_diag_sessao')
    cid = str(world['console']['id'])

    player = login(make_user('jogador_diag_sessao'))
    booking = reserve(player, world, 30)
    assert booking.status_code == 201, booking.text
    rid = booking.json()['id']
    pay(player, rid)

    freeze(at(2, 8, 0))
    worker.tick()

    with tx() as conn:
        conn.execute(
            "update consoles set owner_user_id=%s, owner_approved_at=%s, owner_review_status='approved' where id=%s",
            (owner['id'], at(2, 7, 0), cid),
        )
        sess = conn.execute('select id, status from game_sessions where reservation_id=%s', (rid,)).fetchone()
        assert sess and sess['status'] in ('ready', 'active')

    assert admin.post(f'/admin/consoles/{cid}/diagnostic-runs').status_code == 403   # card 396: equipe não roda diagnóstico em console de proprietário

    r_owner = owner_api.post(f'/owner/consoles/{cid}/diagnostics')
    assert r_owner.status_code == 409, r_owner.text
    assert r_owner.json()['code'] == 'active_session'
    assert r_owner.json()['detail'] == 'Há uma sessão em andamento neste console.'

    with tx() as conn:
        sess_after = conn.execute('select status from game_sessions where id=%s', (sess['id'],)).fetchone()
        assert sess_after['status'] == sess['status']
        assert conn.execute('select count(*) n from console_diagnostic_runs where console_id=%s', (cid,)).fetchone()['n'] == 0
        conn.execute("update game_sessions set status='ended', ended_at=%s where id=%s", (at(2, 8, 30), sess['id']))

    ok_owner = owner_api.post(f'/owner/consoles/{cid}/diagnostics')
    assert ok_owner.status_code == 202, ok_owner.text


def test_cadastro_novo_console_proprietario_aceita_apenas_ps5():
    api, user = _owner('dono_ps5')
    with tx() as conn:
        add_pix(conn, user['id'])
    existing_ps4 = _create_existing_ps4_console(user['id'], 'PS4-LEG-01', 'PS4 Existente')

    rejected = api.post('/owner/consoles', json={'code': 'PS4-NEW-01', 'name': 'PS4 Novo', 'platform_code': 'PS4'})
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()['detail'] == 'No momento aceitamos apenas PS5.'

    accepted = api.post('/owner/consoles', json={'code': 'PS5-NEW-01', 'name': 'PS5 Novo', 'platform_code': 'PS5'})
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()['platform_code'] == 'PS5'

    listed = {c['code']: c for c in api.get('/owner/consoles').json()}
    assert set(listed) == {'PS4-LEG-01', 'PS5-NEW-01'}
    assert listed['PS4-LEG-01']['platform_code'] == 'PS4'
    assert listed['PS5-NEW-01']['platform_code'] == 'PS5'

    assert api.get(f"/owner/consoles/{existing_ps4['id']}/review").status_code == 200
    assert api.patch(f"/owner/consoles/{existing_ps4['id']}", json={'name': 'PS4 Existente Editado'}).status_code == 200
