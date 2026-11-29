"""Contagem de consoles distintos em intervalos sobrepostos."""
from app.services.agent_capacity import occupancy
from conftest import at


def test_conta_consoles_distintos_e_respeita_fronteiras():
    spans = {
        'A': [(at(2, 8), at(2, 10)), (at(2, 9), at(2, 10))],
        'B': [(at(2, 8), at(2, 10))],
        'C': [(at(2, 10), at(2, 12))],
    }
    assert occupancy(spans) == [
        {'starts_at': at(2, 8), 'ends_at': at(2, 10), 'consoles': ['A', 'B']},
        {'starts_at': at(2, 10), 'ends_at': at(2, 12), 'consoles': ['C']},
    ]


def test_quinto_conflita_apenas_durante_sobreposicao():
    spans = {str(i): [(at(2, 8), at(2, 10))] for i in range(4)}
    spans['4'] = [(at(2, 9, 55), at(2, 11))]
    peak = max(occupancy(spans), key=lambda row: len(row['consoles']))
    assert peak == {'starts_at': at(2, 9, 55), 'ends_at': at(2, 10), 'consoles': list('01234')}


def test_uma_aprovacao_concorrente_ocupa_a_ultima_vaga(world):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.core.db import insert, tx
    from app.core.errors import AppError
    from app.services.agent_capacity import validate
    from conftest import make_user

    owner = make_user('dono_vagas')
    agent_id = world['agent']['id']
    with tx() as conn:
        conn.execute('update console_agents set max_simultaneous_consoles=2 where id=%s', (agent_id,))
        candidates = []
        for number in range(2):
            console = insert(conn, 'consoles', {
                'code': f'VAGA-{number}', 'name': f'Console {number}', 'platform_id': world['platform']['id'],
                'owner_user_id': owner['id'], 'owner_onboarding_agent_id': agent_id, 'status': 'unconfigured',
            })
            insert(conn, 'console_game_assignments', {
                'console_id': console['id'], 'game_id': world['game']['id'],
                'starts_at': at(2, 8), 'ends_at': at(2, 10), 'status': 'pending_review',
            })
            candidates.append(console['id'])

    barrier = Barrier(2)

    def approve(console_id):
        barrier.wait(timeout=10)
        try:
            with tx() as conn:
                validate(conn, agent_id, candidate=console_id)
                conn.execute('update consoles set owner_approved_at=%s where id=%s', (at(2, 7), console_id))
                conn.execute("update console_game_assignments set status='active' where console_id=%s", (console_id,))
        except AppError as error:
            assert error.code == 'agent_capacity'
            return False
        return True

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(approve, candidates)) == [False, True]


def test_reducao_mostra_faixa_ocupada_e_preserva_capacidade(world):
    from app.core.db import insert, tx
    from conftest import admin_api

    admin, _ = admin_api()
    agent_id = world['agent']['id']
    with tx() as conn:
        console = insert(conn, 'consoles', {
            'code': 'SEGUNDO', 'name': 'Segundo console', 'platform_id': world['platform']['id'],
            'status': 'online', 'agent_id': agent_id,
        })
        insert(conn, 'console_game_assignments', {
            'console_id': console['id'], 'game_id': world['game']['id'],
            'starts_at': at(2, 10), 'ends_at': at(2, 11),
        })

    response = admin.patch(f'/admin/agents/{agent_id}', json={'max_simultaneous_consoles': 1})
    assert response.status_code == 409, response.text
    response = response.json()
    assert response['code'] == 'agent_capacity'
    assert response['conflicts'][0]['consoles'] == ['PS5-01', 'SEGUNDO']
    agents = admin.get('/admin/agents').json()
    assert agents[0]['max_simultaneous_consoles'] == 4
    assert agents[0]['occupancy']['peak'] == 2
    assert admin.get('/admin/agent-capacity/rejections').json()[0]['details']['code'] == 'agent_capacity'
