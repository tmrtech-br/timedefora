"""Card 482: estorno recusado não trava a liberação para sempre; quem decide é o admin, com motivo."""
from uuid import uuid4

from app.config import settings
from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.services import owner_payouts, owner_settlements, payments

from conftest import admin_api, at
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


def _status(sid):
    with tx() as conn:
        return one(conn, 'select status, hold_reason from owner_settlements where id=%s', (sid,))


def _pede_estorno_total_e_recusa(rid, monkeypatch):
    """Card 483 + 482: estorno sem resposta retém; depois o provedor recusa."""
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        payments._request_refund(conn, p['id'], p['amount_cents'], 'Sem resposta', None)

    class Recusa:
        def refund(self, *args):
            raise AppError(502, 'mp_refund_error', 'Estorno recusado em teste.')

    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(payments, 'get_provider', lambda *a, **kw: Recusa())
    return p


def test_recusa_apos_retencao_continua_retida_ate_o_admin_liberar(world, freeze, monkeypatch):
    admin, _ = admin_api('adm482r', role='admin')
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482recusa', end_reason='time_up')
    assert _status(st['id'])['status'] == 'eligible'
    p = _pede_estorno_total_e_recusa(rid, monkeypatch)
    assert _status(st['id'])['status'] == 'held'
    payments.dispatch_refunds(p['id'])
    state = _status(st['id'])
    assert state['status'] == 'held' and 'recusado' in state['hold_reason'].lower(), state
    with tx() as conn:
        owner_payouts.schedule_due(conn, at(9, 9))
        assert one(conn, """select count(*) n from owner_payouts where settlement_id=%s
                            and status<>'cancelled'""", (st['id'],))['n'] == 0
    item = _item(admin, st['id'])
    assert item['cause'] == 'failed_refund' and item['can_release'], item
    r = _release(admin, item)
    assert r.status_code == 200 and r.json()['settlement']['status'] == 'eligible', r.text
    with tx() as conn:
        owner_settlements.refresh(conn, rid)
    assert _status(st['id'])['status'] == 'eligible'


def test_recusa_seguida_de_estorno_concluido_libera_o_recalculo(world, freeze, monkeypatch):
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482depois', end_reason='time_up')
    p = _pede_estorno_total_e_recusa(rid, monkeypatch)
    payments.dispatch_refunds(p['id'])
    assert _status(st['id'])['status'] == 'held'
    _refund(rid, 'completed', p['amount_cents'] // 2, '0 seconds')
    with tx() as conn:
        owner_settlements.refresh(conn, rid)
    assert _status(st['id'])['status'] == 'held', 'cobertura parcial não basta'
    _refund(rid, 'completed', p['amount_cents'] - p['amount_cents'] // 2, '0 seconds')
    with tx() as conn:
        owner_settlements.refresh(conn, rid)
    assert _status(st['id'])['status'] != 'held'


def test_liberacao_nao_vale_para_recusa_futura(world, freeze):
    admin, _ = admin_api('adm482f', role='admin')
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482futura')
    _refund(rid, 'failed', 100, '2 hours')
    assert _release(admin, _item(admin, st['id'])).status_code == 200
    assert _item(admin, st['id'])['cause'] == 'session_end_review'
    _refund(rid, 'failed', 100, '1 hour')
    assert _item(admin, st['id'])['cause'] == 'failed_refund'


def test_um_estorno_concluido_nao_cobre_duas_recusas(world, freeze):
    admin, _ = admin_api('adm482s', role='admin')
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482soma')
    _refund(rid, 'failed', 100, '3 hours')
    _refund(rid, 'failed', 100, '2 hours')
    _refund(rid, 'completed', 100, '1 hour')
    with tx() as conn:
        owner_settlements.refresh(conn, rid)
    assert _item(admin, st['id'])['cause'] == 'failed_refund'


def test_recusa_antes_da_apuracao_existir_tambem_retem(world, freeze):
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482antes', end_reason='time_up')
    with tx() as conn:
        conn.execute('delete from owner_payouts where settlement_id=%s', (st['id'],))
        conn.execute('delete from owner_settlements where id=%s', (st['id'],))
    _refund(rid, 'failed', 100)
    with tx() as conn:
        owner_settlements.refresh(conn, rid)
        assert one(conn, 'select status from owner_settlements where reservation_id=%s', (rid,))['status'] == 'held'


def test_recusa_parcial_em_apuracao_ja_elegivel_retem_ate_o_admin_liberar(world, freeze, monkeypatch):
    admin, _ = admin_api('adm482p', role='admin')
    _, _, rid, st = _make_held_real_session(world, freeze, 'c482parcial', end_reason='time_up')
    with tx() as conn:
        owner_payouts.schedule_due(conn, at(9, 9))
        assert _status(st['id'])['status'] == 'eligible'
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        payments._request_refund(conn, p['id'], p['amount_cents'] // 2, 'Cortesia', None)

    class Recusa:
        def refund(self, *args):
            raise AppError(502, 'mp_refund_error', 'Estorno recusado em teste.')

    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(payments, 'get_provider', lambda *a, **kw: Recusa())
    assert _status(st['id'])['status'] == 'eligible'
    payments.dispatch_refunds(p['id'])
    state = _status(st['id'])
    assert state['status'] == 'held' and 'recusado' in state['hold_reason'].lower(), state
    with tx() as conn:
        owner_settlements.refresh(conn, rid)
        assert one(conn, """select count(*) n from owner_payouts where settlement_id=%s
                            and status<>'cancelled'""", (st['id'],))['n'] == 0
    item = _item(admin, st['id'])
    assert item['cause'] == 'failed_refund' and item['can_release'], item
    r = _release(admin, item)
    assert r.status_code == 200 and r.json()['settlement']['status'] == 'eligible', r.text
