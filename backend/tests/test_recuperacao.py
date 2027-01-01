"""Falha da plataforma: cliente escolhe remarcar (sem custo) ou estorno, uma única vez."""
from datetime import timedelta
import pytest

from app import worker
from app.core.db import one, tx
from app.gamebridge.registry import _ADAPTERS
from app.services import preparation

from conftest import at, login, make_user, pay, reserve


def _falhou_durante_sessao(world, freeze):
    from app.core.db import insert
    from app.services import sessions

    with tx() as conn:
        insert(conn, 'price_packages', {'name': '60 min', 'minutes': 60, 'price_cents': 10000})
    freeze(at(2, 8))
    api = login(make_user('rec_parcial'))
    response = reserve(api, world, 60)
    assert response.status_code == 201, response.text
    rid = response.json()['id']
    assert pay(api, rid).status_code == 200
    joined = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    freeze(at(2, 8, 30))
    with tx() as conn:
        session = one(conn, 'select * from game_sessions where reservation_id=%s', (rid,))
        sessions.end_session(conn, session, 'failure')
        assert one(conn, 'select seconds_used from game_sessions where id=%s', (session['id'],))['seconds_used'] == 1800
        payment = one(conn, 'select * from payments where reservation_id=%s', (rid,))
    return api, rid, payment


def _estado_estorno(monkeypatch, status):
    from app.core.errors import AppError
    from app.services import payments
    from app.services.payment_providers import SimulatedProvider

    if status == 'requested':
        monkeypatch.setattr(payments, 'refund_after_commit', lambda conn, refund: refund)
    elif status in ('processing', 'failed'):
        def unavailable(*args):
            code = 'mp_refund_error' if status == 'failed' else 'mp_unreachable'
            raise AppError(502, code, 'Falha do provedor em teste')
        monkeypatch.setattr(SimulatedProvider, 'refund', unavailable)


@pytest.mark.parametrize('status', ['requested', 'processing', 'completed'])
def test_estorno_proporcional_do_cliente_nao_pode_ser_repetido(world, freeze, monkeypatch, status):
    api, rid, payment = _falhou_durante_sessao(world, freeze)
    _estado_estorno(monkeypatch, status)
    first = api.post(f'/reservations/{rid}/platform-refund')
    assert first.status_code == 200, first.text
    assert first.json()['status'] == status
    with tx() as conn:
        refund = one(conn, 'select * from refunds where payment_id=%s', (payment['id'],))
        assert refund['amount_cents'] == 5000
        assert one(conn, 'select status from payments where id=%s', (payment['id'],))['status'] == 'approved'
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'completed'
    assert api.post(f'/reservations/{rid}/platform-refund').status_code == 409
    assert api.get(f'/reservations/{rid}/recovery').status_code == 409
    assert api.post(f'/reservations/{rid}/reschedule', json={}).status_code == 409
    with tx() as conn:
        assert one(conn, 'select count(*) n from refunds where payment_id=%s', (payment['id'],))['n'] == 1


@pytest.mark.parametrize('status', ['requested', 'processing', 'completed'])
@pytest.mark.parametrize('admin_amount', [2500, 5000, 7500])
def test_estorno_admin_abate_direito_proporcional_do_cliente(world, freeze, monkeypatch, status, admin_amount):
    from app.services import payments

    api, rid, payment = _falhou_durante_sessao(world, freeze)
    _estado_estorno(monkeypatch, status)
    with tx() as conn:
        admin_refund = payments.create_refund(conn, payment['id'], admin_amount, 'Estorno administrativo', None)
    assert admin_refund['status'] == status
    remaining = max(0, 5000 - admin_amount)
    options = api.get(f'/reservations/{rid}/recovery')
    if remaining:
        assert options.status_code == 200, options.text
        assert options.json()['refund_cents'] == remaining
        assert options.json()['minutes'] == 0 and options.json()['same_game'] is None
        client_refund = api.post(f'/reservations/{rid}/platform-refund')
        assert client_refund.status_code == 200, client_refund.text
        assert client_refund.json()['amount_cents'] == remaining
    else:
        assert options.status_code == 409
    assert api.post(f'/reservations/{rid}/platform-refund').status_code == 409
    with tx() as conn:
        total = one(conn, 'select sum(amount_cents) amount, count(*) n from refunds where payment_id=%s', (payment['id'],))
    assert total['amount'] == max(admin_amount, 5000)
    assert total['n'] == (2 if remaining else 1)


@pytest.mark.parametrize('choice', ['platform-refund', 'reschedule'])
def test_estorno_proporcional_recusado_bloqueia_remarcacao(world, freeze, monkeypatch, choice):
    api, rid, payment = _falhou_durante_sessao(world, freeze)
    with monkeypatch.context() as patch:
        _estado_estorno(patch, 'failed')
        response = api.post(f'/reservations/{rid}/platform-refund')
        assert response.status_code == 200 and response.json()['status'] == 'failed'
    options = api.get(f'/reservations/{rid}/recovery')
    assert options.status_code == 200, options.text
    assert options.json()['minutes'] == 30 and options.json()['refund_cents'] == 5000
    body = {'obligation_id': options.json()['retry_obligation_id']} if choice == 'platform-refund' else {}
    response = api.post(f'/reservations/{rid}/{choice}', json=body)
    assert response.status_code == (200 if choice == 'platform-refund' else 409), response.text


@pytest.mark.parametrize('partial', [False, True])
@pytest.mark.parametrize('pending', [False, True])
def test_estorno_admin_pendente_bloqueia_remarcacao(world, freeze, monkeypatch, partial, pending):
    from app.core.errors import AppError
    from app.services import payments
    from app.services.payment_providers import SimulatedProvider

    api, rid = _falhou(world, freeze, 'estorno_admin')
    def offline(*args):
        raise AppError(502, 'mp_unreachable', 'Provedor indisponível em teste')
    if pending:
        monkeypatch.setattr(SimulatedProvider, 'refund', offline)
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        amount = payment['amount_cents'] // 2 if partial else payment['amount_cents']
        refund = payments.create_refund(conn, payment['id'], amount, 'Estorno administrativo', None)
    assert refund['status'] == ('processing' if pending else 'completed')
    assert api.post(f'/reservations/{rid}/reschedule', json={}).status_code == 409
    from conftest import admin_api
    admin, _ = admin_api()
    assert admin.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 9).isoformat(), 'reason': 'Remarcação administrativa em teste',
    }).status_code == 409
    opts = api.get(f'/reservations/{rid}/recovery')
    if partial:
        assert opts.status_code == 200 and opts.json()['same_game'] is None
        assert opts.json()['refund_cents'] == payment['amount_cents'] - amount


def test_estorno_definitivamente_recusado_bloqueia_remarcacao(world, freeze, monkeypatch):
    from app.core.errors import AppError
    from app.services.payment_providers import SimulatedProvider

    api, rid = _falhou(world, freeze, 'estorno_recusado')
    def rejected(*args):
        raise AppError(502, 'mp_refund_error', 'Recusa definitiva em teste')
    monkeypatch.setattr(SimulatedProvider, 'refund', rejected)
    assert api.post(f'/reservations/{rid}/platform-refund').json()['status'] == 'failed'
    assert api.post(f'/reservations/{rid}/reschedule', json={}).status_code == 409


def test_estorno_nao_usa_credito_ja_remarcado(world, freeze):
    from app.core.errors import AppError
    from app.services import payments

    api, rid = _falhou(world, freeze, 'credito_remarcado')
    assert api.post(f'/reservations/{rid}/reschedule', json={}).status_code == 200
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        with pytest.raises(AppError, match='remarcada'):
            payments.create_refund(conn, payment['id'], payment['amount_cents'], 'Estorno administrativo', None)


def test_remarcacao_e_estorno_concorrentes_usam_um_unico_credito(world, freeze):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.core.errors import AppError
    from app.services import payments

    api, rid = _falhou(world, freeze, 'credito_concorrente')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (rid,))
    barrier = Barrier(2)
    def refund():
        barrier.wait(5)
        try:
            with tx() as conn:
                payments.create_refund(conn, payment['id'], payment['amount_cents'], 'Estorno concorrente', None)
            return 200
        except AppError:
            return 409
    def reschedule():
        barrier.wait(5)
        return api.post(f'/reservations/{rid}/reschedule', json={}).status_code
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(refund), pool.submit(reschedule)
        assert sorted([a.result(10), b.result(10)]) == [200, 409]


def _falhou(world, freeze, user):
    """Reserva paga cujo console não ficou pronto → "Em resolução"."""
    _ADAPTERS['simulated'].fail_prepare.add(str(world['console']['id']))
    freeze(at(2, 8, 0))
    api = login(make_user(user))
    rid = reserve(api, world, 10).json()['id']
    assert pay(api, rid).status_code == 200
    worker.tick()
    freeze(at(2, 8, 0) + preparation.PREP_GRACE_PSN + timedelta(seconds=5))
    worker.tick()
    _ADAPTERS['simulated'].fail_prepare.discard(str(world['console']['id']))
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'needs_resolution'
    return api, rid


def test_admin_reschedule_preserves_attempt_evidence(world, freeze):
    from conftest import admin_api
    _, rid = _falhou(world, freeze, 'admin_recibo')
    with tx() as conn:
        prep = one(conn, 'select id from console_preparations where reservation_id=%s', (rid,))
        evidence = conn.execute('select attempt,not_dispatched_at from preparation_cleanup_receipts '
                                'where preparation_id=%s order by attempt', (prep['id'],)).fetchall()
        assert evidence and all(row['not_dispatched_at'] for row in evidence)
    admin, _ = admin_api()
    result = admin.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 9).isoformat(), 'reason': 'Remarcação administrativa de teste'})
    assert result.status_code == 200, result.text
    with tx() as conn:
        assert conn.execute('select attempt,not_dispatched_at from preparation_cleanup_receipts '
                            'where preparation_id=%s order by attempt', (prep['id'],)).fetchall() == evidence
        assert one(conn, "select 1 from audit_logs where action='reservation.rescheduled' and record_id=%s", (rid,))


@pytest.mark.parametrize('prep_status', ['ready', 'pending'])
def test_admin_reschedules_confirmed_safe_preparation_without_session(world, freeze, prep_status):
    from conftest import admin_api
    _, rid = _falhou(world, freeze, 'admin_confirmada_' + prep_status)
    with tx() as conn:
        conn.execute("update reservations set status='confirmed' where id=%s", (rid,))
        conn.execute('update console_preparations set status=%s,attempt_until=null where reservation_id=%s',
                     (prep_status, rid))
        assert not one(conn, 'select 1 from game_sessions where reservation_id=%s', (rid,))
    admin, _ = admin_api()
    result = admin.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 9).isoformat(), 'reason': 'Remarcação administrativa segura'})
    assert result.status_code == 200, result.text


def test_admin_can_resolve_ambiguous_legacy_with_audit(world, freeze):
    from conftest import admin_api
    _, rid = _falhou(world, freeze, 'admin_legado')
    with tx() as conn:
        prep = one(conn, 'select id,attempts from console_preparations where reservation_id=%s', (rid,))
        conn.execute('''insert into preparation_cleanup_cutovers(preparation_id,required_from)
                        select id,attempts+1 from console_preparations where id=%s''', (prep['id'],))
        prior = conn.execute('select attempt,not_dispatched_at from preparation_cleanup_receipts '
                             'where preparation_id=%s order by attempt', (prep['id'],)).fetchall()
    admin, _ = admin_api()
    result = admin.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 9).isoformat(), 'reason': 'Verificação operacional concluída',
        'resolve_legacy_cleanup': True})
    assert result.status_code == 200, result.text
    with tx() as conn:
        resolution = one(conn, 'select * from preparation_legacy_resolutions where preparation_id=%s', (prep['id'],))
        assert resolution and resolution['reason'] == 'Verificação operacional concluída'
        assert one(conn, "select 1 from audit_logs where action='admin.preparation_legacy_cleanup_resolved' and record_id=%s",
                   (str(prep['id']),))
        assert conn.execute('select attempt,not_dispatched_at from preparation_cleanup_receipts '
                            'where preparation_id=%s order by attempt', (prep['id'],)).fetchall() == prior


def test_admin_explicitly_resolves_unleased_attempt_without_inventing_receipt(world, freeze):
    from conftest import admin_api
    _, rid = _falhou(world, freeze, 'admin_sem_concessao')
    with tx() as conn:
        prep = one(conn, 'select id from console_preparations where reservation_id=%s', (rid,))
        conn.execute('update preparation_cleanup_receipts set not_dispatched_at=null where preparation_id=%s', (prep['id'],))
    admin, _ = admin_api()
    result = admin.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 9).isoformat(), 'reason': 'Verificação operacional concluída',
        'resolve_unleased_cleanup': True})
    assert result.status_code == 200, result.text
    with tx() as conn:
        assert one(conn, 'select 1 from preparation_unleased_resolutions where preparation_id=%s', (prep['id'],))
        assert one(conn, "select 1 from audit_logs where action='admin.preparation_unleased_cleanup_resolved' and record_id=%s",
                   (str(prep['id']),))
        assert not one(conn, '''select 1 from preparation_cleanup_receipts where preparation_id=%s
                                and (confirmed_at is not null or unleased_confirmed_at is not null)''', (prep['id'],))


def test_client_cannot_use_admin_manual_cleanup_resolution(world, freeze):
    api, rid = _falhou(world, freeze, 'sem_permissao_limpeza')
    response = api.post(f'/admin/reservations/{rid}/reschedule', json={
        'start_at': at(2, 9).isoformat(), 'reason': 'Verificação operacional concluída',
        'resolve_unleased_cleanup': True})
    assert response.status_code == 403
    with tx() as conn:
        assert not one(conn, 'select 1 from preparation_unleased_resolutions where reservation_id=%s', (rid,))


@pytest.mark.parametrize('terminal_status', ['completed', 'cancelled', 'expired', 'refunded', 'no_show'])
def test_legacy_terminal_history_does_not_block_next_preparation(world, freeze, terminal_status):
    _, rid = _falhou(world, freeze, 'historico_terminal')
    with tx() as conn:
        prep = one(conn, 'select id from console_preparations where reservation_id=%s', (rid,))
        conn.execute('delete from preparation_cleanup_receipts where preparation_id=%s', (prep['id'],))
        conn.execute('''insert into preparation_cleanup_cutovers(preparation_id,required_from)
                        select id,attempts+1 from console_preparations where id=%s''', (prep['id'],))
        conn.execute('update reservations set status=%s where id=%s', (terminal_status, rid))
    api = login(make_user('apos_historico'))
    booking = reserve(api, world, 10, 'scheduled', at(2, 9))
    assert booking.status_code == 201, booking.text
    successor = booking.json()['id']
    assert pay(api, successor).status_code == 200
    freeze(at(2, 9))
    assert preparation.ensure_now(successor) == 'ready'
    with tx() as conn:
        assert one(conn, 'select attempts from console_preparations where reservation_id=%s', (successor,))['attempts'] > 0


def test_remarcar_no_proximo_horario_sem_custo(world, freeze, monkeypatch):
    api, rid = _falhou(world, freeze, 'rec_remarca')
    from test_energia_console import _calls
    calls = _calls(monkeypatch)
    room = api.get(f'/reservations/{rid}/waiting-room').json()
    assert room['recovery']['minutes'] == 10 and room['recovery']['refund_cents'] > 0
    opts = api.get(f'/reservations/{rid}/recovery').json()
    assert opts['same_game'] is not None
    new = api.post(f'/reservations/{rid}/reschedule', json={})
    assert new.status_code == 200, new.text
    preparation.refresh_due(new.json()['reservation_id'])
    assert calls['connect'] == 1
    with tx() as conn:
        n = one(conn, 'select * from reservations where id=%s', (new.json()['reservation_id'],))
        old = one(conn, 'select status, resolution_notes from reservations where id=%s', (rid,))
    assert n['status'] == 'confirmed' and n['total_cents'] == 0 and n['minutes'] == 10 and str(n['rescheduled_from']) == rid
    assert old['status'] == 'cancelled' and old['resolution_notes'].startswith('Remarcada')
    # só uma vez
    assert api.post(f'/reservations/{rid}/reschedule', json={}).status_code == 409
    assert api.post(f'/reservations/{rid}/platform-refund').status_code == 409


def test_estorno_por_falha_da_plataforma(world, freeze):
    api, rid = _falhou(world, freeze, 'rec_estorno')
    r = api.post(f'/reservations/{rid}/platform-refund')
    assert r.status_code == 200, r.text
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'refunded'
        assert one(conn, "select count(*) n from refunds where reservation_id=%s", (rid,))['n'] == 1
    assert api.post(f'/reservations/{rid}/platform-refund').status_code == 409


def test_reserva_normal_nao_tem_recuperacao(world, freeze):
    freeze(at(2, 8, 0))
    api = login(make_user('rec_normal'))
    rid = reserve(api, world, 10).json()['id']
    pay(api, rid)
    assert api.get(f'/reservations/{rid}/waiting-room').json()['recovery'] is None
    assert api.get(f'/reservations/{rid}/recovery').status_code == 409


@pytest.mark.parametrize('depth', [1, 2])
def test_estorno_remarcado_preserva_valor_por_minuto_da_raiz(world, freeze, depth):
    api, rid, payment = _falhou_durante_sessao(world, freeze)
    for _ in range(depth):
        response = api.post(f'/reservations/{rid}/reschedule', json={})
        assert response.status_code == 200, response.text
        rid = response.json()['reservation_id']
        with tx() as conn:
            conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
        options = api.get(f'/reservations/{rid}/recovery')
        assert options.status_code == 200, options.text
        assert options.json()['minutes'] == 30
        assert options.json()['refund_cents'] == 5000
    response = api.post(f'/reservations/{rid}/platform-refund')
    assert response.status_code == 200, response.text
    assert response.json()['amount_cents'] == 5000
