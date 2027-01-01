"""Card 660: a comissão do streamer no não comparecimento vale só para ausências encerradas a partir da publicação
dos Termos do Streamer que trazem a regra. O repasse do proprietário não depende desse marco."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from app import worker
from app.core.db import all_, one, tx
from app.services import owner_settlements, payments
from conftest import at, publish_absence_terms
from test_card499_streamers import _buy, _commission, _payment, _setup

ENDED = at(2, 8, 20)


def _no_show(world, freeze, *, terms_at=None):
    """Venda com cupom em console de proprietário, sem comparecimento, encerrada pelo worker às 08:20."""
    admin, _ = _setup(world, freeze, owned=True)
    if terms_at:
        publish_absence_terms(terms_at)
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(ENDED)
    worker.tick()
    return admin, rid


def _recalculate(rid):
    with tx() as conn:
        owner_settlements.refresh(conn, rid)


def _marks(rid) -> list[dict]:
    with tx() as conn:
        return [r['details'] for r in all_(conn, '''select e.details from session_events e
            join game_sessions s on s.id=e.session_id
            where s.reservation_id=%s and e.event_type='absence_terms_660' order by e.id''', (rid,))]


def _owner(rid):
    with tx() as conn:
        return one(conn, 'select owner_cents, status from owner_settlements where reservation_id=%s', (rid,))


def _result(rid):
    st = _commission(rid)
    return st['amount_cents'], st['status']


def test_ausencia_antes_do_marco_fica_sem_comissao_e_nao_muda_depois(world, freeze):
    _, rid = _no_show(world, freeze)
    assert _result(rid) == (0, 'cancelled')
    assert (_owner(rid)['owner_cents'], _owner(rid)['status']) == (300, 'eligible')
    publish_absence_terms(at(2, 9, 0))
    _recalculate(rid)
    assert _result(rid) == (0, 'cancelled')
    assert [(m['applies'], m['policy_id']) for m in _marks(rid)] == [(False, None)]


def test_ausencia_depois_do_marco_paga_metade_e_grava_o_marco(world, freeze):
    _, rid = _no_show(world, freeze, terms_at=at(1, 12, 0))
    assert _result(rid) == (50, 'eligible')
    _recalculate(rid)
    mark, = _marks(rid)
    with tx() as conn:
        doc = one(conn, "select id from policy_documents where kind='streamer_terms' and version='teste-660'")
    assert (mark['applies'], mark['policy_id'], mark['version']) == (True, str(doc['id']), 'teste-660')
    assert mark['effective_at'] and mark['ended_at']


def test_marco_no_instante_do_encerramento_ja_vale(world, freeze):
    _, rid = _no_show(world, freeze, terms_at=ENDED)
    assert _result(rid) == (50, 'eligible')


def test_marco_logo_apos_o_encerramento_nao_vale(world, freeze):
    _, rid = _no_show(world, freeze, terms_at=ENDED + timedelta(microseconds=1))
    assert _result(rid) == (0, 'cancelled')


def test_versao_descartada_antes_de_valer_nao_e_marco(world, freeze):
    admin, _ = _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0), superseded_at=at(1, 13, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(ENDED)
    worker.tick()
    assert _result(rid) == (0, 'cancelled')


def test_versao_agendada_so_e_marco_quando_a_data_chega(world, freeze):
    _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0), scheduled_for=at(2, 9, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(ENDED)
    worker.tick()
    assert _result(rid) == (0, 'cancelled')


def test_ausencia_apos_o_marco_com_devolucao_parcial_e_total(world, freeze):
    _, rid = _no_show(world, freeze, terms_at=at(1, 12, 0))
    with tx() as conn:
        payments.create_refund(conn, _payment(rid)['id'], 450, 'teste parcial', None)
    assert _result(rid) == (25, 'eligible')
    assert _owner(rid)['owner_cents'] == 150
    with tx() as conn:
        payments.create_refund(conn, _payment(rid)['id'], 450, 'teste total', None)
    assert _result(rid) == (0, 'cancelled')


def test_ausencia_sem_valor_retido_vai_para_revisao_sem_comissao(world, freeze):
    admin, _ = _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    with tx() as conn:
        conn.execute('update reservations set total_cents=0, discount_cents=price_cents where id=%s', (rid,))
    freeze(ENDED)
    worker.tick()
    commission = _commission(rid)
    assert (commission['amount_cents'], commission['status']) == (0, 'held')
    response = admin.post(f"/admin/streamers/commissions/{commission['id']}/release",
                          json={'reason': 'conferido sem valor retido', 'expected_version': commission['version'],
                                'idempotency_key': 'sem-valor-660'})
    assert response.status_code == 200, response.text
    assert _result(rid) == (0, 'cancelled')


def test_primeira_apuracao_concorrente_grava_um_marco_e_uma_comissao(world, freeze):
    _setup(world, freeze, owned=True)
    publish_absence_terms(at(1, 12, 0))
    _, rid, _ = _buy(world, freeze)
    worker.tick()
    freeze(ENDED)
    with tx() as conn:
        conn.execute("update game_sessions set status='ended', end_reason='no_show', ended_at=%s where reservation_id=%s",
                     (ENDED, rid))
        conn.execute('''insert into session_events(session_id, event_type)
                        select id, 'absence_policy_657' from game_sessions where reservation_id=%s''', (rid,))
    barrier = Barrier(4)

    def recalculate(_):
        barrier.wait(timeout=10)
        _recalculate(rid)

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(recalculate, range(4)))
    assert len(_marks(rid)) == 1
    with tx() as conn:
        count = one(conn, 'select count(*) n from streamer_commissions where reservation_id=%s', (rid,))['n']
    assert count == 1 and _result(rid) == (50, 'eligible')
