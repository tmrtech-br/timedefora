"""A infraestrutura de repasse aceita cancelamentos sem criar novas apurações."""
import pytest
from uuid import UUID

from app.core.db import one, tx
from app.services import owner_payouts, retained_values, streamer_dashboard, streamers
from conftest import at, make_user
from test_card585_lembrete_repasse import _sale, _summary


@pytest.mark.parametrize('sem_sessao', [True, False])
def test_repasses_aguardam_referencia_do_cancelamento(world, freeze, sem_sessao):
    admin, streamer, rid = _sale(world, freeze)
    streamer_user = make_user('streamer_673')
    streamer_id = UUID(streamer['id'])
    with tx() as conn:
        conn.execute("update streamers set user_id=%s, linked_at=now(), linked_via='invite' where id=%s",
                     (streamer_user['id'], streamer_id))
        for table in ('owner_settlements', 'streamer_commissions'):
            conn.execute(f"""update {table} set origin='late_cancel', reference_at=%s,
                session_id=case when %s then null else session_id end where reservation_id=%s""",
                (at(10, 8), sem_sessao, rid))
    freeze(at(11, 7, 59))
    with tx() as conn:
        assert owner_payouts.schedule_due(conn) == 0
        assert streamers._money(conn, [streamer_id])[streamer_id]['pending_cents'] == 100
    assert _summary(admin)['streamers']['count'] == 0
    freeze(at(11, 8))
    with tx() as conn:
        assert owner_payouts.schedule_due(conn) == 1
        payout = one(conn, '''select p.id from owner_payouts p join owner_settlements st
            on st.id=p.settlement_id where st.reservation_id=%s''', (rid,))
        assert payout
        assert owner_payouts.schedule_due(conn) == 0
        assert streamers._money(conn, [streamer_id])[streamer_id]['available_cents'] == 100
        assert any(str(item['reservation_id']) == rid for item in retained_values._owner_items(conn))
        assert any(str(item['reservation_id']) == rid for item in retained_values._streamer_items(conn))
        sales = streamer_dashboard.sales(conn, streamer_user['id'], streamer_id, None, None, 1, None)
        assert sales['total'] == 1 and sales['itens'][0]['situacao'] == 'liberada'
        conn.execute("update streamer_commissions set status='held', hold_reason='Revisão manual' where reservation_id=%s", (rid,))
    queue = admin.get('/admin/streamers/commissions/review')
    assert queue.status_code == 200 and any(row['reservation_id'] == rid for row in queue.json())
    with tx() as conn:
        conn.execute("update streamer_commissions set status='eligible', hold_reason=null where reservation_id=%s", (rid,))
    summary = _summary(admin)
    assert summary['owners']['count'] == 1
    assert summary['streamers']['count'] == 1
    listed = admin.get('/admin/owner-payouts')
    assert listed.status_code == 200 and any(row['id'] == str(payout['id']) for row in listed.json())
    with tx() as conn:
        assert owner_payouts.dispatch(conn) == 1
        assert owner_payouts.dispatch(conn) == 0
    assert admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={}).status_code == 200
    url = f"/admin/streamers/{streamer_id}/payouts"
    body = {'expected_amount_cents': 100,
            'expected_pix_updated_at': admin.get(f'/admin/streamers/{streamer_id}').json()['pix_updated_at'],
            'idempotency_key': 'card673-test-payout'}
    result = admin.post(url, json=body)
    assert result.status_code == 201, result.text
    assert admin.post(url, json=body).json()['idempotent'] is True
    with tx() as conn:
        assert one(conn, 'select count(*) n from streamer_payouts where streamer_id=%s', (streamer_id,))['n'] == 1
