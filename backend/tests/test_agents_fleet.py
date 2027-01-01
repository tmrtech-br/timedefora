"""MEL-0097: GET /agents/fleet, a lista de agentes e do PC de cada um para o painel do PC do agente."""
from datetime import timedelta

from conftest import admin_api, make_user
from app.core import timeutil
from app.core.db import insert, one, tx


def _auth(token):
    return {'Authorization': f'Bearer {token}'}


def test_fleet_lista_agentes_sem_segredos_e_marca_o_proprio():
    api, _ = admin_api('chefefleeta')
    a = api.post('/admin/agents', json={'name': 'pc-fleet-a', 'host_name': 'PC-A',
                                        'max_simultaneous_consoles': 7}).json()
    b = api.post('/admin/agents', json={'name': 'pc-fleet-b', 'host_name': 'PC-B'}).json()
    beat = api.post('/agents/heartbeat', json={'agent_version': '0.2.0'}, headers=_auth(a['agent_token']))
    assert beat.status_code == 200
    assert beat.json()['max_simultaneous_consoles'] == 7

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
        g = insert(conn, 'games', {'slug': 'jogo-ag', 'title': 'Jogo AG', 'status': 'published', 'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})

        def seed_active_session(agent_id, console_code, user, res_code):
            c = insert(conn, 'consoles', {'code': console_code, 'name': console_code, 'platform_id': plat['id'], 'status': 'online', 'agent_id': agent_id})
            insert(conn, 'console_connection_configs', {'console_id': c['id'], 'method': 'simulated', 'agent_id': agent_id, 'connection_status': 'online'})
            a_win = insert(conn, 'console_game_assignments', {'console_id': c['id'], 'game_id': g['id'], 'starts_at': n, 'ends_at': n + timedelta(hours=2)})
            res = insert(conn, 'reservations', {'code': res_code, 'user_id': user['id'], 'game_id': g['id'], 'console_id': c['id'],
                                                'assignment_id': a_win['id'], 'mode': 'scheduled', 'minutes': 30, 'setup_minutes': 0,
                                                'starts_at': n, 'ends_at': n + timedelta(minutes=30), 'blocked_until': n + timedelta(minutes=30),
                                                'status': 'active', 'price_cents': 100, 'discount_cents': 0, 'total_cents': 100})
            insert(conn, 'game_sessions', {'reservation_id': res['id'], 'user_id': user['id'], 'console_id': c['id'], 'status': 'active',
                                           'adapter_method': 'simulated', 'contract_starts_at': n, 'contract_ends_at': n + timedelta(minutes=30)})
            return c

        ca = seed_active_session(a['id'], 'PS5-A1', ua, 'RES-A1')
        cb = seed_active_session(b['id'], 'PS5-B1', ub, 'RES-B1')
    ra_resp = api.get('/agents/active-players', headers=_auth(a['agent_token']))
    assert ra_resp.status_code == 200 and ra_resp.json() == {'players': {str(ca['id']): 'PlayerAgentA'}}
    rb_resp = api.get('/agents/active-players', headers=_auth(b['agent_token']))
    assert rb_resp.status_code == 200 and rb_resp.json() == {'players': {str(cb['id']): 'PlayerAgentB'}}
    # Rate limit por agente (60/60s)
    for _ in range(59):
        assert api.get('/agents/active-players', headers=_auth(a['agent_token'])).status_code == 200
    assert api.get('/agents/active-players', headers=_auth(a['agent_token'])).status_code == 429
