"""Card 587: sessão encerrada continua legível depois que o console perde o método de conexão."""
from app.core.db import tx

from test_avaliacao_sessao import finished, playing


def unconfigure(console_id):
    with tx() as conn:
        conn.execute("update console_connection_configs set method='unconfigured' where console_id=%s", (console_id,))


def test_sessao_encerrada_continua_legivel_sem_metodo_de_conexao(world, freeze):
    api, sid = finished(world, freeze)
    before = api.get(f'/sessions/{sid}').json()
    unconfigure(world['console']['id'])

    res = api.get(f'/sessions/{sid}')

    assert res.status_code == 200, res.text
    body = res.json()
    assert body['status'] == 'ended' and body['end_reason'] == before['end_reason']
    assert body['simulated'] == before['simulated']
    assert body['metrics'] is None


def test_sessao_em_andamento_nao_quebra_sem_metodo_de_conexao(world, freeze):
    api, sid = playing(world, freeze)
    unconfigure(world['console']['id'])

    res = api.get(f'/sessions/{sid}')

    assert res.status_code == 200, res.text
    assert res.json()['status'] in ('ready', 'active') and res.json()['metrics'] is None
