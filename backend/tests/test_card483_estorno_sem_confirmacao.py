"""Card 483: a partida só encerra com estorno confirmado; chargeback alcança a reserva remarcada."""
from datetime import timedelta

import pytest

from app import worker
from app.core.db import one, tx
from app.services import owner_settlements, payments

from conftest import at, login, make_user, reserve
from test_card475_estorno_reserva import _estado, _paga


def _session(rid):
    with tx() as conn:
        return one(conn, 'select * from game_sessions where reservation_id=%s', (rid,))


def _conecta(world, freeze, nome):
    api, rid, p = _paga(world, freeze, nome)
    freeze(at(2, 9, 1))
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    return api, rid, p


def test_estorno_sem_confirmacao_nao_agenda_encerramento(world, freeze):
    _, rid, p = _conecta(world, freeze, 'semconf483')
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Aguardando', None)
    assert _session(rid)['forced_end_at'] is None
    payments.dispatch_refunds(p['id'])
    with tx() as conn:
        assert one(conn, 'select status from refunds where id=%s', (rf['id'],))['status'] == 'completed'
    assert _session(rid)['forced_end_at'] == at(2, 9, 1) + timedelta(seconds=60)


def _remarca(world, freeze, nome):
    api, rid, p = _paga(world, freeze, nome)
    new = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9, 30))
    assert new.status_code == 201, new.text
    nid = new.json()['id']
    with tx() as conn:
        conn.execute("update reservations set status='cancelled' where id=%s", (rid,))
        conn.execute("""update reservations set status='confirmed', rescheduled_from=%s, hold_expires_at=null,
                        total_cents=0, discount_cents=price_cents where id=%s""", (rid, nid))
    return api, rid, nid, p


@pytest.mark.parametrize('status,final', [('charged_back', 'cancelled'), ('refunded', 'refunded')])
def test_reversao_alcanca_reserva_remarcada_ainda_nao_conectada(world, freeze, status, final):
    api, rid, nid, p = _remarca(world, freeze, 'rem483' + status[:4])
    with tx() as conn:
        payments.apply_status(conn, p['id'], status, 'webhook')
        assert one(conn, 'select status from reservations where id=%s', (nid,))['status'] == final
    freeze(at(2, 9, 31))
    worker.tick()
    assert api.post(f'/reservations/{nid}/join', json={'input_device': 'gamepad'}).status_code >= 400


def test_estorno_pendente_ao_fim_da_sessao_retem_o_repasse(world, freeze):
    _, rid, p = _conecta(world, freeze, 'repasse483')
    with tx() as conn:
        conn.execute('update reservations set owner_user_id=user_id, owner_share_bps=3000 where id=%s', (rid,))
        payments._request_refund(conn, p['id'], p['amount_cents'], 'Sem resposta', None)
    freeze(at(2, 9, 45))
    with tx() as conn:
        worker._end_expired_sessions(conn, at(2, 9, 45))
        owner_settlements.refresh(conn, rid)
        st = one(conn, 'select status from owner_settlements where reservation_id=%s', (rid,))
    assert st and st['status'] == 'held', st
