"""Falha da plataforma: cliente escolhe remarcar (sem custo) ou estorno, uma única vez."""
from datetime import timedelta
import pytest

from app import worker
from app.core.db import one, tx
from app.gamebridge.registry import _ADAPTERS
from app.services import preparation

from conftest import at, login, make_user, pay, reserve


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


def test_estorno_definitivamente_recusado_permite_nova_escolha(world, freeze, monkeypatch):
    from app.core.errors import AppError
    from app.services.payment_providers import SimulatedProvider

    api, rid = _falhou(world, freeze, 'estorno_recusado')
    def rejected(*args):
        raise AppError(502, 'mp_refund_error', 'Recusa definitiva em teste')
    monkeypatch.setattr(SimulatedProvider, 'refund', rejected)
    assert api.post(f'/reservations/{rid}/platform-refund').json()['status'] == 'failed'
    assert api.post(f'/reservations/{rid}/reschedule', json={}).status_code == 200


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


def test_remarcar_no_proximo_horario_sem_custo(world, freeze):
    api, rid = _falhou(world, freeze, 'rec_remarca')
    room = api.get(f'/reservations/{rid}/waiting-room').json()
    assert room['recovery']['minutes'] == 10 and room['recovery']['refund_cents'] > 0
    opts = api.get(f'/reservations/{rid}/recovery').json()
    assert opts['same_game'] is not None
    new = api.post(f'/reservations/{rid}/reschedule', json={})
    assert new.status_code == 200, new.text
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
