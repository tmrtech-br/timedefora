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


def test_parciais_sem_incidente_nao_criam_duas_obrigacoes(world, freeze):
    from app.services import refund_obligations
    _, rid = _falhou(world, freeze, 'c678d3parcelas')
    admin, _ = admin_api('c678d3parcelasa')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        common = {'payment_id': p['id'], 'reservation_id': rid, 'amount_cents': 750,
                  'status': 'failed', 'reason': 'Legado', 'created_at': at(2, 8)}
        first = insert(conn, 'refunds', common)
        second = insert(conn, 'refunds', common)
    for row, evidence in ((first, 'parte-678-a'), (second, 'parte-678-b')):
        response = admin.post(f"/admin/refund-obligations/legacy/{row['id']}/resolve", json=_body(rid, 750, evidence, due=1500))
        assert response.status_code == 200, response.text
    with tx() as conn:
        obligations = conn.execute('select * from refund_obligations where payment_id=%s', (p['id'],)).fetchall()
        assert len(obligations) == 1
        confirmed = one(conn, "select sum(amount_cents) n from refunds where obligation_id=%s and status='completed'", (obligations[0]['id'],))['n']
        assert confirmed == 1500 and obligations[0]['amount_due_cents'] - confirmed == 0
        assert one(conn, 'select 1 from refund_obligation_resolutions where obligation_id=%s', (obligations[0]['id'],))
        assert not refund_obligations.chain_blocked(conn, rid, include_original=True)


def test_falha_maior_nao_e_encerrada_por_comprovante_menor(world, freeze):
    _, rid = _falhou(world, freeze, 'c678d3maior')
    admin, _ = admin_api('c678d3maiora')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        common = {'payment_id': p['id'], 'reservation_id': rid, 'created_at': at(2, 8), 'reason': 'Legado'}
        done = insert(conn, 'refunds', {**common, 'amount_cents': 500, 'status': 'completed', 'provider_refund_id': 'maior-678'})
        failed = insert(conn, 'refunds', {**common, 'amount_cents': 900, 'status': 'failed'})
    assert admin.post(f"/admin/refund-obligations/legacy/{done['id']}/resolve", json=_body(rid, 500, 'maior-678')).status_code == 200
    result = admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=_body(rid, 500, 'maior-678'))
    assert result.status_code in (409, 422), result.text
    with tx() as conn:
        assert one(conn, 'select obligation_id from refunds where id=%s', (failed['id'],))['obligation_id'] is None


def test_saldo_parcial_exige_vinculo_na_nova_tentativa(world, freeze):
    _, rid = _falhou(world, freeze, 'c678d3saldo')
    admin, _ = admin_api('c678d3saldoa')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        ob = insert(conn, 'refund_obligations', {'payment_id': p['id'], 'reservation_id': rid, 'amount_due_cents': 500})
        failed = insert(conn, 'refunds', {'payment_id': p['id'], 'reservation_id': rid, 'obligation_id': ob['id'],
            'legacy_uncertain': False, 'amount_cents': 300, 'reason': 'Parcela', 'status': 'failed', 'created_at': at(2, 8)})
    assert admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=_body(rid, 300, 'saldo-678', due=500)).status_code == 200
    result = admin.post(f"/admin/payments/{p['id']}/refund", json={'amount_cents': 200, 'reason': 'Saldo sem vínculo'})
    assert result.status_code == 409, result.text
    with tx() as conn:
        assert one(conn, 'select count(*) n from refund_obligations where payment_id=%s', (p['id'],))['n'] == 1


def test_irma_concluida_sem_referencia_exige_conciliacao_primeiro(world, freeze):
    _, rid = _falhou(world, freeze, 'c678d3semref')
    admin, _ = admin_api('c678d3semrefa')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        inc = insert(conn, 'service_incidents', {'reservation_id': rid, 'console_id': world['console']['id'],
            'kind': 'console_failure', 'description': 'Teste'})
        common = {'payment_id': p['id'], 'reservation_id': rid, 'incident_id': inc['id'],
                  'amount_cents': 500, 'created_at': at(2, 8), 'reason': 'Legado'}
        failed = insert(conn, 'refunds', {**common, 'status': 'failed'})
        done = insert(conn, 'refunds', {**common, 'status': 'completed'})
    response = admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=_body(rid, 500, 'semref-678', inc['id'], 1000))
    assert response.status_code == 409, response.text
    with tx() as conn:
        assert one(conn, 'select obligation_id from refunds where id=%s', (done['id'],))['obligation_id'] is None


def test_platform_refund_nao_expoe_mensagem_interna(world, freeze):
    api, rid = _falhou(world, freeze, 'c678d3priv')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        insert(conn, 'refunds', {'payment_id': p['id'], 'reservation_id': rid,
            'amount_cents': 500, 'reason': 'Legado', 'status': 'failed'})
    response = api.post(f'/reservations/{rid}/platform-refund', json={})
    assert response.status_code == 409, response.text
    text = response.json()['detail'].lower()
    assert 'financeiro' not in text and 'recusado' not in text and 'equipe' in text


def test_mesmo_comprovante_com_outra_caixa_nao_conta_duas_vezes(world, freeze):
    _, rid = _falhou(world, freeze, 'c678d3case')
    admin, _ = admin_api('c678d3casea')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        common = {'payment_id': p['id'], 'reservation_id': rid, 'created_at': at(2, 8),
                  'amount_cents': 500, 'status': 'failed', 'reason': 'Legado'}
        first, second = insert(conn, 'refunds', common), insert(conn, 'refunds', common)
    assert admin.post(f"/admin/refund-obligations/legacy/{first['id']}/resolve", json=_body(rid, 500, 'RE_sondaX', due=1000)).status_code == 200
    response = admin.post(f"/admin/refund-obligations/legacy/{second['id']}/resolve", json=_body(rid, 500, 're_SONDAx', due=1000))
    assert response.status_code in (200, 409), response.text
    with tx() as conn:
        assert one(conn, "select sum(amount_cents) s from refunds where payment_id=%s and status='completed'", (p['id'],))['s'] == 500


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


def test_cancelamento_jogador_nao_expoe_informacoes_financeiras_internas(world, freeze):
    from test_card657_refund_policy import _bought
    api, rid = _bought(world, freeze, name='c678d2jogador')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        ob = insert(conn, 'refund_obligations', {'payment_id': p['id'], 'reservation_id': rid, 'amount_due_cents': 500})
        insert(conn, 'refunds', {'payment_id': p['id'], 'reservation_id': rid, 'obligation_id': ob['id'],
            'legacy_uncertain': False, 'amount_cents': 500, 'reason': 'Recusa', 'status': 'failed'})
    result = api.post(f'/reservations/{rid}/cancel', json={'reason': 'Imprevisto'})
    assert result.status_code == 409, result.text
    detail = result.json()['detail'].lower()
    assert 'análise' in detail and 'equipe' in detail
    assert 'financeiro' not in detail and 'recusado' not in detail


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


def test_resolucao_parcial_mantem_obrigacao_aberta_e_saldo_cobravel(world, freeze):
    from app.services import refund_obligations
    _, rid = _falhou(world, freeze, 'c678delta2_parcial')
    admin, _ = admin_api('c678delta2_parcial_admin')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        ob = insert(conn, 'refund_obligations', {'payment_id': p['id'], 'reservation_id': rid, 'amount_due_cents': 1000})
        failed = insert(conn, 'refunds', {'payment_id': p['id'], 'reservation_id': rid, 'obligation_id': ob['id'],
            'legacy_uncertain': False, 'amount_cents': 500, 'reason': 'Falhou', 'status': 'failed', 'created_at': at(2, 8)})
    response = admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=_body(rid, 500, 'parcial-delta2', due=1000))
    assert response.status_code == 200, response.text
    with tx() as conn:
        assert not one(conn, 'select 1 from refund_obligation_resolutions where obligation_id=%s', (ob['id'],))
        assert refund_obligations.chain_blocked(conn, rid, include_original=True)
        assert refund_obligations.for_new_attempt(conn, p, 500, obligation_id=ob['id'])['id'] == ob['id']


def test_irma_concluida_sem_vinculo_impede_contagem_duplicada(world, freeze):
    _, rid = _falhou(world, freeze, 'c678delta2_irma')
    admin, _ = admin_api('c678delta2_irma_admin')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        incident = insert(conn, 'service_incidents', {'reservation_id': rid, 'console_id': world['console']['id'],
            'kind': 'console_failure', 'description': 'Teste'})
        common = {'payment_id': p['id'], 'reservation_id': rid, 'incident_id': incident['id'],
                  'amount_cents': 500, 'created_at': at(2, 8)}
        failed = insert(conn, 'refunds', {**common, 'reason': 'Falhou', 'status': 'failed'})
        done = insert(conn, 'refunds', {**common, 'reason': 'Confirmado', 'status': 'completed', 'provider_refund_id': 'irma-confirmada'})
    response = admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=_body(rid, 500, 'outro-comprovante', incident['id']))
    assert response.status_code == 409, response.text
    with tx() as conn:
        assert one(conn, "select count(*) n from refunds where payment_id=%s and status='completed'", (p['id'],))['n'] == 1


@pytest.mark.parametrize('first_completed', [True, False])
@pytest.mark.parametrize('failed_amount', [300, 500])
def test_legado_sem_incidente_vincula_irma_sem_duplicar(world, freeze, first_completed, failed_amount):
    _, rid = _falhou(world, freeze, 'c678delta2_sem_incidente')
    admin, _ = admin_api('c678d2sem_admin')
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        common = {'payment_id': p['id'], 'reservation_id': rid, 'amount_cents': 500, 'created_at': at(2, 8)}
        failed = insert(conn, 'refunds', {**common, 'amount_cents': failed_amount, 'reason': 'Falhou', 'status': 'failed'})
        done = insert(conn, 'refunds', {**common, 'reason': 'Confirmado', 'status': 'completed', 'provider_refund_id': 'sem-incidente-confirmado'})
    for row in ((done, failed) if first_completed else (failed, done)):
        body = _body(rid, 500, 'sem-incidente-confirmado')
        if row['id'] == failed['id'] and failed_amount != 500:
            body['confirm_attempt_amount_difference'] = True
        response = admin.post(f"/admin/refund-obligations/legacy/{row['id']}/resolve", json=body)
        assert response.status_code == 200, response.text
    with tx() as conn:
        rows = conn.execute('select * from refunds where payment_id=%s', (p['id'],)).fetchall()
        assert len({str(r['obligation_id']) for r in rows}) == 1
        assert not any(r['legacy_uncertain'] for r in rows)
        assert sum(r['amount_cents'] for r in rows if r['status'] == 'completed') == 500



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


def test_reembolso_externo_parcial_preserva_saldo_e_bloqueio(world, freeze, monkeypatch):
    from app.services import refund_obligations, stripe_gateway
    from app.core import timeutil
    _, rid = _falhou(world, freeze, 'c678d2externo')
    admin, _ = admin_api('c678d2externoa')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        conn.execute("update payments set provider='stripe', provider_payment_id='pi_678delta', created_at=%s where id=%s",
                     (at(2, 8), payment['id']))
        insert(conn, 'refund_external_uncertainties', {'payment_id': payment['id'], 'detected_at': timeutil.now()})
    monkeypatch.setattr(stripe_gateway, 'confirm_external_refund', lambda *args: True)
    body = _body(rid, 500, 're_678parte', due=1000)
    body['provider_evidence_at'] = timeutil.now().isoformat()
    response = admin.post(f"/admin/payments/{payment['id']}/external-refund", json=body)
    assert response.status_code == 200, response.text
    with tx() as conn:
        obligation = one(conn, 'select * from refund_obligations where payment_id=%s', (payment['id'],))
        assert not one(conn, 'select 1 from refund_obligation_resolutions where obligation_id=%s', (obligation['id'],))
        assert refund_obligations.chain_blocked(conn, rid, include_original=True)
        assert refund_obligations.for_new_attempt(conn, payment, 500, obligation_id=obligation['id'])['id'] == obligation['id']
