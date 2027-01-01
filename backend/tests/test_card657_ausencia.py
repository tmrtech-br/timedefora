from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app import worker
from app.core.db import one, tx
from app.services import owner_settlements, payments
from conftest import at, publish_absence_terms
from test_card499_streamers import _buy, _commission, _payment, _setup


def test_ausencia_real_apura_uma_vez_e_resiste_a_recalculos_concorrentes(world, freeze):
    _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(at(2, 8, 20))
    worker.tick()
    with tx() as conn:
        session = one(conn, 'select end_reason from game_sessions where reservation_id=%s', (rid,))
        owner = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
    assert session['end_reason'] == 'no_show'
    assert (owner['owner_cents'], owner['status']) == (300, 'eligible')
    streamer = _commission(rid)
    assert (streamer['amount_cents'], streamer['status']) == (50, 'eligible')
    barrier = Barrier(4)
    def recalculate(_):
        barrier.wait(timeout=10)
        with tx() as conn:
            owner_settlements.refresh(conn, rid)
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(recalculate, range(4)))
    with tx() as conn:
        after = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
        counts = one(conn, '''select (select count(*) from owner_settlements where reservation_id=%s) owners,
                            (select count(*) from streamer_commissions where reservation_id=%s) streamers''', (rid, rid))
    assert (after['owner_cents'], after['status'], after['version']) == (300, 'eligible', owner['version'])
    assert (_commission(rid)['amount_cents'], _commission(rid)['version']) == (50, streamer['version'])
    assert (counts['owners'], counts['streamers']) == (1, 1)
    with tx() as conn:
        payments.create_refund(conn, _payment(rid)['id'], 450, 'teste', None)
    with tx() as conn:
        owner = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
    assert (owner['owner_cents'], owner['status']) == (150, 'eligible')
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (25, 'eligible')
    with tx() as conn:
        payments.create_refund(conn, _payment(rid)['id'], 450, 'teste total', None)
    with tx() as conn:
        owner = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
    assert (owner['owner_cents'], owner['status']) == (0, 'cancelled')
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (0, 'cancelled')


def test_console_falha_antes_de_entrada_devolve_sem_repasse_automatico(world, freeze):
    from app.services import sessions
    _setup(world, freeze, owned=True)
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(at(2, 8, 5))
    with tx() as conn:
        session = one(conn, 'select * from game_sessions where reservation_id=%s', (rid,))
        conn.execute('''insert into service_incidents(console_id, kind, description, started_at)
                        values (%s, 'agent_offline', 'teste', %s)''', (session['console_id'], session['contract_starts_at']))
        sessions.end_session(conn, session, 'no_show')
    with tx() as conn:
        actual = one(conn, 'select end_reason from game_sessions where reservation_id=%s', (rid,))
        owner = one(conn, 'select status from owner_settlements where reservation_id=%s', (rid,))
        refund = one(conn, '''select rf.status, rf.amount_cents from refunds rf join payments p on p.id=rf.payment_id
                              where p.reservation_id=%s''', (rid,))
    assert actual['end_reason'] == 'failure'
    assert owner['status'] != 'eligible'
    assert _commission(rid)['status'] != 'eligible'
    assert refund['amount_cents'] == 900 and refund['status'] in ('requested', 'processing', 'completed')


def test_ausencia_antiga_nao_muda_regra_ao_recalcular_e_estornar(world, freeze):
    from test_card499_streamers import _play
    _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        conn.execute("update game_sessions set end_reason='no_show' where reservation_id=%s", (rid,))
        owner_settlements.refresh(conn, rid)
    with tx() as conn:
        owner = one(conn, 'select status from owner_settlements where reservation_id=%s', (rid,))
    assert owner['status'] == 'held' and _commission(rid)['status'] == 'cancelled'
    with tx() as conn:
        payments.create_refund(conn, _payment(rid)['id'], 450, 'teste', None)
    with tx() as conn:
        owner = one(conn, 'select status from owner_settlements where reservation_id=%s', (rid,))
    assert owner['status'] == 'held' and _commission(rid)['status'] == 'cancelled'


def test_primeira_apuracao_de_ausencia_concorrente_e_unica(world, freeze):
    _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(at(2, 8, 20))
    with tx() as conn:
        conn.execute("update game_sessions set status='ended', end_reason='no_show', ended_at=%s where reservation_id=%s", (at(2, 8, 20), rid))
        conn.execute("insert into session_events(session_id, event_type) select id, 'absence_policy_657' from game_sessions where reservation_id=%s", (rid,))
    barrier = Barrier(4)
    def recalculate(_):
        barrier.wait(timeout=10)
        with tx() as conn:
            owner_settlements.refresh(conn, rid)
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(recalculate, range(4)))
    with tx() as conn:
        owner = one(conn, 'select count(*) n, min(owner_cents) amount from owner_settlements where reservation_id=%s', (rid,))
        streamer = one(conn, 'select count(*) n, min(amount_cents) amount from streamer_commissions where reservation_id=%s', (rid,))
    assert (owner['n'], owner['amount'], streamer['n'], streamer['amount']) == (1, 300, 1, 50)


def test_ausencia_antiga_rejeitada_permanece_rejeitada(world, freeze):
    from test_card499_streamers import _play
    _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        conn.execute("update game_sessions set end_reason='no_show' where reservation_id=%s", (rid,))
        conn.execute("update owner_settlements set status='rejected' where reservation_id=%s", (rid,))
        conn.execute("update streamer_commissions set status='rejected' where reservation_id=%s", (rid,))
        owner_settlements.refresh(conn, rid)
    with tx() as conn:
        owner = one(conn, 'select status from owner_settlements where reservation_id=%s', (rid,))
    assert owner['status'] == 'rejected' and _commission(rid)['status'] == 'rejected'


def test_liberar_comissao_de_ausencia_nova_retida_preserva_metade(world, freeze):
    admin, _ = _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(at(2, 8, 20))
    worker.tick()
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    assert (commission['status'], commission['amount_cents']) == ('held', 50)
    response = admin.post(f"/admin/streamers/commissions/{commission['id']}/release",
                          json={'reason': 'contestação encerrada', 'expected_version': commission['version'],
                                'idempotency_key': 'ausencia-657-liberacao'})
    assert response.status_code == 200, response.text
    assert (response.json()['commission']['status'], response.json()['commission']['amount_cents']) == ('eligible', 50)


def test_incidente_antigo_de_outro_atendimento_nao_transforma_ausencia_em_falha(world, freeze):
    from app.services import sessions
    _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(at(2, 8, 20))
    with tx() as conn:
        session = one(conn, 'select * from game_sessions where reservation_id=%s', (rid,))
        conn.execute('''insert into service_incidents(console_id, kind, description, started_at)
                        values (%s, 'console_failure', 'outro atendimento', %s)''',
                     (session['console_id'], at(1, 8)))
        sessions.end_session(conn, session, 'no_show')
    with tx() as conn:
        actual = one(conn, 'select end_reason from game_sessions where reservation_id=%s', (rid,))
        refund = one(conn, 'select count(*) n from refunds rf join payments p on p.id=rf.payment_id where p.reservation_id=%s', (rid,))
    assert actual['end_reason'] == 'no_show' and refund['n'] == 0
    assert (_commission(rid)['status'], _commission(rid)['amount_cents']) == ('eligible', 50)


def test_indisponibilidade_pontual_apos_inicio_nao_causa_estorno_integral(world, freeze):
    from app.services import sessions
    _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(at(2, 8, 20))
    with tx() as conn:
        session = one(conn, 'select * from game_sessions where reservation_id=%s', (rid,))
        conn.execute('''insert into service_incidents(console_id, kind, description, started_at, resolved_at)
                        values (%s, 'agent_offline', 'interrupção breve', %s, %s)''',
                     (session['console_id'], at(2, 8, 8), at(2, 8, 9)))
        sessions.end_session(conn, session, 'no_show')
    with tx() as conn:
        actual = one(conn, 'select end_reason from game_sessions where reservation_id=%s', (rid,))
        refund = one(conn, 'select count(*) n from refunds rf join payments p on p.id=rf.payment_id where p.reservation_id=%s', (rid,))
    assert actual['end_reason'] == 'no_show' and refund['n'] == 0
    assert _commission(rid)['status'] == 'held'


def test_indisponibilidade_ambigua_nao_estorna_e_retem_para_analise(world, freeze):
    from app.services import sessions
    _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(at(2, 8, 20))
    with tx() as conn:
        session = one(conn, 'select * from game_sessions where reservation_id=%s', (rid,))
        conn.execute('''insert into service_incidents(console_id, kind, description, started_at)
                        values (%s, 'agent_offline', 'sinal tardio', %s)''',
                     (session['console_id'], at(2, 8, 9)))
        sessions.end_session(conn, session, 'no_show')
    with tx() as conn:
        actual = one(conn, 'select end_reason from game_sessions where reservation_id=%s', (rid,))
        refund = one(conn, 'select count(*) n from refunds rf join payments p on p.id=rf.payment_id where p.reservation_id=%s', (rid,))
        owner = one(conn, 'select status from owner_settlements where reservation_id=%s', (rid,))
    assert actual['end_reason'] == 'no_show' and refund['n'] == 0
    assert owner['status'] == 'held' and _commission(rid)['status'] == 'held'
