"""Contagem de consoles distintos em intervalos sobrepostos."""
from app.services.agent_capacity import occupancy
from conftest import at


def _console(conn, world, code, *, agent=True, status='online', starts=None, ends=None):
    from app.core.db import insert

    aid = world['agent']['id'] if agent else None
    console = insert(conn, 'consoles', {'code': code, 'name': code, 'platform_id': world['platform']['id'],
                                        'status': status, 'agent_id': aid})
    insert(conn, 'console_connection_configs', {'console_id': console['id'], 'method': 'simulated',
                                                'agent_id': aid, 'connection_status': 'online',
                                                'validated_at': at(2, 7), 'video_validated_at': at(2, 7),
                                                'audio_validated_at': at(2, 7), 'control_validated_at': at(2, 7),
                                                'heartbeat_validated_at': at(2, 7)})
    if status == 'online':
        conn.execute('update consoles set is_published=true where id=%s', (console['id'],))
    if starts:
        insert(conn, 'console_game_assignments', {'console_id': console['id'], 'game_id': world['game']['id'],
                                                 'starts_at': starts, 'ends_at': ends})
    return console


def test_diagnostico_e_reserva_contam_um_unico_console(world, freeze):
    from app.core.db import insert, tx
    from app.services.agent_capacity import require_diagnostic_slot, require_runtime_slot
    from conftest import login, make_user, reserve

    user = make_user()
    reservation = reserve(login(user), world, 10, 'scheduled', at(2, 8, 15))
    assert reservation.status_code == 201, reservation.text
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute('update console_agents set max_simultaneous_consoles=1 where id=%s', (world['agent']['id'],))
        cid = world['console']['id']
        require_diagnostic_slot(conn, cid)
        insert(conn, 'console_diagnostic_runs', {'console_id': cid, 'requested_by': user['id'],
                                                 'status': 'running', 'started_at': at(2, 8)})
        require_runtime_slot(conn, cid, at(2, 8, 15), at(2, 8, 30))


def test_diagnostico_aguarda_capacidade_sem_bloquear_outro_agente(world, freeze):
    from app.core.db import insert, one, tx
    from app.diagnostic_worker import _claim
    from conftest import make_user

    user = make_user()
    freeze(at(2, 7))
    _occupy_agent(world)
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute('update console_agents set max_simultaneous_consoles=1 where id=%s', (world['agent']['id'],))
        busy = _console(conn, world, 'ESPERA')
        free = _console(conn, world, 'OUTRO', agent=False)
        waiting = insert(conn, 'console_diagnostic_runs', {'console_id': busy['id'], 'requested_by': user['id'],
                                                         'created_at': at(2, 7, 50)})
        available = insert(conn, 'console_diagnostic_runs', {'console_id': free['id'], 'requested_by': user['id'],
                                                           'created_at': at(2, 7, 51)})
    claimed = _claim()
    assert claimed and claimed['id'] == available['id']
    with tx() as conn:
        assert one(conn, 'select status from console_diagnostic_runs where id=%s', (waiting['id'],))['status'] == 'queued'


def test_diagnostico_expirado_na_fila_apaga_codigo(world, freeze):
    from app.core.db import insert, one, tx
    from app.diagnostic_worker import _claim
    from conftest import make_user

    user = make_user()
    freeze(at(2, 8))
    with tx() as conn:
        waiting = insert(conn, 'console_diagnostic_runs', {
            'console_id': world['console']['id'], 'requested_by': user['id'],
            'created_at': at(2, 7), 'pairing_code_enc': 'codigo-sintetico',
        })
    assert _claim() is None
    with tx() as conn:
        state = one(conn, 'select status, pairing_code_enc, error from console_diagnostic_runs where id=%s', (waiting['id'],))
    assert state['status'] == 'failed' and state['pairing_code_enc'] is None
    assert 'fila' in state['error']


def _competing_game(world):
    from app.core.db import insert, tx

    with tx() as conn:
        conn.execute('update console_agents set max_simultaneous_consoles=1 where id=%s', (world['agent']['id'],))
        occupied = _console(conn, world, 'OCUPADO')
        game = insert(conn, 'games', {'slug': 'outro-jogo', 'title': 'Outro jogo', 'status': 'published',
                                      'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
        insert(conn, 'console_game_assignments', {'console_id': occupied['id'], 'game_id': game['id'],
                                                 'starts_at': at(2, 8), 'ends_at': at(2, 10)})
    return game


def _occupy_agent(world):
    from conftest import login, make_user, pay, reserve

    game = _competing_game(world)
    player = login(make_user('ocupante'))
    booked = reserve(player, {'game': game}, 30, 'scheduled', at(2, 8))
    assert booked.status_code == 201, booked.text
    assert pay(player, booked.json()['id']).status_code == 200


def test_duas_reservas_em_consoles_distintos_disputam_ultima_vaga(world):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from conftest import login, make_user, reserve

    other_game = _competing_game(world)
    player = login(make_user('jogador_a'))
    other = login(make_user('jogador_b'))
    barrier = Barrier(2)

    def book(api, game):
        barrier.wait(timeout=5)
        return reserve(api, {'game': game}, 10, 'scheduled', at(2, 8)).status_code

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(book, player, world['game'])
        second = pool.submit(book, other, other_game)
        assert sorted((first.result(timeout=10), second.result(timeout=10))) == [201, 409]


def test_substituir_reserva_trava_console_antes_do_agente(world, monkeypatch):
    import pytest
    from psycopg.errors import LockNotAvailable
    from app.core.db import tx
    from app.services import agent_capacity
    from conftest import login, make_user, pay, reserve

    first = login(make_user('primeiro'))
    other = login(make_user('outro'))
    assert reserve(first, world, 10, 'scheduled', at(2, 8)).status_code == 201
    queued = reserve(other, world, 10)
    assert queued.status_code == 201, queued.text
    assert pay(other, queued.json()['id']).status_code == 200
    original = agent_capacity.lock_agent
    checks = []

    def check(conn, agent_id):
        with pytest.raises(LockNotAvailable), tx() as competitor:
            competitor.execute('select id from consoles where id=%s for update nowait', (world['console']['id'],))
        checks.append(agent_id)
        return original(conn, agent_id)

    monkeypatch.setattr(agent_capacity, 'lock_agent', check)
    response = reserve(first, world, 10, 'scheduled', at(2, 9))
    assert response.status_code == 201, response.text
    assert checks


def test_remarcacao_admin_respeita_capacidade_do_agente(world):
    from conftest import admin_api, login, make_user, pay, reserve

    _occupy_agent(world)
    admin, _ = admin_api()
    player = login(make_user())
    booked = reserve(player, world, 10, 'scheduled', at(2, 9))
    assert booked.status_code == 201, booked.text
    rid = booked.json()['id']
    assert pay(player, rid).status_code == 200
    response = admin.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 8, 15).isoformat(), 'reason': 'Remarcação em teste',
    })
    assert response.status_code == 409, response.text


def test_reducao_mescla_faixas_sem_criar_conflito():
    from app.services.agent_capacity import added_conflicts

    spans = {code: [(at(2, 8), at(2, 10))] for code in 'ABCDE'}
    previous = {'capacity': 4, 'intervals': occupancy({**spans, 'F': [(at(2, 9), at(2, 10))]})}
    assert list(added_conflicts({'capacity': 4, 'intervals': occupancy(spans)}, previous)) == []


def test_reativacao_nao_e_bloqueada_por_faixa_antiga(world):
    from app.core.db import tx
    from conftest import admin_api

    admin, _ = admin_api()
    with tx() as conn:
        conn.execute('update console_agents set max_simultaneous_consoles=1 where id=%s', (world['agent']['id'],))
        _console(conn, world, 'SOBREPOSTO', starts=at(2, 8), ends=at(2, 9))
        disabled = _console(conn, world, 'REATIVAR', status='disabled', starts=at(2, 11), ends=at(2, 12))
    response = admin.post(f"/admin/consoles/{disabled['id']}/status", json={'status': 'online', 'reason': 'Teste de retorno'})
    assert response.status_code == 200, response.text


def test_agenda_e_reserva_usam_console_com_capacidade(world):
    from app.core.db import tx
    from app.services.scheduling import find_slots
    from conftest import login, make_user, reserve

    _occupy_agent(world)
    with tx() as conn:
        queued = find_slots(conn, world['game']['id'], 10, 'queue')
        assert queued and queued[0].start > at(2, 8, 30)
        assert not find_slots(conn, world['game']['id'], 10, 'scheduled', at(2, 8, 15))
        alt = _console(conn, world, 'ZZ-ALTERNATIVO', agent=False, starts=at(2, 8), ends=at(2, 10))
    response = reserve(login(make_user()), world, 10, 'scheduled', at(2, 8, 15))
    assert response.status_code == 201, response.text
    assert response.json()['console_name'] == alt['name']


def test_lock_de_capacidade_nao_bloqueia_heartbeat(world):
    from concurrent.futures import ThreadPoolExecutor
    from app.core.db import tx
    from app.services.agent_capacity import lock_agent

    aid = world['agent']['id']

    def heartbeat():
        with tx() as conn:
            conn.execute("set local lock_timeout='1s'")
            conn.execute('update console_agents set last_heartbeat_at=now() where id=%s', (aid,))

    with ThreadPoolExecutor(1) as pool, tx() as conn:
        lock_agent(conn, aid)
        pool.submit(heartbeat).result(timeout=5)


def test_uso_recente_exclui_sessao_sem_conexao(world, freeze):
    from app.core.db import insert, tx
    from app.services.agent_capacity import recent_usage
    from conftest import login, make_user, pay, reserve

    user = make_user()
    player = login(user)
    rid = reserve(player, world, 10, 'scheduled', at(2, 8)).json()['id']
    assert pay(player, rid).status_code == 200
    freeze(at(2, 9))
    cid = world['console']['id']
    with tx() as conn:
        insert(conn, 'game_sessions', {'reservation_id': rid, 'console_id': cid, 'user_id': user['id'],
                                       'status': 'expired', 'adapter_method': 'simulated', 'end_reason': 'no_show',
                                       'contract_starts_at': at(2, 8), 'contract_ends_at': at(2, 8, 10)})
        bands = recent_usage(conn, world['agent']['id'], 4)
        assert bands and all(not band['used_consoles'] for band in bands)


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


def test_aprovacoes_concorrentes_nao_reservam_vaga(world):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.core.db import insert, tx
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
        with tx() as conn:
            validate(conn, agent_id, candidate=console_id)
            conn.execute('update consoles set owner_approved_at=%s where id=%s', (at(2, 7), console_id))
            conn.execute("update console_game_assignments set status='active' where console_id=%s", (console_id,))
        return True

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(approve, candidates)) == [True, True]


def test_reducao_permite_ofertas_sobrepostas_sem_reservas(world):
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
            'starts_at': at(2, 9), 'ends_at': at(2, 11),
        })

    response = admin.patch(f'/admin/agents/{agent_id}', json={'max_simultaneous_consoles': 1})
    assert response.status_code == 200, response.text
    agents = admin.get('/admin/agents').json()
    assert agents[0]['max_simultaneous_consoles'] == 1
    assert agents[0]['occupancy']['peak'] == 2


def test_reducao_capacidade_preserva_reservas_reais_sobrepostas(world):
    from app.core.db import tx
    from conftest import admin_api, login, make_user, pay, reserve

    _occupy_agent(world)
    with tx() as conn:
        conn.execute('update console_agents set max_simultaneous_consoles=2 where id=%s', (world['agent']['id'],))
    player = login(make_user('segundo_jogador'))
    response = reserve(player, world, 10, 'scheduled', at(2, 8, 15))
    assert response.status_code == 201, response.text
    assert pay(player, response.json()['id']).status_code == 200
    admin, _ = admin_api()
    reduced = admin.patch(f"/admin/agents/{world['agent']['id']}", json={'max_simultaneous_consoles': 1})
    assert reduced.status_code == 409, reduced.text
    assert reduced.json()['code'] == 'agent_capacity'


def test_horario_cheio_informa_capacidade_do_agente(world):
    from conftest import login, make_user, reserve

    _occupy_agent(world)
    player = login(make_user('horario_cheio'))
    response = reserve(player, world, 10, 'scheduled', at(2, 8, 15))
    assert response.status_code == 409, response.text
    assert 'Horário cheio' in response.text
    assert 'Próximo horário disponível' in response.text
    # Preparo antecipado de cinco minutos (padrão), apesar do setup ser zero.
    assert '08:35' in response.text
    query = {'mode': 'scheduled', 'minutes': 10, 'duration_limit': 'true', 'start_at': at(2, 8, 15).isoformat()}
    quote = player.get(f"/catalog/games/{world['game']['slug']}/quote", params=query)
    assert quote.status_code == 200, quote.text
    assert quote.json()['max_minutes'] == 0
    assert 'Horário cheio' in quote.json()['message']
    assert '08:35' in quote.json()['message']
    # A sugestão acompanha o tempo de preparo configurado e continua após a reserva.
    from app.core.db import tx
    with tx() as conn:
        conn.execute("""insert into global_settings(key, value) values ('prep_lead_minutes', '1')
                        on conflict (key) do update set value=excluded.value""")
    quote = player.get(f"/catalog/games/{world['game']['slug']}/quote", params=query)
    assert quote.status_code == 200, quote.text
    assert '08:31' in quote.json()['message']


def test_relatorio_ofertas_sem_margens_operacionais(world):
    from app.core.db import tx
    from app.services.agent_capacity import report

    with tx() as conn:
        conn.execute("update global_settings set value='5' where key='setup_minutes'")
        result = report(conn, world['agent']['id'], 4, offers_only=True)
    assert result['intervals'][0]['starts_at'] == at(2, 8)
    assert result['intervals'][0]['ends_at'] == at(2, 10)
    assert result['observed_from'] == at(2, 7)


def test_reducao_concorrente_serializa_reserva_no_agente(world):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.core.db import tx
    from app.services.agent_capacity import lock_agent
    from conftest import login, make_user, reserve

    _occupy_agent(world)
    with tx() as conn:
        conn.execute('update console_agents set max_simultaneous_consoles=2 where id=%s', (world['agent']['id'],))
    player = login(make_user('reserva_concorrente'))
    started = Event()

    def book():
        started.set()
        return reserve(player, world, 10, 'scheduled', at(2, 8, 15))

    with ThreadPoolExecutor(1) as pool:
        with tx() as conn:
            lock_agent(conn, world['agent']['id'])
            result = pool.submit(book)
            assert started.wait(5)
            conn.execute('update console_agents set max_simultaneous_consoles=1 where id=%s', (world['agent']['id'],))
        response = result.result(timeout=10)
    assert response.status_code == 409, response.text


def test_transferencia_de_console_com_reserva_paga_respeita_agente(world):
    import pytest
    from app.core.db import insert, tx
    from app.core.errors import AppError
    from app.services.agent_capacity import validate
    from conftest import login, make_user, pay, reserve

    _occupy_agent(world)
    with tx() as conn:
        other = insert(conn, 'console_agents', {'name': 'outro', 'host_name': 'outro', 'is_simulated': True})
        conn.execute('update consoles set agent_id=%s where id=%s', (other['id'], world['console']['id']))
        conn.execute('update console_connection_configs set agent_id=%s where console_id=%s', (other['id'], world['console']['id']))
    player = login(make_user('jogador_transferencia'))
    booked = reserve(player, world, 10, 'scheduled', at(2, 8, 15))
    assert booked.status_code == 201, booked.text
    assert pay(player, booked.json()['id']).status_code == 200
    with pytest.raises(AppError) as exc, tx() as conn:
        validate(conn, world['agent']['id'], candidate=world['console']['id'])
    assert exc.value.code == 'agent_capacity'


def test_continuacao_nao_bloqueia_lock_de_agente_em_outra_transacao(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from datetime import timedelta
    from app.core.db import tx
    from app.services import agent_capacity, sessions

    now = at(2, 8)
    r1 = {'id': 'anterior', 'game_id': 'jogo', 'starts_at': now - timedelta(hours=1), 'blocked_until': now + timedelta(minutes=10)}
    r2 = {'id': 'proxima', 'game_id': 'jogo', 'console_id': world['console']['id'], 'starts_at': now + timedelta(minutes=5),
          'ends_at': now + timedelta(minutes=35), 'blocked_until': now + timedelta(minutes=40)}
    class Result:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row
    class Conn:
        def __init__(self, real): self.real = real
        def execute(self, query, args):
            if 'select * from reservations where id=' in query: return Result(r1)
            if 'select * from reservations where user_id=' in query: return Result(r2)
            return self.real.execute(query, args)
    monkeypatch.setattr(agent_capacity, 'for_console', lambda *args: world['agent']['id'])
    acquired, release = Event(), Event()
    def hold():
        with tx() as conn:
            agent_capacity.lock_agent(conn, world['agent']['id'])
            acquired.set()
            assert release.wait(10)
    with ThreadPoolExecutor(1) as pool:
        holder = pool.submit(hold)
        assert acquired.wait(5)
        try:
            with tx() as conn:
                conn.execute("set local lock_timeout='1s'")
                result = sessions._continue_with_next(Conn(conn), {'user_id': 'jogador', 'console_id': world['console']['id'], 'reservation_id': 'anterior'}, now)
                assert result is None
        finally:
            release.set()
        holder.result(timeout=10)


def test_continuacoes_em_agentes_inversos_nao_esperam_em_ciclo(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Barrier
    from app.core.db import insert, tx
    from app.services import agent_capacity, sessions

    with tx() as conn:
        other = insert(conn, 'console_agents', {'name': 'agente-segundo', 'host_name': 'segundo', 'is_simulated': True})
        console = _console(conn, world, 'CONSOLE-SEGUNDO', agent=False)
    agents = {world['console']['id']: world['agent']['id'], console['id']: other['id']}
    monkeypatch.setattr(agent_capacity, 'for_console', lambda conn, cid: agents[cid])
    now = at(2, 8)
    class Result:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row
    class Conn:
        def __init__(self, real, cid): self.real, self.cid = real, cid
        def execute(self, query, args):
            if 'select * from reservations where id=' in query:
                return Result({'id': 'r1', 'game_id': 'g', 'starts_at': now - timedelta(hours=1), 'blocked_until': now + timedelta(minutes=10)})
            if 'select * from reservations where user_id=' in query:
                return Result({'id': 'r2', 'console_id': self.cid, 'starts_at': now + timedelta(minutes=5),
                               'ends_at': now + timedelta(minutes=35), 'blocked_until': now + timedelta(minutes=40)})
            return self.real.execute(query, args)
    barrier = Barrier(2)
    def attempt(held, cid):
        with tx() as conn:
            conn.execute("set local lock_timeout='2s'")
            agent_capacity.lock_agent(conn, held)
            barrier.wait(timeout=5)
            result = sessions._continue_with_next(Conn(conn, cid), {'user_id': 'u', 'console_id': cid, 'reservation_id': 'r1'}, now)
            barrier.wait(timeout=5)
            return result
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(attempt, world['agent']['id'], console['id'])
        b = pool.submit(attempt, other['id'], world['console']['id'])
        assert a.result(timeout=10) is None
        assert b.result(timeout=10) is None


def test_worker_libera_agente_antes_da_proxima_recomputacao(world, freeze, monkeypatch):
    """Duas sessões vencidas: disputa por fila e agente não forma ciclo entre itens."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app import worker
    from app.core.db import insert, one, tx
    from app.services import agent_capacity, sessions
    from conftest import login, make_user, pay, reserve

    other_game = _competing_game(world)
    with tx() as conn:
        other_console = one(conn, "select id from consoles where code='OCUPADO'")['id']
        other_agent = insert(conn, 'console_agents', {'name': 'segundo-worker', 'host_name': 'segundo-worker', 'is_simulated': True})['id']
        conn.execute('update consoles set agent_id=%s where id=%s', (other_agent, other_console))
        conn.execute('update console_connection_configs set agent_id=%s where console_id=%s', (other_agent, other_console))
    players = [login(make_user('worker_a')), login(make_user('worker_b'))]
    games = [world['game'], other_game]
    reservations = []
    for player, game in zip(players, games):
        response = reserve(player, {'game': game}, 10, 'scheduled', at(2, 8))
        assert response.status_code == 201, response.text
        reservations.append(response.json()['id'])
        assert pay(player, reservations[-1]).status_code == 200
    freeze(at(2, 8))
    worker.tick()
    session_ids = []
    for player, rid in zip(players, reservations):
        response = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
        assert response.status_code == 200, response.text
        session_ids.append(response.json()['session_id'])
    first = min(range(2), key=lambda i: session_ids[i])
    second = 1 - first
    future = reserve(players[first], {'game': games[first]}, 10, 'scheduled', at(2, 8, 11))
    assert future.status_code == 201, future.text
    assert pay(players[first], future.json()['id']).status_code == 200
    with tx() as conn:
        conn.execute('update game_sessions set first_connected_at=%s where id=any(%s::uuid[])', (at(2, 8), session_ids))
        queue = one(conn, 'select id from queue_entries where reservation_id=%s', (reservations[second],))
        assert queue
    freeze(at(2, 8, 10))
    agent = [world['agent']['id'], other_agent][first]
    holding, continued, attempted = Event(), Event(), Event()
    original = sessions._continue_with_next
    def observe(conn, session, now):
        result = original(conn, session, now)
        if str(session['id']) == session_ids[first]:
            assert result is not None
            continued.set()
            assert attempted.wait(5)
        return result
    monkeypatch.setattr(sessions, '_continue_with_next', observe)
    def compete():
        with tx() as conn:
            conn.execute("set local lock_timeout='3s'")
            conn.execute('select id from queue_entries where id=%s for update', (queue['id'],))
            holding.set()
            assert continued.wait(5)
            attempted.set()
            agent_capacity.lock_agent(conn, agent)
    with ThreadPoolExecutor(1) as pool:
        contender = pool.submit(compete)
        assert holding.wait(5)
        ended = worker._end_expired_sessions_isolated(at(2, 8, 10))
        contender.result(timeout=8)
    assert ended >= 2
