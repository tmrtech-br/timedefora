"""Item 80: herança de agente PSN com consultas e travas PostgreSQL reais."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.core import security
from app.core.db import insert, tx
from app.core.errors import AppError
from app.routers.owner import prepare_owner_agent
from conftest import make_user
from test_owner import _create_existing_ps4_console


def agent(name, *, simulated=False, revoked=False):
    with tx() as conn:
        return insert(conn, 'console_agents', {
            'name': name, 'host_name': 'teste', 'status': 'online',
            'endpoint_url': 'https://agent.example',
            'outbound_token_enc': None if revoked else security.encrypt('token-ficticio'),
            'is_simulated': simulated,
        })['id']


def account(owner, agent_id=None):
    with tx() as conn:
        return insert(conn, 'psn_accounts', {
            'owner_user_id': owner['id'], 'label': 'Conta teste',
            'status': 'pending', 'agent_id': agent_id,
        })['id']


def console(owner, agent_id, code='HER-01', *, approved=True, disabled=False, column='agent_id'):
    cid = _create_existing_ps4_console(owner['id'], code, code)['id']
    assert column in ('agent_id', 'owner_onboarding_agent_id')
    with tx() as conn:
        conn.execute(f'''update consoles set {column}=%s, owner_approved_at=case when %s then now() else null end,
                        owner_review_status=case when %s then 'approved' else 'draft' end,
                        status=case when %s then 'disabled' else 'offline' end where id=%s''',
                     (agent_id, approved, approved, disabled, cid))
    return cid


def account_agent(aid):
    with tx() as conn:
        return conn.execute('select agent_id from psn_accounts where id=%s', (aid,)).fetchone()['agent_id']


def missing(owner, aid):
    with pytest.raises(AppError) as error:
        prepare_owner_agent(None, owner['id'], account_id=aid)
    assert error.value.status == 409 and error.value.code == 'owner_agent_required'
    assert account_agent(aid) is None


@pytest.mark.parametrize('column', ['agent_id', 'owner_onboarding_agent_id'])
def test_console_aprovado_do_dono_herda(world, column):
    owner = make_user('heranca', roles=('owner',))
    ag = agent('agente-heranca')
    aid = account(owner)
    console(owner, ag, column=column)
    assert prepare_owner_agent(None, owner['id'], account_id=aid) == ag
    assert account_agent(aid) == ag


def test_console_de_outro_dono_nao_e_utilizado(world):
    owner = make_user('heranca_dono', roles=('owner',))
    other = make_user('heranca_outro', roles=('owner',))
    aid = account(owner)
    console(other, agent('agente-outro'))
    missing(owner, aid)


@pytest.mark.parametrize('approved,disabled,revoked,simulated', [
    (False, False, False, False), (True, True, False, False),
    (True, False, True, False), (True, False, False, True),
])
def test_console_ou_agente_invalido_nao_herda(world, approved, disabled, revoked, simulated):
    owner = make_user('heranca_invalida', roles=('owner',))
    aid = account(owner)
    ag = agent('agente-invalido', revoked=revoked, simulated=simulated)
    console(owner, ag, approved=approved, disabled=disabled)
    missing(owner, aid)


def test_console_vinculado_desabilitado_ou_agente_revogado_nao_herda(world):
    owner = make_user('heranca_vinculada', roles=('owner',))
    aid = account(owner)
    cid = console(owner, agent('agente-revogado', revoked=True), disabled=True)
    with tx() as conn:
        conn.execute('update consoles set owner_requested_psn_account_id=%s where id=%s', (aid, cid))
    missing(owner, aid)
    with tx() as conn:
        conn.execute("update consoles set status='offline' where id=%s", (cid,))
    missing(owner, aid)


def test_dois_candidatos_exigem_escolha(world):
    owner = make_user('heranca_ambigua', roles=('owner',))
    aid = account(owner)
    ag = agent('agente-ambiguidade')
    console(owner, ag, 'HER-01')
    console(owner, ag, 'HER-02')
    missing(owner, aid)


def test_agente_ja_definido_nao_e_sobrescrito(world):
    owner = make_user('heranca_fixa', roles=('owner',))
    original = agent('agente-original')
    aid = account(owner, original)
    console(owner, agent('agente-console'))
    assert prepare_owner_agent(None, owner['id'], account_id=aid) == original
    assert account_agent(aid) == original


def test_chamadas_concorrentes_herdam_uma_unica_vez(world):
    owner = make_user('heranca_concorrente', roles=('owner',))
    aid = account(owner)
    ag = agent('agente-concorrente')
    console(owner, ag)
    barrier = Barrier(2)
    def run():
        barrier.wait(timeout=10)
        return prepare_owner_agent(None, owner['id'], account_id=aid)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: run(), range(2)))
    assert results == [ag, ag]
    assert account_agent(aid) == ag
    with tx() as conn:
        count = conn.execute("select count(*) n from audit_logs where action='psn.owner_agent_inherited' and record_id=%s", (str(aid),)).fetchone()['n']
    assert count == 1
