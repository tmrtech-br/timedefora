"""Card 678 delta: provas financeiras e resolução de legado."""
import pytest
from app.core.db import insert, one, tx
from conftest import admin_api, at
from test_recuperacao import _falhou


def _body(rid, amount, evidence='ev-678', incident=None, due=None):
    return {'reservation_id': rid, 'incident_id': str(incident) if incident else None,
            'amount_due_cents': due or amount, 'provider_amount_cents': amount,
            'provider_evidence_at': at(2, 8).isoformat(), 'provider_evidence': evidence,
            'reason': 'Comprovante conferido', 'confirm_no_active_reversal': True}


def test_falha_coberta_nao_pode_ser_contabilizada_de_novo(world, freeze):
    _, rid = _falhou(world, freeze, 'c678delta1')
    admin, _ = admin_api('c678delta1a')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        ob = insert(conn, 'refund_obligations', {'payment_id': p['id'], 'reservation_id': rid, 'amount_due_cents': 500})
        common = {'payment_id': p['id'], 'reservation_id': rid, 'obligation_id': ob['id'], 'legacy_uncertain': False,
                  'amount_cents': 500, 'created_at': at(2, 8)}
        failed = insert(conn, 'refunds', {**common, 'reason': 'Recusa', 'status': 'failed'})
        insert(conn, 'refunds', {**common, 'reason': 'Confirmado', 'status': 'completed', 'provider_refund_id': 'primeiro-678'})
    response = admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=_body(rid, 500, 'segundo-678'))
    assert response.status_code == 409, response.text
    with tx() as conn:
        assert one(conn, "select sum(amount_cents) s from refunds where payment_id=%s and status='completed'", (p['id'],))['s'] == 500


def test_cancelamento_equipe_apos_recusa_orienta_retentativa(world, freeze):
    from app.core.errors import AppError
    from app.services.payment_providers import SimulatedProvider
    from test_card657_refund_policy import _bought
    from unittest.mock import patch
    _, rid = _bought(world, freeze, name='c678delta2')
    admin, _ = admin_api('c678delta2a')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
    def reject(*args): raise AppError(502, 'mp_refund_error', 'Recusado')
    with patch.object(SimulatedProvider, 'refund', reject):
        result = admin.post(f"/admin/payments/{p['id']}/refund", json={'amount_cents': 500, 'reason': 'Teste de recusa'})
    assert result.status_code == 200 and result.json()['status'] == 'failed'
    result = admin.post(f'/admin/reservations/{rid}/cancel', json={'reason': 'Solicitação do cliente', 'refund': True})
    if result.status_code == 409:
        assert 'financeiro' in result.json().get('detail', '').lower()
    else:
        assert result.status_code == 200, result.text


@pytest.mark.parametrize('first_completed', [True, False])
def test_falhas_legadas_irmas_podem_ser_vinculadas_sem_duplica(world, freeze, first_completed):
    _, rid = _falhou(world, freeze, 'c678delta3')
    admin, _ = admin_api('c678delta3a')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        incident = insert(conn, 'service_incidents', {'reservation_id': rid, 'console_id': world['console']['id'],
            'kind': 'console_failure', 'description': 'Teste'})
        common = {'payment_id': p['id'], 'reservation_id': rid, 'incident_id': incident['id'],
                  'amount_cents': 500, 'created_at': at(2, 8)}
        a = insert(conn, 'refunds', {**common, 'reason': 'Falhou 1', 'status': 'failed'})
        b = insert(conn, 'refunds', {**common, 'reason': 'Falhou 2', 'status': 'failed'})
        done = insert(conn, 'refunds', {**common, 'reason': 'Confirmado', 'status': 'completed', 'provider_refund_id': 'legacy-delta-678'})
    first = done if first_completed else a
    response = admin.post(f"/admin/refund-obligations/legacy/{first['id']}/resolve", json=_body(rid, 500, 'legacy-delta-678', incident['id']))
    assert response.status_code == 200, response.text
    for row in (a,b):
        if row['id'] == first['id']: continue
        with tx() as conn:
            current = one(conn, 'select obligation_id,legacy_uncertain from refunds where id=%s', (row['id'],))
        if current['obligation_id'] is None:
            response = admin.post(f"/admin/refund-obligations/legacy/{row['id']}/resolve", json=_body(rid, 500, 'legacy-delta-678', incident['id']))
            assert response.status_code == 200, response.text
    with tx() as conn:
        rows = conn.execute('select * from refunds where payment_id=%s', (p['id'],)).fetchall()
        assert len({str(r['obligation_id']) for r in rows}) == 1
        assert not any(r['legacy_uncertain'] for r in rows)
        assert sum(r['amount_cents'] for r in rows if r['status'] == 'completed') == 500


def test_resolucao_manual_parcela_restante_respeita_valor_devido(world, freeze):
    _, rid = _falhou(world, freeze, 'c678delta4')
    admin, _ = admin_api('c678delta4a')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        ob = insert(conn, 'refund_obligations', {'payment_id': p['id'], 'reservation_id': rid, 'amount_due_cents': 1000})
        common = {'payment_id': p['id'], 'reservation_id': rid, 'obligation_id': ob['id'], 'legacy_uncertain': False,
                  'amount_cents': 500, 'created_at': at(2, 8)}
        insert(conn, 'refunds', {**common, 'reason': 'Primeira parcela', 'status': 'completed', 'provider_refund_id': 'primeira-678'})
        failed = insert(conn, 'refunds', {**common, 'reason': 'Segunda parcela', 'status': 'failed'})
    response = admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=_body(rid, 500, 'segunda-678', due=1000))
    assert response.status_code == 200, response.text
    with tx() as conn:
        assert one(conn, "select sum(amount_cents) s from refunds where payment_id=%s and status='completed'", (p['id'],))['s'] == 1000



def test_reembolso_externo_sem_linha_local_e_registrado_e_nao_duplicado(world, freeze, monkeypatch):
    from app.services import stripe_gateway
    from app.core import timeutil
    _, rid = _falhou(world, freeze, 'c678delta7')
    admin, _ = admin_api('c678delta7a')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        conn.execute("update payments set provider='stripe', provider_payment_id='pi_678delta', created_at=%s where id=%s",
                     (at(2, 8), payment['id']))
        insert(conn, 'refund_external_uncertainties', {'payment_id': payment['id'], 'detected_at': timeutil.now()})
    monkeypatch.setattr(stripe_gateway, 'confirm_external_refund', lambda *args: True, raising=False)
    body = _body(rid, 500, 're_678delta')
    body['provider_evidence_at'] = timeutil.now().isoformat()
    staff, _ = admin_api('c678delta7staff', role='admin')
    assert staff.post(f"/admin/payments/{payment['id']}/external-refund", json=body).status_code == 403
    with tx() as conn:
        pending = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': rid,
            'amount_cents': 500, 'reason': 'Em trânsito', 'status': 'processing'})
    assert admin.post(f"/admin/payments/{payment['id']}/external-refund", json=body).status_code == 409
    with tx() as conn:
        conn.execute('delete from refunds where id=%s', (pending['id'],))
    monkeypatch.setattr(stripe_gateway, 'confirm_external_refund', lambda *args: False)
    assert admin.post(f"/admin/payments/{payment['id']}/external-refund", json=body).status_code == 409
    monkeypatch.setattr(stripe_gateway, 'confirm_external_refund', lambda *args: True)
    response = admin.post(f"/admin/payments/{payment['id']}/external-refund", json=body)
    assert response.status_code == 200, response.text
    with tx() as conn:
        rows = conn.execute('select * from refunds where payment_id=%s', (payment['id'],)).fetchall()
        assert len(rows) == 1 and rows[0]['status'] == 'completed' and rows[0]['amount_cents'] == 500
        assert rows[0]['provider_refund_id'] == 're_678delta'
    assert admin.post(f"/admin/payments/{payment['id']}/external-refund", json=body).status_code == 409
