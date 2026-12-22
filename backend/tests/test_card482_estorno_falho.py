"""Card 482: estorno recusado não trava a liberação para sempre; quem decide é o admin, com motivo."""
from uuid import uuid4

from app.core.db import insert, one, tx
from app.services import owner_settlements

from conftest import admin_api
from test_card467_settlement_review import _make_held_real_session


def _refund(rid, status, cents, age='1 hour'):
    with tx() as conn:
        pm = one(conn, 'select id from payments where reservation_id=%s', (rid,))
        row = insert(conn, 'refunds', {'payment_id': pm['id'], 'reservation_id': rid, 'amount_cents': cents,
                                       'status': status, 'reason': 'Teste 482'})
        conn.execute('update refunds set created_at=clock_timestamp()-%s::interval where id=%s', (age, row['id']))


def _item(admin, sid):
    return next(i for i in admin.get('/admin/owner-payouts/review').json() if i['id'] == str(sid))


def _release(admin, item):
    return admin.post(f"/admin/owner-payouts/review/{item['id']}/release", json={
        'reason': 'Conferido no Mercado Pago', 'expected_version': item['version'],
        'expected_cause': item['cause'], 'idempotency_key': str(uuid4())})


def test_estorno_recusado_fica_retido_e_admin_decide_em_duas_etapas(world, freeze):
    admin, _ = admin_api('adm482', role='admin')
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482falho')
    _refund(rid, 'failed', 100)
    item = _item(admin, st['id'])
    assert item['cause'] == 'failed_refund' and item['can_release'], item
    assert 'recusado' in item['hold_reason'].lower()
    r = _release(admin, item)
    assert r.status_code == 200, r.text
    assert r.json()['settlement']['status'] == 'held', 'ainda há a retenção do fim da sessão'
    item = _item(admin, st['id'])
    assert item['cause'] == 'session_end_review'
    r = _release(admin, item)
    assert r.status_code == 200 and r.json()['settlement']['status'] == 'eligible', r.text


def test_falha_coberta_por_estorno_concluido_depois_e_ignorada(world, freeze):
    admin, _ = admin_api('adm482b', role='admin')
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482coberto')
    _refund(rid, 'failed', 100, '2 hours')
    _refund(rid, 'completed', 100, '1 hour')
    with tx() as conn:
        owner_settlements.refresh(conn, rid)
    assert _item(admin, st['id'])['cause'] == 'session_end_review'


def test_estorno_em_processamento_continua_bloqueando(world, freeze):
    admin, _ = admin_api('adm482c', role='admin')
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482proc')
    _refund(rid, 'failed', 100, '2 hours')
    _refund(rid, 'processing', 50)
    item = _item(admin, st['id'])
    assert item['cause'] == 'pending_refund' and not item['can_release'], item
