"""A infraestrutura de repasse aceita cancelamentos sem criar novas apurações."""
import pytest

from app.core.db import one, tx
from app.services import owner_payouts
from conftest import at
from test_card585_lembrete_repasse import _sale, _summary


@pytest.mark.parametrize('sem_sessao', [True, False])
def test_repasses_aguardam_referencia_do_cancelamento(world, freeze, sem_sessao):
    admin, _, rid = _sale(world, freeze)
    with tx() as conn:
        for table in ('owner_settlements', 'streamer_commissions'):
            conn.execute(f"""update {table} set origin='late_cancel', reference_at=%s,
                session_id=case when %s then null else session_id end where reservation_id=%s""",
                (at(10, 8), sem_sessao, rid))
    freeze(at(11, 7, 59))
    with tx() as conn:
        assert owner_payouts.schedule_due(conn) == 0
    assert _summary(admin)['streamers']['count'] == 0
    freeze(at(11, 8))
    with tx() as conn:
        assert owner_payouts.schedule_due(conn) == 1
        assert one(conn, '''select 1 from owner_payouts p join owner_settlements st
            on st.id=p.settlement_id where st.reservation_id=%s''', (rid,))
        assert owner_payouts.schedule_due(conn) == 0
    summary = _summary(admin)
    assert summary['owners']['count'] == 1
    assert summary['streamers']['count'] == 1
