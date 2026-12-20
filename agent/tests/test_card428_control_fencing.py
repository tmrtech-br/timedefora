"""Card 428: o agente recusa reativação de uma geração de controle já revogada."""
from test_post_session_connection import client_for
from test_psn_revisao import FlakyPsnLink


def agent():
    link = FlakyPsnLink(0)
    link._on = True
    app, call = client_for(link)
    return app, call


def active(app):
    return app.state.runtimes['c1'].session_id


def test_reativacao_atrasada_de_geracao_revogada_e_recusada():
    app, call = agent()
    assert call('stream/start', session_id='s1', control_epoch=1)['ok']
    assert call('input/revoke', session_id='s1', control_epoch=1)['ok']
    assert not call('stream/start', session_id='s1', control_epoch=1)['ok']
    assert active(app) is None


def test_nova_entrada_na_mesma_sessao_reativa():
    app, call = agent()
    assert call('stream/start', session_id='s1', control_epoch=1)['ok']
    assert call('input/revoke', session_id='s1', control_epoch=1)['ok']
    assert call('stream/start', session_id='s1', control_epoch=2)['ok']
    assert active(app) == 's1'
    # revogação antiga atrasada não rebaixa a cerca
    assert call('input/revoke', session_id='s1', control_epoch=2)['ok']
    assert call('input/revoke', session_id='s1', control_epoch=1)['ok']
    assert not call('stream/start', session_id='s1', control_epoch=2)['ok']


def test_revogacao_da_anterior_cerca_mesmo_com_sucessora_ativa():
    app, call = agent()
    assert call('stream/start', session_id='s1', control_epoch=1)['ok']
    assert call('input/revoke', session_id='s1', control_epoch=1)['ok']
    assert call('stream/start', session_id='s2', control_epoch=1)['ok']
    assert call('input/revoke', session_id='s1', control_epoch=3)['ok']
    assert active(app) == 's2'
    assert call('input/revoke', session_id='s2', control_epoch=1)['ok']
    assert not call('stream/start', session_id='s1', control_epoch=3)['ok']
    assert active(app) is None


def test_agente_reiniciado_aceita_a_geracao_que_a_api_revalidou():
    app, call = agent()
    assert call('stream/start', session_id='s1', control_epoch=4)['ok']
    assert active(app) == 's1'


def test_api_antiga_sem_geracao_continua_funcionando():
    app, call = agent()
    assert call('stream/start', session_id='s1')['ok']
    assert call('input/revoke', session_id='s1')['ok']
    assert call('stream/start', session_id='s1')['ok']
