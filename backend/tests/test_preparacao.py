"""Preparação do console antes da sessão e bloqueio do Share."""
from datetime import timedelta

from app import worker
from app.core.db import one, tx
from app.gamebridge.registry import _ADAPTERS
from app.services import preparation

from conftest import Api, admin_api, at, login, make_user, pay, reserve


def _paid(world, freeze, when):
    freeze(when)
    user = login(make_user('prep_user'))
    rid = reserve(user, world, 10).json()['id']
    assert pay(user, rid).status_code == 200
    return user, rid


def _row(sql, *args):
    with tx() as conn:
        return one(conn, sql, args)


def test_atraso_na_preparacao_nao_espera_reserva_seguinte_travada(world, freeze):
    from concurrent.futures import ThreadPoolExecutor
    from app.services import scheduling

    freeze(at(2, 7))
    first = login(make_user('primeiro'))
    second = login(make_user('segundo'))
    r1 = reserve(first, world, 10, 'scheduled', at(2, 8)).json()['id']
    r2 = reserve(second, world, 10, 'scheduled', at(2, 8, 10)).json()['id']
    assert pay(first, r1).status_code == 200
    assert pay(second, r2).status_code == 200

    def extend():
        with tx() as conn:
            conn.execute("set local lock_timeout='1s'")
            r = one(conn, 'select * from reservations where id=%s', (r1,))
            conn.execute('select id from consoles where id=%s for update', (r['console_id'],))
            return scheduling.push_queue_after(conn, r, r['blocked_until'] + timedelta(minutes=1))

    with ThreadPoolExecutor(1) as pool, tx() as conn:
        conn.execute('select id from reservations where id=%s for update', (r2,))
        assert pool.submit(extend).result(timeout=5) == at(2, 8, 10)


def test_reserva_distante_travada_nao_reduz_compensacao(world, freeze):
    from concurrent.futures import ThreadPoolExecutor
    from app.services import scheduling

    freeze(at(2, 7))
    user = login(make_user())
    rid = reserve(user, world, 10, 'scheduled', at(2, 8)).json()['id']
    other = login(make_user('distante'))
    distant = reserve(other, world, 10, 'scheduled', at(2, 9)).json()['id']

    def extend():
        with tx() as conn:
            r = one(conn, 'select * from reservations where id=%s', (rid,))
            return scheduling.push_queue_after(conn, r, r['blocked_until'] + timedelta(minutes=1))

    with ThreadPoolExecutor(1) as pool, tx() as conn:
        conn.execute('select id from reservations where id=%s for update', (distant,))
        assert pool.submit(extend).result(timeout=5) is None


def test_remarcacao_descarta_preparacao_do_horario_anterior(world, freeze):
    admin, _ = admin_api()
    user = login(make_user())
    reserved = reserve(user, world, 10, 'scheduled', at(2, 8))
    assert reserved.status_code == 201, reserved.text
    rid = reserved.json()['id']
    assert pay(user, rid).status_code == 200
    simulated = _ADAPTERS['simulated']
    cid = str(world['console']['id'])
    simulated.fail_prepare.add(cid)
    freeze(at(2, 8))
    worker.tick()
    freeze(at(2, 8, 4))
    worker.tick()
    assert _row('select status from reservations where id=%s', rid)['status'] == 'needs_resolution'

    rebooked = admin.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 9).isoformat(), 'reason': 'Reserva em horário novo',
    })
    assert rebooked.status_code == 200, rebooked.text
    simulated.fail_prepare.remove(cid)
    freeze(at(2, 9))
    assert worker.tick()['sessions_started'] == 1


def test_worker_prepara_e_libera_sessao(world, freeze):
    user, rid = _paid(world, freeze, at(2, 8, 0))
    worker.tick()
    p = _row('select * from console_preparations where reservation_id=%s', rid)
    assert p and p['status'] == 'ready' and p['simulated'] is True
    assert _row('select status from game_sessions where reservation_id=%s', rid)['status'] == 'ready'
    assert user.get('/me/queues').json()[0]['queue']['status'] == 'next'
    assert user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    assert user.get('/me/queues').json()[0]['queue']['status'] == 'playing'


def test_preparacao_grava_so_as_atualizacoes_de_tentativa_e_resultado(world, freeze):
    _, rid = _paid(world, freeze, at(2, 8))
    worker.tick()
    p = _row('select id from console_preparations where reservation_id=%s', rid)
    audit = _row("""select count(*) as updates from audit_logs
                    where table_name='console_preparations' and record_id=%s and lower(action)='update'""", str(p['id']))
    assert audit['updates'] == 2


def test_auditoria_operacional_nao_repete_polling_nem_guarda_contexto_pessoal(world, freeze):
    _, rid = _paid(world, freeze, at(2, 8))
    for _ in range(3):
        preparation.ensure_now(rid)
    with tx() as conn:
        rows = conn.execute("""select action, details, actor_ip, actor_user_id from audit_logs
                               where table_name='console_preparations' and action like 'agent.prepare.%%'
                               order by action""").fetchall()
    assert [r['action'] for r in rows] == ['agent.prepare.ready', 'agent.prepare.requested']
    assert all(r['actor_ip'] is None and r['actor_user_id'] is None for r in rows)
    assert all(set(r['details']) == {'console_id', 'slug', 'reservation', 'session'} for r in rows)
    assert all(r['details']['slug'] and r['details']['reservation'] == rid[:8] for r in rows)


def test_erro_ao_iniciar_reserva_nao_interrompe_tick(world, freeze, monkeypatch, caplog):
    from app.services import sessions
    from test_agent_capacity import _console

    _, rid = _paid(world, freeze, at(2, 8))
    with tx() as conn:
        _console(conn, world, 'OUTRO-CONSOLE', starts=at(2, 8, 1), ends=at(2, 10))
    other = login(make_user('segundo_jogador'))
    booked = reserve(other, world, 10)
    assert booked.status_code == 201, booked.text
    other_id = booked.json()['id']
    assert pay(other, other_id).status_code == 200
    prepare = sessions.prepare_session

    def fail_first(conn, reservation):
        if str(reservation['id']) == rid:
            raise RuntimeError('falha injetada ao iniciar sessão')
        return prepare(conn, reservation)

    monkeypatch.setattr(sessions, 'prepare_session', fail_first)
    freeze(at(2, 8, 1))
    result = worker.tick()
    assert result['sessions_started'] == 1 and 'reconciled' in result
    assert _row('select status from game_sessions where reservation_id=%s', other_id)['status'] == 'ready'
    assert rid in caplog.text


def test_resposta_da_preparacao_sobrevive_a_lock_temporario(world, freeze, monkeypatch):
    import pytest
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    user = login(make_user())
    rid = reserve(user, world, 10, 'scheduled', at(2, 8)).json()['id']
    assert pay(user, rid).status_code == 200
    freeze(at(2, 8))
    entered, respond = Event(), Event()
    adapter = _ADAPTERS['simulated']
    original = adapter.prepare_console

    def prepare(*args):
        entered.set()
        assert respond.wait(5)
        return original(*args)

    monkeypatch.setattr(adapter, 'prepare_console', prepare)
    with ThreadPoolExecutor(1) as pool:
        attempt = pool.submit(preparation.ensure_now, rid)
        with tx() as conn:
            try:
                assert entered.wait(5)
                conn.execute('select id from reservations where id=%s for update', (rid,))
            finally:
                respond.set()
            with pytest.raises(TimeoutError):
                attempt.result(timeout=0.3)
        assert attempt.result(timeout=5) == 'ready'
    assert _row('select attempts, attempt_until from console_preparations where reservation_id=%s', rid) == {
        'attempts': 1, 'attempt_until': None,
    }


def test_cancelamento_aguarda_preparacao_antes_de_reavaliar_repouso(world, freeze, monkeypatch):
    from app.services import console_power
    from app.services.consoles import console_ref

    player = login(make_user())
    rid = reserve(player, world, 10, 'scheduled', at(2, 8)).json()['id']
    assert pay(player, rid).status_code == 200
    freeze(at(2, 8))
    cid = world['console']['id']
    adapter = _ADAPTERS['simulated']
    original = adapter.prepare_console
    rechecked = []

    def prepare(*args):
        with tx() as conn:
            conn.execute("update reservations set status='cancelled' where id=%s", (rid,))
            assert not console_power.should_standby(conn, console_ref(conn, cid), cid)
        return original(*args)

    monkeypatch.setattr(adapter, 'prepare_console', prepare)
    monkeypatch.setattr(console_power, 'standby_after_cancel', lambda cid, rid: rechecked.append((cid, rid)))
    assert preparation.ensure_now(rid) == 'failed'
    assert rechecked == [(cid, rid)]


def test_falha_na_preparacao_nao_consome_tempo_e_avisa_equipe(world, freeze):
    admin, adm_user = admin_api('equipe_prep')
    _ADAPTERS['simulated'].fail_prepare.add(str(world['console']['id']))
    user, rid = _paid(world, freeze, at(2, 8, 0))
    # Dentro da tolerância: ainda "preparando"
    r = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert r.status_code == 409 and r.json()['code'] == 'console_preparing'
    assert _row('select status from reservations where id=%s', rid)['status'] == 'confirmed'
    # Passou da tolerância: falha definitiva
    freeze(at(2, 8, 0) + preparation.PREP_GRACE_PSN + timedelta(seconds=5))
    worker.tick()
    res = _row('select status, resolution_notes from reservations where id=%s', rid)
    assert res['status'] == 'needs_resolution' and 'não foi consumido' in res['resolution_notes']
    assert not _row('select 1 from game_sessions where reservation_id=%s', rid)
    assert _row('select status from queue_entries where reservation_id=%s', rid)['status'] == 'left'
    with tx() as conn:
        conn.execute("update queue_entries set status='playing' where reservation_id=%s", (rid,))
    assert user.get('/me/queues').json() == []
    assert user.get(f'/reservations/{rid}').json()['public_queue'] == []
    worker.tick()
    assert _row('select status from queue_entries where reservation_id=%s', rid)['status'] == 'left'
    inc = _row("select * from service_incidents where reservation_id=%s and kind='console_failure'", rid)
    assert inc and inc['resolved_at'] is None
    assert _row("select 1 from notifications where event_code='console_not_ready' and user_id=(select user_id from reservations where id=%s)", rid)
    assert _row("select 1 from notifications where event_code='staff_incident' and user_id=%s", adm_user['id'])
    r = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert r.status_code == 409 and r.json()['code'] == 'console_unavailable'
    assert admin.get('/admin/incidents').status_code == 200


def test_sala_de_espera_so_libera_com_console_pronto(world, freeze):
    _ADAPTERS['simulated'].fail_prepare.add(str(world['console']['id']))
    user, rid = _paid(world, freeze, at(2, 8, 0))
    worker.tick()
    room = user.get(f'/reservations/{rid}/waiting-room').json()
    assert room['console_ready'] is False and room['can_join'] is False and room['preparation']['status'] == 'pending'
    _ADAPTERS['simulated'].fail_prepare.discard(str(world['console']['id']))
    worker.tick()
    room = user.get(f'/reservations/{rid}/waiting-room').json()
    assert room['console_ready'] is True and room['can_join'] is True


def test_sala_encerra_no_prazo_sem_worker_nem_resposta_do_agente(world, freeze, monkeypatch):
    monkeypatch.setattr(preparation, 'refresh_due', lambda _: None)
    user, rid = _paid(world, freeze, at(2, 8, 0))
    starts_at = _row('select starts_at from reservations where id=%s', rid)['starts_at']
    with tx() as conn:
        conn.execute("update console_connection_configs set network_route='internet_psn' where console_id=%s",
                     (world['console']['id'],))
    deadline = starts_at + timedelta(minutes=3)
    def unexpected_prepare(*_):
        raise AssertionError('não consulta o agente após o prazo')

    monkeypatch.setattr(_ADAPTERS['simulated'], 'prepare_console', unexpected_prepare)
    path = f'/reservations/{rid}/waiting-room'
    freeze(deadline - timedelta(seconds=1))
    room = user.get(path).json()
    assert room['preparation']['deadline_at'] == deadline.isoformat()
    assert room['status'] == 'confirmed' and not room['can_join']
    freeze(deadline)
    for _ in range(2):
        room = user.get(path).json()
        assert room['status'] == 'needs_resolution' and room['preparation']['status'] == 'failed'
        assert room['recovery'] and not room['can_join']
    assert _row('select count(*) n from service_incidents where reservation_id=%s', rid)['n'] == 1
    inc = _row('select description from service_incidents where reservation_id=%s', rid)
    assert 'Nenhuma tentativa de preparo chegou ao agente' in inc['description']  # BUG-0105: causa no incidente
    assert not _row('select 1 from game_sessions where reservation_id=%s', rid)


def test_pagamento_no_horario_prepara_console_sem_esperar_worker(world, freeze):
    _, rid = _paid(world, freeze, at(2, 8, 0))
    assert _row('select status from console_preparations where reservation_id=%s', rid)['status'] == 'ready'


def test_sala_de_espera_confere_console_sem_esperar_worker(world, freeze, monkeypatch):
    refresh_due = preparation.refresh_due
    monkeypatch.setattr(preparation, 'refresh_due', lambda _: None)
    user, rid = _paid(world, freeze, at(2, 8, 0))
    monkeypatch.setattr(preparation, 'refresh_due', refresh_due)
    path = f'/reservations/{rid}/waiting-room'
    assert user.get(path).json()['console_ready'] is False
    assert user.get(path).json()['can_join'] is True
    assert user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200


def _setting(key, value):
    with tx() as conn:
        conn.execute('''insert into global_settings(key, value) values (%s, to_jsonb(%s::int))
                        on conflict (key) do update set value=excluded.value''', (key, value))


def test_tempo_extra_reservado_na_agenda_e_somado_ao_fim(world, freeze):
    _setting('join_bonus_seconds', 30)
    user, rid = _paid(world, freeze, at(2, 8, 0))
    assert _row('select blocked_until from reservations where id=%s', rid)['blocked_until'] == at(2, 8, 10) + timedelta(seconds=30)
    other = login(make_user('prep_bonus_b'))
    nxt = reserve(other, world, 10).json()
    assert nxt['starts_at'].startswith('2026-12-02T08:11')          # a fila respeita o tempo extra do anterior
    worker.tick()
    s = _row('select contract_starts_at, contract_ends_at from game_sessions where reservation_id=%s', rid)
    assert s['contract_starts_at'] == at(2, 8, 0) and s['contract_ends_at'] == at(2, 8, 10) + timedelta(seconds=30)


def test_atraso_do_console_empurra_a_fila_seguinte(world, freeze):
    _ADAPTERS['simulated'].fail_prepare.add(str(world['console']['id']))
    a, a_rid = _paid(world, freeze, at(2, 8, 0))
    b = login(make_user('prep_fila_b'))
    b_rid = reserve(b, world, 10).json()['id']
    assert pay(b, b_rid).status_code == 200
    assert _row('select starts_at from reservations where id=%s', b_rid)['starts_at'] == at(2, 8, 10)
    worker.tick()
    _ADAPTERS['simulated'].fail_prepare.discard(str(world['console']['id']))
    freeze(at(2, 8, 1))
    worker.tick()
    assert _row('select ends_at from reservations where id=%s', a_rid)['ends_at'] == at(2, 8, 11)
    rb = _row('select starts_at, ends_at from reservations where id=%s', b_rid)
    assert rb['starts_at'] == at(2, 8, 11) and rb['ends_at'] == at(2, 8, 21)
    assert _row("select 1 from notifications where event_code='queue_changed' and user_id=(select user_id from reservations where id=%s)", b_rid)


def test_fila_paga_depois_do_inicio_comeca_no_pagamento(world, freeze):
    freeze(at(2, 8, 0))
    user = login(make_user('prep_pagou_tarde'))
    rid = reserve(user, world, 10).json()['id']
    freeze(at(2, 8, 1, ) + timedelta(seconds=30))                   # checkout demorou 1:30
    assert pay(user, rid).status_code == 200
    r = _row('select starts_at, ends_at from reservations where id=%s', rid)
    assert r['starts_at'] == at(2, 8, 1) + timedelta(seconds=30) and r['ends_at'] == at(2, 8, 11) + timedelta(seconds=30)


def test_intervalo_sem_console_pronto_nao_vira_ausencia(world, freeze):
    user, rid = _paid(world, freeze, at(2, 8, 0))
    freeze(at(2, 8, 11))                                             # nenhuma preparação rodou (worker parado)
    with tx() as conn:
        worker._end_expired_sessions(conn, at(2, 8, 11))
    assert _row('select status from reservations where id=%s', rid)['status'] == 'needs_resolution'


def test_tempo_so_conta_com_console_pronto(world, freeze):
    """Console demorou a acordar (preparação começou no horário): o fim é empurrado pelo atraso."""
    _ADAPTERS['simulated'].fail_prepare.add(str(world['console']['id']))
    user, rid = _paid(world, freeze, at(2, 8, 0))
    worker.tick()                                                   # 08:00 preparação começa, console não fica pronto
    assert _row('select status from console_preparations where reservation_id=%s', rid)['status'] == 'pending'
    _ADAPTERS['simulated'].fail_prepare.discard(str(world['console']['id']))
    freeze(at(2, 8, 1))                                             # pronto antes do prazo local
    worker.tick()
    r = _row('select ends_at, blocked_until from reservations where id=%s', rid)
    assert r['ends_at'] == at(2, 8, 11)                             # 10 min contados a partir de 08:01
    s = _row('select contract_starts_at, contract_ends_at from game_sessions where reservation_id=%s', rid)
    assert s['contract_starts_at'] == at(2, 8, 1) and s['contract_ends_at'] == at(2, 8, 11)


def test_preparacao_encerra_no_fim_original_sem_marcar_ausencia(world, freeze, monkeypatch):
    """BUG-0079: o fim da reserva limita a tolerância e a falha continua sendo técnica."""
    monkeypatch.setattr(preparation, 'PREP_GRACE', timedelta(minutes=15))
    _ADAPTERS['simulated'].fail_prepare.add(str(world['console']['id']))
    user, rid = _paid(world, freeze, at(2, 8, 0))
    worker.tick()
    freeze(at(2, 8, 10))                                            # fim original, mesmo com tolerância de 15 min
    worker.tick()
    assert _row('select status from reservations where id=%s', rid)['status'] == 'needs_resolution'
    assert _row('select status from console_preparations where reservation_id=%s', rid)['status'] == 'failed'
    _ADAPTERS['simulated'].fail_prepare.discard(str(world['console']['id']))
    r = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert r.status_code == 409
    assert _row('select ends_at from reservations where id=%s', rid)['ends_at'] == at(2, 8, 10)
    assert _row('select id from game_sessions where reservation_id=%s', rid) is None


def test_nao_prepara_com_console_ocupado(world, freeze):
    # Jogador A ocupa o console; a reserva de B começa logo depois
    a_user, a_rid = _paid(world, freeze, at(2, 8, 0))
    assert a_user.post(f'/reservations/{a_rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    b = login(make_user('prep_b'))
    b_rid = reserve(b, world, 10).json()['id']
    assert pay(b, b_rid).status_code == 200
    starts = _row('select starts_at from reservations where id=%s', b_rid)['starts_at']
    freeze(starts - timedelta(seconds=30))
    worker.tick()
    p = _row('select status, attempts from console_preparations where reservation_id=%s', b_rid)
    assert p is None or (p['status'] == 'pending' and p['attempts'] == 0)


def test_share_bloqueado_por_padrao(world, freeze):
    user, rid = _paid(world, freeze, at(2, 8, 0))
    j = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    send = lambda name: Api().post(f"/sessions/{j['session_id']}/input", json={'command': {'type': 'button', 'name': name}},
                                   headers={'X-Input-Token': j['input_token']})
    r = send('share')
    assert r.status_code == 400 and r.json()['code'] == 'blocked_command'
    assert send('cross').status_code == 200
    adm, _ = admin_api('share_adm')
    assert adm.put('/admin/settings/share_button_enabled', json={'value': True, 'reason': 'teste'}).status_code == 200
    assert send('share').status_code == 200
    assert Api().get('/features').json()['share_button_enabled'] is True


def test_atraso_nao_empurra_fila_para_fora_da_janela_do_jogo(world, freeze):
    """Janela do jogo termina 10:00: a reserva seguinte não pode ser empurrada para além dela."""
    _ADAPTERS['simulated'].fail_prepare.add(str(world['console']['id']))
    a, a_rid = _paid(world, freeze, at(2, 9, 20))                  # 09:20–09:30
    b = login(make_user('prep_janela_b'))
    b_rid = reserve(b, world, 30).json()['id']                     # 09:30–10:00 (fim da janela)
    assert pay(b, b_rid).status_code == 200
    worker.tick()
    _ADAPTERS['simulated'].fail_prepare.discard(str(world['console']['id']))
    freeze(at(2, 9, 21))
    worker.tick()
    assert _row('select starts_at from reservations where id=%s', b_rid)['starts_at'] == at(2, 9, 30)
    assert _row('select ends_at from reservations where id=%s', a_rid)['ends_at'] == at(2, 9, 30)


def test_preparacao_de_reserva_cancelada_nao_trava_teste_de_roteiro(world, freeze):
    from app.core.errors import AppError
    from app.routers import launch_scripts

    cid = str(world['console']['id'])
    _ADAPTERS['simulated'].fail_prepare.add(cid)
    _, rid = _paid(world, freeze, at(2, 8, 0))
    worker.tick()

    def blocked_by_preparation():
        try:
            with tx() as conn:
                launch_scripts._agent(conn, world['console']['id'], 'prepare_console')
        except AppError as e:
            return e.code == 'preparing'
        return False

    assert blocked_by_preparation()
    with tx() as conn:
        conn.execute("update reservations set status='cancelled' where id=%s", (rid,))
    assert _row('select status from console_preparations where reservation_id=%s', rid)['status'] == 'pending'
    assert not blocked_by_preparation()
