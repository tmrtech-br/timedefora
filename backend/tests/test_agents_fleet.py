"""MEL-0097: GET /agents/fleet, a lista de agentes e do PC de cada um para o painel do PC do agente."""
from conftest import admin_api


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
    assert api.get('/agents/active-players').status_code == 401
    assert api.get('/agents/active-players', headers=_auth('token-que-nao-existe')).status_code == 401
    r = api.get('/agents/active-players', headers=_auth(a['agent_token']))
    assert r.status_code == 200 and r.json() == {'players': {}}
