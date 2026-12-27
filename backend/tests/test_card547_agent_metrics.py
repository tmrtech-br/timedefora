"""Card 547: histórico curto de métricas do PC do agente, gravado pelo heartbeat."""
from datetime import timedelta

from app.core.db import tx
from conftest import admin_api, at

METRICS = {'cpu_pct': 42.5, 'ram_pct': 61, 'nvenc_used': 2, 'nvenc_total': 4, 'loop_stalls': 1, 'sessions': 2}


def agent(api, name='pc-metricas'):
    created = api.post('/admin/agents', json={'name': name, 'host_name': 'pc'})
    assert created.status_code == 201, created.text
    return created.json()


def beat(api, token, body):
    response = api.post('/agents/heartbeat', json=body, headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200, response.text
    return response


def samples():
    with tx() as conn:
        return conn.execute('select * from agent_metric_samples order by sampled_at, agent_id').fetchall()


def test_grava_um_ponto_por_minuto_por_agente(freeze):
    freeze(at(1, 10))
    api, _ = admin_api()
    first, second = agent(api), agent(api, 'pc-2')
    beat(api, first['agent_token'], {'metrics': METRICS})
    freeze(at(1, 10) + timedelta(seconds=30))
    beat(api, first['agent_token'], {'metrics': {**METRICS, 'cpu_pct': 99}})
    beat(api, second['agent_token'], {'metrics': METRICS})
    rows = samples()
    assert len(rows) == 2
    row = next(r for r in rows if str(r['agent_id']) == first['id'])
    assert {k: float(row[k]) for k in METRICS} == {k: float(v) for k, v in METRICS.items()}
    freeze(at(1, 10, 1))
    beat(api, first['agent_token'], {'metrics': METRICS})
    assert len(samples()) == 3


def test_agente_antigo_sem_metricas_continua_aceito_e_nada_e_gravado(freeze):
    freeze(at(1, 10))
    api, _ = admin_api()
    token = agent(api)['agent_token']
    beat(api, token, {'agent_version': '1.0', 'consoles': []})
    beat(api, token, {})
    assert samples() == []


def test_poda_apaga_so_o_que_passou_de_24h_do_proprio_agente(freeze):
    freeze(at(1, 10))
    api, _ = admin_api()
    first, second = agent(api), agent(api, 'pc-2')
    beat(api, first['agent_token'], {'metrics': METRICS})
    beat(api, second['agent_token'], {'metrics': METRICS})
    freeze(at(1, 11))
    beat(api, first['agent_token'], {'metrics': METRICS})
    freeze(at(2, 10, 1))
    beat(api, first['agent_token'], {'metrics': METRICS})
    mine = [r['sampled_at'] for r in samples() if str(r['agent_id']) == first['id']]
    assert mine == [at(1, 11), at(2, 10, 1)]
    assert len([r for r in samples() if str(r['agent_id']) == second['id']]) == 1


def test_valores_invalidos_ou_extras_nao_derrubam_o_heartbeat_nem_sao_gravados(freeze):
    freeze(at(1, 10))
    api, _ = admin_api()
    token = agent(api)['agent_token']
    for bad in ('texto', [1], {}, {'cpu_pct': 101, 'ram_pct': -1, 'sessions': True,
                                  'nvenc_used': 10 ** 30, 'loop_stalls': 1.5, 'usuario': 'x' * 10000}):
        beat(api, token, {'metrics': bad})
    assert samples() == []
    beat(api, token, {'metrics': {'cpu_pct': 10, 'ram_pct': 'x', 'segredo': 'y'}})
    row = samples()[0]
    assert float(row['cpu_pct']) == 10 and row['ram_pct'] is None and 'segredo' not in row


def test_sem_a_migracao_o_heartbeat_continua_respondendo(freeze):
    freeze(at(1, 10))
    api, _ = admin_api()
    created = agent(api)
    with tx() as conn:
        conn.execute('alter table agent_metric_samples rename to agent_metric_samples_ausente')
    try:
        beat(api, created['agent_token'], {'metrics': METRICS})
        status = next(a for a in api.get('/admin/agents').json() if a['id'] == created['id'])['status']
        assert status == 'online'
    finally:
        with tx() as conn:
            conn.execute('alter table agent_metric_samples_ausente rename to agent_metric_samples')


def test_tabela_nova_tem_rls_sem_politica_nem_acesso_do_navegador():
    with tx() as conn:
        table = conn.execute("""select relrowsecurity from pg_class
                                where oid = 'public.agent_metric_samples'::regclass""").fetchone()
        policies = conn.execute("select 1 from pg_policies where tablename='agent_metric_samples'").fetchall()
        grants = conn.execute("""select grantee from information_schema.role_table_grants
                                 where table_name='agent_metric_samples'
                                 and grantee in ('PUBLIC','anon','authenticated')""").fetchall()
    assert table['relrowsecurity'] and policies == [] and grants == []


def test_tentativa_de_gravar_so_uma_vez_por_minuto_mesmo_com_falha(freeze, monkeypatch):
    from app.services import agent_metrics

    calls = []

    def broken(*args):
        calls.append(args)
        raise RuntimeError('banco indisponível')

    monkeypatch.setattr(agent_metrics, 'record', broken)
    freeze(at(1, 10))
    api, _ = admin_api()
    token = agent(api)['agent_token']
    beat(api, token, {'metrics': METRICS})
    freeze(at(1, 10) + timedelta(seconds=30))
    beat(api, token, {'metrics': METRICS})
    assert len(calls) == 1
    freeze(at(1, 10, 1))
    beat(api, token, {'metrics': METRICS})
    assert len(calls) == 2
