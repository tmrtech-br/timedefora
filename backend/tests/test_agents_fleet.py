"""MEL-0097: GET /agents/fleet, a lista de agentes e do PC de cada um para o painel do PC do agente."""
from datetime import timedelta

from conftest import admin_api, make_user
from app.core import timeutil
from app.core.db import insert, one, tx


def _auth(token):
    return {'Authorization': f'Bearer {token}'}


def test_fleet_lista_agentes_sem_segredos_e_marca_o_proprio():
    api, _ = admin_api('chefefleeta')
    a = api.post('/admin/agents', json={'name': 'pc-fleet-a', 'host_name': 'PC-A'}).json()
    b = api.post('/admin/agents', json={'name': 'pc-fleet-b', 'host_name': 'PC-B'}).json()
    assert api.post('/agents/heartbeat', json={'agent_version': '0.2.0'}, headers=_auth(a['agent_token'])).status_code == 200

    r = api.get('/agents/fleet', headers=_auth(b['agent_token']))
    assert r.status_code == 200, r.text
    rows = {x['name']: x for x in r.json()['agents']}
    assert rows['pc-fleet-b']['self'] is True and rows['pc-fleet-a']['self'] is False
    assert rows['pc-fleet-a']['host_name'] == 'PC-A' and rows['pc-fleet-a']['status'] == 'online'
    assert rows['pc-fleet-a']['agent_version'] == '0.2.0' and rows['pc-fleet-a']['last_heartbeat_at']
    assert rows['pc-fleet-a']['consoles'] == 0 and rows['pc-fleet-a']['consoles_online'] == 0
    assert rows['pc-fleet-b']['status'] == 'unknown' and rows['pc-fleet-b']['last_heartbeat_at'] is None
    for secret in (a['agent_token'], a['api_to_agent_token'], b['agent_token'], b['api_to_agent_token']):
        assert secret not in r.text
    for forbidden in ('credential_hash', 'outbound_token', 'endpoint_url'):
        assert forbidden not in r.text


def test_fleet_exige_token_de_agente_valido():
    api, _ = admin_api('chefefleetb')
    assert api.get('/agents/fleet').status_code == 401
    assert api.get('/agents/fleet', headers=_auth('token-que-nao-existe')).status_code == 401


def test_active_players_exige_token_e_devolve_apenas_usernames_do_agente():
    api, _ = admin_api('chefefleetc')
    a = api.post('/admin/agents', json={'name': 'pc-players-a', 'host_name': 'PC-PA'}).json()
    b = api.post('/admin/agents', json={'name': 'pc-players-b', 'host_name': 'PC-PB'}).json()
    assert api.get('/agents/active-players').status_code == 401
    assert api.get('/agents/active-players', headers=_auth('token-que-nao-existe')).status_code == 401
    ua = make_user('PlayerAgentA')
    ub = make_user('PlayerAgentB')
    n = timeutil.now()
    with tx() as conn:
        plat = one(conn, "select id from platforms where code='PS5'")
        ca = insert(conn, 'consoles', {'code': 'PS5-A1', 'name': 'PS5 A1', 'platform_id': plat['id'], 'status': 'online', 'agent_id': a['id']})
        cb = insert(conn, 'consoles', {'code': 'PS5-B1', 'name': 'PS5 B1', 'platform_id': plat['id'], 'status': 'online', 'agent_id': b['id']})
        insert(conn, 'console_connection_configs', {'console_id': ca['id'], 'method': 'simulated', 'agent_id': a['id'], 'connection_status': 'online'})
        insert(conn, 'console_connection_configs', {'console_id': cb['id'], 'method': 'simulated', 'agent_id': b['id'], 'connection_status': 'online'})
        g = insert(conn, 'games', {'slug': 'jogo-ag', 'title': 'Jogo AG', 'status': 'published', 'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
        aa = insert(conn, 'console_game_assignments', {'console_id': ca['id'], 'game_id': g['id'], 'starts_at': n, 'ends_at': n + timedelta(hours=2)})
        ab = insert(conn, 'console_game_assignments', {'console_id': cb['id'], 'game_id': g['id'], 'starts_at': n, 'ends_at': n + timedelta(hours=2)})
        ra = insert(conn, 'reservations', {'code': 'RES-A1', 'user_id': ua['id'], 'game_id': g['id'], 'console_id': ca['id'], 'assignment_id': aa['id'],
                                           'mode': 'scheduled', 'minutes': 30, 'starts_at': n, 'ends_at': n + timedelta(minutes=30),
                                           'blocked_until': n + timedelta(minutes=30), 'status': 'active'})
        rb = insert(conn, 'reservations', {'code': 'RES-B1', 'user_id': ub['id'], 'game_id': g['id'], 'console_id': cb['id'], 'assignment_id': ab['id'],
                                           'mode': 'scheduled', 'minutes': 30, 'starts_at': n, 'ends_at': n + timedelta(minutes=30),
                                           'blocked_until': n + timedelta(minutes=30), 'status': 'active'})
        insert(conn, 'game_sessions', {'reservation_id': ra['id'], 'user_id': ua['id'], 'console_id': ca['id'], 'status': 'active',
                                       'adapter_method': 'simulated', 'contract_starts_at': n, 'contract_ends_at': n + timedelta(minutes=30)})
        insert(conn, 'game_sessions', {'reservation_id': rb['id'], 'user_id': ub['id'], 'console_id': cb['id'], 'status': 'active',
                                       'adapter_method': 'simulated', 'contract_starts_at': n, 'contract_ends_at': n + timedelta(minutes=30)})
    ra_resp = api.get('/agents/active-players', headers=_auth(a['agent_token']))
    assert ra_resp.status_code == 200 and ra_resp.json() == {'players': {str(ca['id']): 'PlayerAgentA'}}
    rb_resp = api.get('/agents/active-players', headers=_auth(b['agent_token']))
    assert rb_resp.status_code == 200 and rb_resp.json() == {'players': {str(cb['id']): 'PlayerAgentB'}}
    # Rate limit por agente (60/60s)
    for _ in range(59):
        assert api.get('/agents/active-players', headers=_auth(a['agent_token'])).status_code == 200
    assert api.get('/agents/active-players', headers=_auth(a['agent_token'])).status_code == 429
