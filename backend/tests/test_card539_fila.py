"""Card 539: fila com muita gente. Menos idas ao banco, cache curto sem misturar usuário e sobra de conexão
para a renovação da autorização das sessões."""
import asyncio
import threading
import time

import httpx
import psycopg
import pytest

from app import main as main_module
from app.core import polling_gate, public_cache
from app.core.db import insert, tx
from app.core.db_egress import EgressCursor
from app.main import app
from app.routers import play
from app.services import maintenance
from conftest import Api, admin_api, at, login, make_user, pay, reserve


@pytest.fixture
def cache_on(monkeypatch):
    monkeypatch.setenv('PUBLIC_CACHE_TTL_SECONDS', '10')
    public_cache.clear()
    yield
    public_cache.clear()


@pytest.fixture
def queries(monkeypatch):
    """Conta comandos enviados ao banco e transações explícitas (cada uma custa BEGIN e COMMIT)."""
    log = []
    execute, enter = EgressCursor.execute, psycopg.Transaction.__enter__

    def counted(self, query, *args, **kwargs):
        log.append(str(query))
        return execute(self, query, *args, **kwargs)

    def counted_tx(self):
        log.append('BEGIN')
        return enter(self)

    monkeypatch.setattr(EgressCursor, 'execute', counted)
    monkeypatch.setattr(psycopg.Transaction, '__enter__', counted_tx)
    return log


def _queued(world, name, **booking):
    api = login(make_user(name))
    r = reserve(api, world, 10, **booking)
    assert r.status_code < 300, r.text
    assert pay(api, r.json()['id']).status_code == 200
    return api, r.json()['id']


def test_me_queues_usa_duas_consultas_sem_transacao_e_sem_n_mais_um(world, cache_on, queries):
    api, _ = _queued(world, 'um')
    for _ in range(2):
        r = reserve(api, world, 10)
        assert pay(api, r.json()['id']).status_code == 200
    public_cache.clear()
    queries.clear()
    assert len(api.get('/me/queues').json()) == 3
    cold = list(queries)
    queries.clear()
    assert len(api.get('/me/queues').json()) == 3
    assert len(cold) <= 4 and len(queries) <= 2, (cold, queries)  # usuário logado + reservas
    assert 'BEGIN' not in cold


def test_resposta_igual_a_da_reserva(world, cache_on):
    api, rid = _queued(world, 'igual')
    mine = api.get('/me/queues').json()[0]
    detail = api.get(f'/reservations/{rid}').json()
    for key in ('id', 'code', 'status', 'mode', 'minutes', 'starts_at', 'ends_at', 'price_cents', 'discount_cents',
                'total_cents', 'game', 'console_name', 'session', 'payment', 'cancellation_request', 'public_queue'):
        assert mine[key] == detail[key], key
    assert mine['queue'] == {'position': 1, 'status': 'next'} and mine['console_id'] == str(world['console']['id'])


def test_cache_da_fila_nunca_mistura_usuarios(world, cache_on):
    first, first_id = _queued(world, 'primeiro')
    assert first.get('/me/queues').json()[0]['queue']['position'] == 1  # aquece o cache do console
    second, second_id = _queued(world, 'segundo')
    for api, rid, position in ((second, second_id, 2), (first, first_id, 1), (second, second_id, 2)):
        r = api.get('/me/queues')
        data = r.json()
        assert [x['id'] for x in data] == [rid] and data[0]['queue']['position'] == position
        assert [x['is_me'] for x in data[0]['public_queue']] == [position == 1, position == 2]
        assert 'user_id' not in r.text
    assert login(make_user('fora')).get('/me/queues').json() == []
    assert Api().get('/me/queues').status_code == 401


def test_entrar_e_cancelar_aparecem_na_hora_para_quem_ja_estava_na_fila(world, cache_on):
    first, first_id = _queued(world, 'primeiro')
    assert len(first.get('/me/queues').json()[0]['public_queue']) == 1
    # antecedência suficiente para o cancelamento ser automático
    second, second_id = _queued(world, 'segundo', mode='scheduled', start_at=at(2, 9, 30))
    assert len(first.get('/me/queues').json()[0]['public_queue']) == 2
    r = second.post(f'/reservations/{second_id}/cancel', json={'reason': 'mudei de ideia'})
    assert r.status_code == 200, r.text
    assert second.get('/me/queues').json() == []
    assert len(first.get('/me/queues').json()[0]['public_queue']) == 1


def test_fila_gravada_por_fora_nao_esconde_a_reserva_do_dono(world, cache_on):
    """Cache velho sem a reserva do próprio jogador: relê em vez de sumir com ela."""
    first, _ = _queued(world, 'primeiro')
    assert first.get('/me/queues').json()
    with tx() as conn:
        user = make_user('direto')
        insert(conn, 'reservations', dict(code='DIRETO-539', user_id=user['id'], game_id=world['game']['id'],
            console_id=world['console']['id'], assignment_id=world['assignment']['id'], mode='queue', minutes=10,
            starts_at=at(3, 10), ends_at=at(3, 11), blocked_until=at(3, 11), hold_expires_at=at(3, 11),
            price_cents=100, total_cents=100, status='confirmed'))
    data = login(user).get('/me/queues').json()
    assert [x['code'] for x in data] == ['DIRETO-539'] and data[0]['queue']['position'] == 2


def test_maintenance_vem_da_memoria_e_salvar_descarta_na_hora(world, cache_on, queries):
    admin, _ = admin_api()
    anon = Api()
    assert anon.get('/maintenance').json() == {'state': 'off'}
    queries.clear()
    assert admin.get('/maintenance').json() == {'state': 'off'}  # logado: nem a sessão é consultada
    assert anon.get('/maintenance').json() == {'state': 'off'}
    assert queries == []
    r = admin.put('/admin/maintenance', json={'ends_at': at(9, 10).isoformat()})
    assert r.status_code == 200, r.text
    assert anon.get('/maintenance').json()['state'] == 'active'
    assert admin.delete('/admin/maintenance').status_code == 200
    assert anon.get('/maintenance').json() == {'state': 'off'}


def test_horario_programado_vale_na_hora_mesmo_com_cache(world, cache_on, freeze):
    admin, _ = admin_api()
    freeze(at(2, 10))
    r = admin.put('/admin/maintenance', json={'starts_at': at(2, 11).isoformat(), 'ends_at': at(2, 12).isoformat()})
    assert r.status_code == 200, r.text
    assert Api().get('/maintenance').json()['state'] == 'scheduled'
    freeze(at(2, 11))
    assert Api().get('/maintenance').json()['state'] == 'active'


def test_erro_de_leitura_nao_fica_em_cache(world, cache_on, monkeypatch):
    real, calls = maintenance.read, []

    def flaky(conn):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('banco caiu')
        return real(conn)

    monkeypatch.setattr(maintenance, 'read', flaky)
    with pytest.raises(RuntimeError):
        Api().get('/maintenance')
    assert Api().get('/maintenance').json() == {'state': 'off'}


@pytest.mark.parametrize('pool,expected', [('6', 3), ('10', 5), ('2', 1)])
def test_limite_das_telas_de_fila_sempre_deixa_conexao_livre(monkeypatch, pool, expected):
    monkeypatch.delenv('POLLING_MAX_CONCURRENCY', raising=False)
    monkeypatch.setattr(polling_gate.settings, 'db_pool_max_size', int(pool))
    assert polling_gate.limit() == expected < int(pool)


def test_telas_de_fila_nao_passam_do_limite_nem_prendem_a_renovacao(world, monkeypatch):
    monkeypatch.setenv('POLLING_MAX_CONCURRENCY', '2')
    players = [_queued(world, f'fila{i}')[0] for i in range(3)]
    running, peak, lock, release = [0], [0], threading.Lock(), threading.Event()
    real = play.all_

    def slow(conn, query, params=None):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        release.wait(10)
        with lock:
            running[0] -= 1
        return real(conn, query, params)

    monkeypatch.setattr(play, 'all_', slow)
    sessions, load = [], main_module.load_principal
    monkeypatch.setattr(main_module, 'load_principal', lambda t: (sessions.append(1), load(t))[1])

    async def main():
        transport = httpx.ASGITransport(app=app)
        clients = [httpx.AsyncClient(transport=transport, base_url='http://testserver',
                                     cookies=dict(api.c.cookies)) for api in players * 3]
        polls = [asyncio.create_task(c.get('/me/queues')) for c in clients]
        deadline = time.monotonic() + 5
        while running[0] < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as agent:
            renewal = await asyncio.wait_for(agent.post('/agents/operational-leases/renew', json={
                'generation': 1, 'console_id': str(world['console']['id']), 'binding': 'a' * 64, 'operation': {}},
                headers={'Authorization': 'Bearer errado'}), 3)
        waiting_without_db = len(sessions)
        release.set()
        responses = await asyncio.gather(*polls)
        for c in clients:
            await c.aclose()
        return renewal, responses, waiting_without_db

    renewal, responses, sessions_while_full = asyncio.run(main())
    assert renewal.status_code == 401
    assert sessions_while_full == 2  # quem espera a vez não consultou nem a sessão
    assert peak[0] == 2 and [r.status_code for r in responses] == [200] * 9


def test_features_vem_da_memoria_sem_consultar_manutencao_nem_sessao(world, cache_on, queries):
    anon, logged = Api(), login(make_user('featuresuser'))
    queries.clear()
    assert anon.get('/features').status_code == 200
    assert len(queries) <= 2 and 'BEGIN' not in queries, queries  # manutenção + parâmetros
    queries.clear()
    assert anon.get('/features').status_code == 200 and logged.get('/features').status_code == 200
    assert queries == []


def test_features_continua_bloqueado_na_manutencao_e_liberado_ao_superadmin(world, cache_on):
    admin, _ = admin_api()
    assert Api().get('/features').status_code == 200  # aquece
    assert admin.put('/admin/maintenance', json={'ends_at': at(9, 10).isoformat()}).status_code == 200
    r = Api().get('/features')
    assert r.status_code == 503 and r.json()['code'] == 'maintenance'

    assert admin.get('/features').status_code == 200
