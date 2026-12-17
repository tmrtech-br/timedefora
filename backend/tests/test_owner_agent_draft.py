"""Card 396 fase 1: o rascunho do proprietário nunca fica preso por falta de agente; só a publicação exige aprovação."""
import pytest

from app.core import security
from app.core.db import insert, tx
from conftest import admin_api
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
    assert 'equipe precisa liberar o agente' in r.json()['message']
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
