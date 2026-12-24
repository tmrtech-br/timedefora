"""Card 513: excluir a conta PSN (ou o último console dela) manda o agente apagar o token do PlayStation App."""
from datetime import timedelta

import pytest

from app.core import security, timeutil
from app.core.db import all_, insert, one, tx
from app.core.errors import AppError
from app.routers import psn_accounts
from app.services import psapp_flow as flow
from app.services.consoles import retire_console
from test_psapp_link_data import activate, link_world  # noqa: F401  (fixture)


@pytest.fixture
def agent(link_world, monkeypatch):
    """Agente falso: guarda as chamadas e responde com o que o teste escolher."""
    state = {'calls': [], 'reply': {'ok': True, 'purged': True}}

    def send(target, suffix, payload, method='POST'):
        state['calls'].append((target[0], suffix, method))
        if isinstance(state['reply'], Exception):
            raise state['reply']
        return state['reply']

    monkeypatch.setattr(psn_accounts, '_send_agent', send)
    with tx() as conn:   # o cenário padrão usa agente simulado, que não guarda PSN
        conn.execute("""update console_agents set is_simulated=false, endpoint_url='https://agent.invalid',
                        outbound_token_enc=%s""", (security.encrypt('token-sintetico'),))
    return state


def _cleanup():
    from app.services import psapp_cleanup
    return psapp_cleanup.run()


def _queued():
    with tx() as conn:
        return [r['key'].split(':', 1)[1] for r in all_(
            conn, "select key from global_settings where key like '\\_psapp\\_cleanup:%%' order by key")]


def _link(aid):
    with tx() as conn:
        return one(conn, 'select state, cleanup_pending, vault_ref from psapp_links where psn_account_id=%s', (aid,))


def _audits(aid, action):
    with tx() as conn:
        return one(conn, 'select count(*) n from audit_logs where action=%s and record_id=%s', (action, str(aid)))['n']


def _second_console(w):
    with tx() as conn:
        return insert(conn, 'consoles', {'code': 'PS5-02', 'name': 'PS5 02', 'platform_id': w['platform']['id'],
                                         'status': 'offline', 'agent_id': w['agent']['id']})


def _unbind(w):
    with tx() as conn:
        conn.execute('update console_connection_configs set psn_account_id=null where console_id=%s',
                     (w['console']['id'],))


def test_excluir_conta_apaga_o_token_no_agente(link_world, agent):
    w, aid = link_world, str(link_world['account']['id'])
    activate(w)
    _unbind(w)
    psn_accounts.remove_account_record(w['account']['id'], 'pedido de teste')
    assert _queued() == [aid]
    agent['calls'].clear()
    assert _cleanup() == 1
    [(url, suffix, method)] = agent['calls']
    assert url.endswith(f'/v1/psn/accounts/{aid}') and suffix == '/app-link/purge' and method == 'POST'
    assert _queued() == []
    assert _audits(aid, 'psn.app_link.token_removed') == 1


@pytest.mark.parametrize('reply', [AppError(503, 'psapp_unavailable', 'fora'), {'ok': True}],
                         ids=['agente_fora', 'sem_recibo'])
def test_falha_do_agente_fica_pendente_e_tenta_de_novo(link_world, agent, freeze, reply):
    w, aid = link_world, str(link_world['account']['id'])
    activate(w)
    _unbind(w)
    psn_accounts.remove_account_record(w['account']['id'], 'pedido de teste')
    agent['reply'] = reply
    assert _cleanup() == 0
    assert _queued() == [aid]
    agent['calls'].clear()
    assert _cleanup() == 0 and agent['calls'] == []      # espera o intervalo antes de insistir
    freeze(timeutil.now() + timedelta(minutes=2))
    agent['reply'] = {'ok': True, 'purged': True}
    assert _cleanup() == 1 and _queued() == []


def test_excluir_o_ultimo_console_revoga_e_apaga_o_token(link_world, agent):
    w, aid = link_world, str(link_world['account']['id'])
    activate(w)
    with tx() as conn:
        retire_console(conn, w['console']['id'])
    link = _link(aid)
    assert link['state'] == 'revoked' and link['cleanup_pending'] and link['vault_ref'] is None
    assert _queued() == [aid]
    assert _cleanup() == 1
    assert _link(aid)['cleanup_pending'] is False and _queued() == []


def test_conta_usada_em_outro_console_mantem_o_token(link_world, agent):
    w, aid = link_world, str(link_world['account']['id'])
    activate(w)
    second = _second_console(w)
    with tx() as conn:
        conn.execute('update consoles set owner_requested_psn_account_id=%s where id=%s', (aid, second['id']))
        retire_console(conn, w['console']['id'])
    assert _link(aid)['state'] == 'active' and _queued() == []


def test_outra_conta_nao_e_afetada(link_world, agent):
    w, aid = link_world, str(link_world['account']['id'])
    activate(w)
    second = _second_console(w)
    with tx() as conn:
        other = insert(conn, 'psn_accounts', {'agent_id': w['agent']['id'], 'label': 'de outro',
                                              'status': 'linked', 'account_id': '999', 'online_id': 'Other_1'})
        conn.execute("insert into psapp_links(psn_account_id) values (%s)", (other['id'],))
        conn.execute('update consoles set owner_requested_psn_account_id=%s where id=%s',
                     (other['id'], second['id']))
        retire_console(conn, w['console']['id'])
    assert _queued() == [aid]
    assert _link(other['id'])['cleanup_pending'] is False
    _cleanup()
    assert all(str(other['id']) not in url for url, _, _ in agent['calls'])


def test_vinculo_novo_ativo_nao_e_apagado_pela_fila(link_world, agent):
    """Defesa: pendência antiga nunca apaga o token de um vínculo que está ativo."""
    w, aid = link_world, str(link_world['account']['id'])
    from app.services import psapp_cleanup
    activate(w)
    with tx() as conn:
        conn.execute('insert into global_settings(key,value) values (%s,%s)',
                     (psapp_cleanup.PREFIX + aid, psapp_cleanup.entry(w['agent']['id'])))
    assert _cleanup() == 0
    assert agent['calls'] == [] and _queued() == [] and _link(aid)['state'] == 'active'


def test_novo_vinculo_e_recusado_enquanto_a_limpeza_esta_pendente(link_world, agent, monkeypatch):
    w, aid = link_world, str(link_world['account']['id'])
    from app.services import psapp_cleanup
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('psapp_link_enabled','true') "
                     "on conflict(key) do update set value='true'")
        conn.execute('insert into global_settings(key,value) values (%s,%s)',
                     (psapp_cleanup.PREFIX + aid, psapp_cleanup.entry(w['agent']['id'])))
    monkeypatch.setattr(flow, '_transport', lambda conn, a: ('https://agent.invalid', 't'))
    monkeypatch.setattr(flow, '_send', lambda *a: pytest.fail('não pode chamar o agente'))
    token = flow.start(w['p'], w['account']['id'], flow.authorization.StartIn(
        password=w['user']['password'], action='link', version=flow.authorization.VERSION))['authorization']
    with pytest.raises(AppError) as error:
        flow.identify(w['p'], w['account']['id'], flow.IdentifyIn(authorization=token, revision=1, npsso='x'))
    assert error.value.code == 'psapp_relink'


def test_proprietario_troca_a_conta_do_unico_console(world):
    from test_owner import _create_existing_ps4_console, _owner
    api, user = _owner('dono_513')
    console = str(_create_existing_ps4_console(user['id'], 'C513-1', 'Console')['id'])
    with tx() as conn:
        agent_id = world['agent']['id']
        conn.execute('update consoles set agent_id=%s where id=%s', (agent_id, console))
        first, second = (insert(conn, 'psn_accounts', {'label': label, 'status': 'linked', 'agent_id': agent_id,
                                                      'owner_user_id': user['id']})['id'] for label in ('a', 'b'))
        conn.execute('insert into psapp_links(psn_account_id) values (%s)', (first,))
    url = f'/owner/consoles/{console}/connection'
    assert api.put(url, json={'psn_account_id': str(first)}).status_code == 200
    assert _queued() == []
    r = api.put(url, json={'psn_account_id': str(second)})
    assert r.status_code == 200, r.text
    assert _queued() == [str(first)]
