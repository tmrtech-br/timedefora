from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app import worker
from app.core.db import one, tx
from app.services import owner_settlements, payments
from conftest import at
from test_card499_streamers import _buy, _commission, _payment, _setup


def test_ausencia_real_apura_uma_vez_e_resiste_a_recalculos_concorrentes(world, freeze):
    _setup(world, freeze, owned=True)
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
