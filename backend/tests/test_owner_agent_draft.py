"""Card 396 fase 1: o rascunho do proprietário nunca fica preso por falta de agente; só a publicação exige aprovação."""
import pytest

from app.core import security
from app.core.db import insert, tx
from conftest import add_pix, admin_api
from test_owner import _create_existing_ps4_console, _owner


def _agent(name, *, released=True, simulated=False):
    with tx() as conn:
        return str(insert(conn, 'console_agents', {
            'name': name, 'host_name': 'pc', 'is_simulated': simulated, 'status': 'online',
            'endpoint_url': 'https://agente.exemplo', 'outbound_token_enc': security.encrypt('tok'),
            'available_to_owners': released})['id'])


def _console_agent(cid):
    with tx() as conn:
        return conn.execute('select owner_onboarding_agent_id a from consoles where id=%s', (cid,)).fetchone()['a']


def _account_agent(aid):
    with tx() as conn:
        return conn.execute('select agent_id a from psn_accounts where id=%s', (aid,)).fetchone()['a']


def _notices():
    with tx() as conn:
        return conn.execute("select count(*) n from notifications where dedupe_key like 'owner_no_agent:%'").fetchone()['n']


def test_um_agente_liberado_associa_console_e_conta_automaticamente(world):
    api, user = _owner('dono_auto')
    agent = _agent('unico')
    _agent('nao-liberado', released=False)
    _agent('simulado', simulated=True)
    cid = str(_create_existing_ps4_console(user['id'], 'AUTO-01', 'PS4 auto')['id'])
    assert api.get('/owner/consoles').json()[0]['agent_state'] == 'auto_available'   # leitura não grava
    assert _console_agent(cid) is None
    acc = api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-auto'}).json()
    assert str(_console_agent(cid)) == agent and str(_account_agent(acc['id'])) == agent
    assert api.get('/owner/consoles').json()[0]['agent_state'] == 'assigned'
    # a conta já herdou o agente do console: a atribuição explícita é idempotente
    assert api.put(f"/owner/psn-accounts/{acc['id']}/agent", json={'console_id': cid}).json() == {'ok': True}


def test_conta_sem_agente_herda_o_agente_ao_vincular_ao_console(world):
    api, user = _owner('dono_herda')
    cid = str(_create_existing_ps4_console(user['id'], 'HER-01', 'PS4 herda')['id'])
    acc = api.post('/owner/psn-accounts', json={'label': 'conta-solta'}).json()    # sem console e sem agente liberado
    assert _account_agent(acc['id']) is None
    agent = _agent('depois')
    assert api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': acc['id']}).status_code == 200
    assert str(_console_agent(cid)) == agent and str(_account_agent(acc['id'])) == agent


def test_sem_agente_liberado_cadastro_salva_avisa_a_equipe_e_pendencia_retoma(world):
    admin_api('chefe_sem_agente')         # equipe ativa a ser alertada
    api, user = _owner('dono_sem')
    cid = str(_create_existing_ps4_console(user['id'], 'SEM-01', 'PS4 sem agente')['id'])
    acc = api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-sem'})
    assert acc.status_code == 201, acc.text            # cadastro nunca barrado
    acc = acc.json()
    assert api.get('/owner/consoles').json()[0]['agent_state'] == 'pending_team'
    r = api.put(f"/owner/psn-accounts/{acc['id']}/agent", json={'console_id': cid})
    assert r.status_code == 409 and r.json()['code'] == 'agent_pending_team'
    assert 'equipe precisa liberar o agente' in r.json()['detail']
    assert _notices() >= 1                              # alerta sobrevive ao 409
    assert api.put(f'/owner/consoles/{cid}/availability', json={'min_minutes': 10, 'max_minutes': 60, 'rate_unit': 'minute', 'rate_cents': 100}).status_code == 200
    # equipe libera o agente: a próxima ação retoma sozinha
    agent = _agent('liberado-depois')
    assert api.put(f"/owner/psn-accounts/{acc['id']}/agent", json={'console_id': cid}).status_code == 200
    assert str(_account_agent(acc['id'])) == agent


def test_dois_agentes_exigem_escolha_explicita_e_nunca_adivinham(world):
    api, user = _owner('dono_dois')
    a, b = _agent('a'), _agent('b')
    cid = str(_create_existing_ps4_console(user['id'], 'DOIS-01', 'PS4 dois')['id'])
    acc = api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-dois'}).json()
    assert _console_agent(cid) is None
    r = api.put(f"/owner/psn-accounts/{acc['id']}/agent", json={'console_id': cid})
    assert r.status_code == 409 and r.json()['code'] == 'agent_choice_required'
    assert api.patch(f'/owner/consoles/{cid}', json={'agent_id': b}).status_code == 200
    assert api.put(f"/owner/psn-accounts/{acc['id']}/agent", json={'console_id': cid}).status_code == 200
    assert str(_account_agent(acc['id'])) == b != a


def test_nao_sobrescreve_agente_existente_nem_mexe_em_console_aprovado_nem_de_outro_dono(world):
    api, user = _owner('dono_fixo')
    other_api, other = _owner('dono_outro')
    first = _agent('primeiro')
    cid = str(_create_existing_ps4_console(user['id'], 'FIX-01', 'PS4 fixo')['id'])
    assert api.patch(f'/owner/consoles/{cid}', json={'agent_id': first}).status_code == 200
    _agent('segundo')                                    # agora 2 liberados: o escolhido permanece
    acc = api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-fixa'}).json()
    assert str(_console_agent(cid)) == first and str(_account_agent(acc['id'])) == first
    # console aprovado sem agente (estado anômalo) não é alterado pelo auto-associar
    ocid = str(_create_existing_ps4_console(other['id'], 'FIX-02', 'PS4 aprovado')['id'])
    with tx() as conn:
        conn.execute("update consoles set owner_approved_at=now(), owner_review_status='approved' where id=%s", (ocid,))
    other_api.post('/owner/psn-accounts', json={'console_id': ocid, 'label': 'conta-aprov'})
    assert _console_agent(ocid) is None
    # isolamento: dono não mexe em console de outro
    assert api.post('/owner/psn-accounts', json={'console_id': ocid, 'label': 'invasor'}).status_code == 404
    assert _console_agent(ocid) is None


def test_publicacao_segue_exigindo_aprovacao_mesmo_com_agente_automatico(world):
    api, user = _owner('dono_pub')
    _agent('unico-pub')
    cid = str(_create_existing_ps4_console(user['id'], 'PUB-01', 'PS4 pub')['id'])
    api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-pub'})
    r = api.post(f'/owner/consoles/{cid}/publish')
    assert r.status_code == 409 and r.json()['code'] == 'not_approved'
    r = api.post(f'/owner/consoles/{cid}/submit')
    assert r.status_code == 422 and r.json()['code'] == 'incomplete'      # envio ainda valida o cadastro completo
    review = api.get(f'/owner/consoles/{cid}/review').json()
    assert review['agent_state'] == 'assigned' and review['step2']['can_continue'] is False
    assert review['step2']['sony_linked'] is False
    with tx() as conn:
        assert conn.execute('select is_published, owner_approved_at from consoles where id=%s', (cid,)).fetchone() == {
            'is_published': False, 'owner_approved_at': None}


def test_conta_com_agente_proprio_nao_faz_console_receber_outro_agente(world):
    api, user = _owner('dono_divergente')
    x = _agent('agente-da-conta', released=False)      # atribuído pela equipe, não liberado a proprietários
    _agent('unico-liberado')
    cid = str(_create_existing_ps4_console(user['id'], 'DIV-01', 'PS4 divergente')['id'])
    with tx() as conn:
        acc = insert(conn, 'psn_accounts', {'agent_id': x, 'label': 'conta-x', 'status': 'pending', 'owner_user_id': user['id']})
    r = api.put(f'/owner/consoles/{cid}/connection', json={'psn_account_id': str(acc['id'])})
    assert r.status_code == 200, r.text                 # rascunho salva
    assert _console_agent(cid) is None                  # nenhum agente divergente associado
    assert str(_account_agent(acc['id'])) == x
    r = api.put(f"/owner/psn-accounts/{acc['id']}/agent", json={'console_id': cid})
    assert r.status_code == 409 and r.json()['code'] == 'agent_already_set'


def test_agent_state_de_console_aprovado_ou_em_analise_nao_promete_auto_associacao(world):
    api, user = _owner('dono_estado')
    _agent('unico-estado')
    cid = str(_create_existing_ps4_console(user['id'], 'EST-01', 'PS4 estado')['id'])
    assert api.get('/owner/consoles').json()[0]['agent_state'] == 'auto_available'
    with tx() as conn:
        conn.execute("update consoles set owner_review_status='submitted' where id=%s", (cid,))
    assert api.get('/owner/consoles').json()[0]['agent_state'] == 'pending_team'
    assert api.get(f'/owner/consoles/{cid}/review').json()['agent_state'] == 'pending_team'
    api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-estado'})
    assert _console_agent(cid) is None                  # em análise: intocado


def test_auditoria_da_associacao_automatica_e_heranca(world):
    api, user = _owner('dono_audit')
    _agent('unico-audit')
    cid = str(_create_existing_ps4_console(user['id'], 'AUD-01', 'PS4 audit')['id'])
    api.post('/owner/psn-accounts', json={'console_id': cid, 'label': 'conta-audit'})
    with tx() as conn:
        events = {r['action'] for r in conn.execute("select action from audit_logs where action in ('owner.agent_auto_assigned','psn.account_created')").fetchall()}
    assert 'owner.agent_auto_assigned' in events


# ---- gate novo do envio (card 387): PlayStation App + consulta PS5 -------------------------------------------------
def _enable_psapp(on=True):
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled',%s) on conflict(key) do update set value=excluded.value",
                     ('true' if on else 'false',))


def _gate_console(api, user, platform, code):
    if platform == 'PS5':
        with tx() as conn:
            add_pix(conn, user['id'])
        cid = api.post('/owner/consoles', json={'code': code, 'name': f'{platform} gate', 'platform_code': 'PS5'}).json()['id']
    else:
        cid = str(_create_existing_ps4_console(user['id'], code, 'PS4 gate')['id'])
    acc = api.post('/owner/psn-accounts', json={'console_id': cid, 'label': f'conta-{code.lower()}'}).json()
    with tx() as conn:
        conn.execute("update psn_accounts set status='linked', sony_tested_at=now(), credentials_enc=%s where id=%s", (security.encrypt('{}'), acc['id']))
    return cid, acc['id']


def _missing(api, cid):
    return ' | '.join(api.get(f'/owner/consoles/{cid}/review').json()['missing'])


def test_envio_ps5_com_recurso_ligado_exige_playstation_app_e_consulta(world, monkeypatch):
    from app.routers import owner
    _enable_psapp(True)
    api, user = _owner('dono_gate_ps5')
    cid, aid = _gate_console(api, user, 'PS5', 'GATE-PS5')
    assert 'Vincule o PlayStation App' in _missing(api, cid)
    s2 = api.get(f'/owner/consoles/{cid}/review').json()['step2']
    assert s2['sony_linked'] is True and s2['psapp_linked'] is False and s2['can_continue'] is False
    assert api.post(f'/owner/consoles/{cid}/submit').status_code == 422
    # PlayStation App vinculado, sem consulta do PS5
    monkeypatch.setattr(owner, '_psapp_active', lambda conn, account_id: True)
    assert 'Consulte o PS5' in _missing(api, cid) and 'PlayStation App' not in _missing(api, cid)
    assert api.get(f'/owner/consoles/{cid}/review').json()['step2']['ps5_queried'] is False
    # consulta feita (proposta de conexão com a seleção)
    with tx() as conn:
        conn.execute('''update consoles set owner_pending = owner_pending || jsonb_build_object('connection', jsonb_build_object('ps5_selection_id', gen_random_uuid()::text))
                        where id=%s''', (cid,))
    assert 'Consulte o PS5' not in _missing(api, cid) and 'PlayStation App' not in _missing(api, cid)
    # perfil não exigido pela política do aparelho (padrão): não bloqueia "Salvar e continuar"
    s2 = api.get(f'/owner/consoles/{cid}/review').json()['step2']
    assert s2['ps5_queried'] is True and s2['profile_required'] is False and s2['can_continue'] is True
    # card 387: política exigindo o perfil -> sem o Perfil preenchido, "Salvar e continuar" bloqueia no servidor
    with tx() as conn:
        conn.execute('''update physical_console_devices set profile_requirement_enabled=true
                        where id=(select physical_device_id from consoles where id=%s)''', (cid,))
    s2 = api.get(f'/owner/consoles/{cid}/review').json()['step2']
    assert s2['profile_required'] is True and s2['profile_filled'] is False and s2['can_continue'] is False
    monkeypatch.setattr(owner, '_profile_filled', lambda conn, console_id, acc_id: True)
    assert api.get(f'/owner/consoles/{cid}/review').json()['step2']['can_continue'] is True


def test_envio_ps5_com_recurso_desligado_e_ps4_nao_exigem_playstation_app(world, monkeypatch):
    _enable_psapp(False)
    api, user = _owner('dono_gate_off')
    cid, _ = _gate_console(api, user, 'PS5', 'GATE-OFF')
    assert 'PlayStation App' not in _missing(api, cid) and 'Consulte o PS5' not in _missing(api, cid)
    assert api.get(f'/owner/consoles/{cid}/review').json()['step2']['can_continue'] is True
    _enable_psapp(True)
    cid4, _ = _gate_console(api, user, 'PS4', 'GATE-PS4')
    assert 'PlayStation App' not in _missing(api, cid4) and 'Consulte o PS5' not in _missing(api, cid4)
    s4 = api.get(f'/owner/consoles/{cid4}/review').json()['step2']
    assert s4['can_continue'] is True and s4['profile_required'] is False and s4['profile_filled'] is False
