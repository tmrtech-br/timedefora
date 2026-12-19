"""Cards 386/387: vínculo PSN completo (Sony testada, PlayStation App e consulta PS5) imposto no servidor."""
import pytest

from app.core import security
from app.core.db import insert, tx
from app.core.errors import AppError
from app.routers import psn_accounts
from app.services import ps5_discovery, psn_link_gates
from test_owner import _owner

DEVICE = {'platform': 'PS5', 'name': 'PS5 da sala', 'remoteplay_enabled': True, 'duid': 'a' * 64}


def _setting(value):
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled',%s) on conflict(key) do update set value=%s",
                     (value, value))


def _account(user, *, tested=True):
    with tx() as conn:
        return insert(conn, 'psn_accounts', {'label': f'conta-{security.new_token()[:6]}', 'status': 'linked', 'owner_user_id': user['id'],
                                             'credentials_enc': security.encrypt('{"access_token":"A","refresh_token":"R","expires_at":9999999999}')})


def _test(account_id):
    with tx() as conn:
        conn.execute('update psn_accounts set sony_tested_at=now() where id=%s', (account_id,))


def test_consulta_ps5_exige_sony_testada_e_nao_vaza_conta_alheia(world, monkeypatch):
    _setting('false')
    api, user = _owner('dono_q1')
    other_api, _ = _owner('dono_q2')
    acc = _account(user)
    monkeypatch.setattr(ps5_discovery, '_server_devices', lambda creds: ([DEVICE], None))
    r = api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={})
    assert r.status_code == 409 and r.json()['code'] == 'sony_not_tested'
    assert other_api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={}).status_code == 404
    _test(acc['id'])
    r = api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['queried'] is True and body['devices'][0]['name'] == 'PS5 da sala'
    assert 'duid' not in body['devices'][0] and 'a' * 64 not in r.text
    listed = [a for a in api.get('/owner/psn-accounts').json() if a['id'] == str(acc['id'])][0]
    assert listed['ps5_queried'] is True


def test_consulta_sem_ps5_nao_conclui_e_novo_login_zera(world, monkeypatch):
    _setting('false')
    api, user = _owner('dono_q3')
    acc = _account(user)
    _test(acc['id'])
    monkeypatch.setattr(ps5_discovery, '_server_devices', lambda creds: ([{'platform': 'PS4', 'name': 'PS4'}], None))
    body = api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={}).json()
    assert body == {'devices': [], 'queried': False}
    monkeypatch.setattr(ps5_discovery, '_server_devices', lambda creds: ([DEVICE], None))
    assert api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={}).json()['queried'] is True
    with tx() as conn:   # novo login Sony zera o teste e, com ele, a consulta
        conn.execute('update psn_accounts set sony_tested_at=null where id=%s', (acc['id'],))
        assert psn_link_gates.ps5_query_ok(conn, acc['id']) is False
    _test(acc['id'])
    with tx() as conn:
        assert psn_link_gates.ps5_query_ok(conn, acc['id']) is False   # consulta anterior ao reteste não vale
    listed = [a for a in api.get('/owner/psn-accounts').json() if a['id'] == str(acc['id'])][0]
    assert listed['ps5_queried'] is False


def test_consulta_exige_playstation_app_quando_recurso_ligado(world, monkeypatch):
    _setting('true')
    api, user = _owner('dono_q4')
    acc = _account(user)
    _test(acc['id'])
    monkeypatch.setattr(ps5_discovery, '_server_devices', lambda creds: ([DEVICE], None))
    r = api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={})
    assert r.status_code == 409 and r.json()['code'] == 'psapp_not_linked'
    _setting('false')


def test_admin_consulta_ps5_recusada_fora_de_ordem(world):
    from conftest import admin_api
    _setting('false')
    admin, _ = admin_api()
    with tx() as conn:
        acc = insert(conn, 'psn_accounts', {'label': 'admin-q', 'status': 'linked', 'agent_id': world['agent']['id']})
    r = admin.post(f"/admin/psn-accounts/{acc['id']}/devices")
    assert r.status_code == 409 and r.json()['code'] == 'sony_not_tested'
    assert admin.get('/admin/psn-accounts').json()[0].keys() >= {'sony_tested', 'ps5_queried'}


def test_perfil_do_console_exige_sony_testada(world):
    from app.services import console_profiles as profiles
    _setting('false')
    owner = _owner('dono_perfil')[1]
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
        acc = insert(conn, 'psn_accounts', {'label': 'perf', 'status': 'linked', 'owner_user_id': owner['id'],
                                            'agent_id': world['agent']['id'], 'account_id': 'KgAAAAAAAAA='})
    with pytest.raises(AppError) as e:
        with tx(owner['id']) as conn:
            profiles.propose(conn, world['console']['id'], str(owner['id']), 'Perfil', acc['id'], 0, 'PSN_ID')
    assert e.value.code == 'sony_not_tested'


# ---- revisão do PR 519: gates reais (sem mockar _psapp_active/_profile_filled nos bloqueios) -------------------------
def _activate_app(owner_user, acc):
    """Vínculo do PlayStation App ativo pelo serviço real (aceite + MFA do admin), sem atalhos no estado."""
    from conftest import admin_api
    from app.core.deps import load_principal
    from test_psapp_link_data import activate
    api, admin_user = admin_api(f'psapp_gate_{security.new_token()[:5]}')
    p = load_principal(api.c.cookies.get('lp_session'))
    with tx() as conn:
        conn.execute("update psn_accounts set account_id='12345', online_id='Player_1' where id=%s", (acc['id'],))
    activate({'p': p, 'user': admin_user, 'account': acc})


def test_consulta_vale_so_depois_do_ultimo_vinculo_do_app_real(world, monkeypatch):
    _setting('true')
    api, user = _owner('dono_gate_app')
    acc = _account(user)
    _test(acc['id'])
    _activate_app(user, acc)
    monkeypatch.setattr(ps5_discovery, '_server_devices', lambda creds: ([DEVICE], None))
    assert api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={}).json()['queried'] is True
    with tx() as conn:
        assert psn_link_gates.ps5_query_ok(conn, acc['id']) is True
        done = conn.execute('update psapp_links set confirmed_at=clock_timestamp(), revision=revision+1 where psn_account_id=%s', (acc['id'],))
        assert done.rowcount == 1
        seen = conn.execute('''select l.confirmed_at, (select max(occurred_at) from audit_logs where action=%s and record_id=%s) q
                               from psapp_links l where l.psn_account_id=%s''', (psn_link_gates.QUERY_ACTION, str(acc['id']), acc['id'])).fetchone()
        assert psn_link_gates.ps5_query_ok(conn, acc['id']) is False, seen   # novo vínculo do App invalida a consulta anterior
    assert api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={}).json()['queried'] is True
    with tx() as conn:
        assert psn_link_gates.ps5_query_ok(conn, acc['id']) is True
    _setting('false')


def test_step2_state_le_a_consulta_da_auditoria_e_envio_exige_console_escolhido(world, monkeypatch):
    from test_owner_agent_draft import _gate_console, _missing
    _setting('true')
    api, user = _owner('dono_gate_audit')
    cid, aid = _gate_console(api, user, 'PS5', 'GATE-AUD')
    _activate_app(user, {'id': aid})
    s2 = api.get(f'/owner/consoles/{cid}/review').json()['step2']
    assert s2['psapp_linked'] is True and s2['ps5_queried'] is False
    monkeypatch.setattr(ps5_discovery, '_server_devices', lambda creds: ([DEVICE], None))
    assert api.post(f'/owner/psn-accounts/{aid}/ps5-query', json={}).json()['queried'] is True
    review = api.get(f'/owner/consoles/{cid}/review').json()
    assert review['step2']['ps5_queried'] is True          # etapa do assistente concluída pela consulta
    assert 'Consulte o PS5' in _missing(api, cid)          # mas o envio ainda exige o console escolhido (PRs 485/492)
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 422
    with tx() as conn:
        conn.execute('''update consoles set owner_pending = owner_pending || jsonb_build_object('connection',
                        jsonb_build_object('ps5_selection_id', gen_random_uuid()::text)) where id=%s''', (cid,))
    assert 'Consulte o PS5' not in _missing(api, cid)
    _setting('false')


def test_consulta_com_remote_play_desligado_nao_conta(world, monkeypatch):
    _setting('false')
    api, user = _owner('dono_gate_rp')
    acc = _account(user)
    _test(acc['id'])
    off = {**DEVICE, 'remoteplay_enabled': False}
    monkeypatch.setattr(ps5_discovery, '_server_devices', lambda creds: ([off], None))
    body = api.post(f"/owner/psn-accounts/{acc['id']}/ps5-query", json={}).json()
    assert body['queried'] is False and 'Remote Play' in body['devices'][0]['message']
    with tx() as conn:
        assert psn_link_gates.ps5_query_ok(conn, acc['id']) is False


def test_admin_devices_e_perfil_exigem_playstation_app_quando_recurso_ligado(world):
    from conftest import admin_api
    _setting('true')
    admin, _ = admin_api()
    with tx() as conn:
        acc = insert(conn, 'psn_accounts', {'label': 'admin-app', 'status': 'linked', 'agent_id': world['agent']['id'],
                                            'account_id': 'KgAAAAAAAAA='})
        conn.execute('update psn_accounts set sony_tested_at=now() where id=%s', (acc['id'],))
    r = admin.post(f"/admin/psn-accounts/{acc['id']}/devices")
    assert r.status_code == 409 and r.json()['code'] == 'psapp_not_linked'
    owner = _owner('dono_gate_prop')[1]
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner['id'], acc['id']))
        conn.execute("update console_connection_configs set psn_account_id=%s where console_id=%s", (acc['id'], world['console']['id']))
    from app.services import console_profiles as profiles
    with pytest.raises(AppError) as e:
        with tx(owner['id']) as conn:
            profiles.propose(conn, world['console']['id'], str(owner['id']), 'Perfil', acc['id'], 0, 'PSN_ID')
    assert e.value.code == 'psapp_not_linked'
    _setting('false')


def test_envio_exige_perfil_quando_politica_do_aparelho_exige(world):
    from test_owner_agent_draft import _gate_console, _missing
    _setting('false')
    api, user = _owner('dono_gate_perfil')
    cid, aid = _gate_console(api, user, 'PS5', 'GATE-PERF')
    assert 'Perfil do console' not in _missing(api, cid)   # exigência desligada no aparelho: respeitada
    with tx() as conn:
        conn.execute('''update physical_console_devices set profile_requirement_enabled=true
                        where id=(select physical_device_id from consoles where id=%s)''', (cid,))
    assert 'Perfil do console' in _missing(api, cid)
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 422
