"""Card 678: estorno pendente ou falho impede uso de reposição."""
import pytest

from app.core.db import insert, one, tx
from app.services import preparation
from conftest import at
from test_recuperacao import _falhou


@pytest.mark.parametrize('status', ['requested', 'processing', 'failed'])
def test_estorno_da_venda_original_bloqueia_antes_do_preparo(world, freeze, monkeypatch, status):
    api, original = _falhou(world, freeze, 'card678_' + status)
    response = api.post(f'/reservations/{original}/reschedule', json={})
    assert response.status_code == 200, response.text
    replacement = response.json()['reservation_id']
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        obligation = insert(conn, 'refund_obligations', {'payment_id': payment['id'], 'reservation_id': original,
            'amount_due_cents': 1})
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
                                 'obligation_id': obligation['id'], 'legacy_uncertain': False,
                                 'amount_cents': 1, 'reason': 'Teste de estorno', 'status': status})
        start = one(conn, 'select starts_at from reservations where id=%s', (replacement,))['starts_at']
    freeze(start)
    calls = []
    monkeypatch.setattr(preparation, 'ensure_now', lambda rid: calls.append(rid) or 'ready')
    joined = api.post(f'/reservations/{replacement}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 409, joined.text
    assert not calls


def test_legado_so_superadmin_resolve_com_comprovante_e_auditoria(world, freeze):
    from conftest import admin_api
    api, original = _falhou(world, freeze, 'card678_legado')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        refund = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'amount_cents': 500, 'reason': 'Legado', 'status': 'failed', 'created_at': at(2, 8)})
    body = {'reservation_id': original, 'amount_due_cents': 500, 'provider_amount_cents': 500,
            'provider_evidence_at': at(2, 8).isoformat(), 'provider_evidence': 'referencia-do-provedor',
            'reason': 'Comprovante conferido', 'confirm_no_active_reversal': True}
    admin, _ = admin_api('card678_admin', role='admin')
    assert admin.post(f"/admin/refund-obligations/legacy/{refund['id']}/resolve", json=body).status_code == 403
    superadmin, _ = admin_api('card678_super')
    assert superadmin.post(f"/admin/refund-obligations/legacy/{refund['id']}/resolve",
                           json={**body, 'confirm_no_active_reversal': False}).status_code == 422
    assert superadmin.post(f"/admin/refund-obligations/legacy/{refund['id']}/resolve",
                           json={**body, 'provider_amount_cents': 499}).status_code == 422
    with tx() as conn:
        pending = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'amount_cents': 1, 'reason': 'Pendente', 'status': 'requested'})
    assert superadmin.post(f"/admin/refund-obligations/legacy/{refund['id']}/resolve", json=body).status_code == 409
    with tx() as conn:
        conn.execute("update refunds set status='failed' where id=%s", (pending['id'],))
    resolved = superadmin.post(f"/admin/refund-obligations/legacy/{refund['id']}/resolve", json=body)
    assert resolved.status_code == 200, resolved.text
    with tx() as conn:
        assert one(conn, "select 1 from audit_logs where action='refund.legacy_resolved' and record_id=%s", (str(refund['id']),))
        assert one(conn, 'select 1 from refund_obligation_resolutions where payment_id=%s', (payment['id'],))


def test_unicidade_permite_parciais_confirmadas_e_impede_pendencias_simultaneas(world, freeze):
    from psycopg.errors import UniqueViolation
    _, original = _falhou(world, freeze, 'card678_parciais')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        incident = insert(conn, 'service_incidents', {'reservation_id': original, 'console_id': world['console']['id'],
            'kind': 'console_failure', 'description': 'Teste'})
        obligation = insert(conn, 'refund_obligations', {'payment_id': payment['id'], 'reservation_id': original,
            'incident_id': incident['id'], 'amount_due_cents': 1000})
        common = {'payment_id': payment['id'], 'reservation_id': original, 'obligation_id': obligation['id'],
                  'reason': 'Teste', 'amount_cents': 500}
        insert(conn, 'refunds', {**common, 'incident_id': incident['id'], 'status': 'completed', 'provider_refund_id': 'parte-1'})
        insert(conn, 'refunds', {**common, 'incident_id': None, 'status': 'completed', 'provider_refund_id': 'parte-2'})
        insert(conn, 'refunds', {**common, 'incident_id': None, 'status': 'requested'})
        with pytest.raises(UniqueViolation), conn.transaction():
            insert(conn, 'refunds', {**common, 'incident_id': None, 'status': 'processing'})


def test_entrada_da_reposicao_serializa_com_estorno_da_raiz(world, freeze, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import time
    from app.services import payments

    api, original = _falhou(world, freeze, 'card678_corrida')
    replacement = api.post(f'/reservations/{original}/reschedule', json={}).json()['reservation_id']
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        start = one(conn, 'select starts_at from reservations where id=%s', (replacement,))['starts_at']
    freeze(start)
    calls = []
    monkeypatch.setattr(preparation, 'ensure_now', lambda rid: calls.append(rid) or 'ready')
    begun = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with tx() as conn:
            payments._lock_payment_reservation(conn, payment['id'])
            insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
                                     'amount_cents': 1, 'reason': 'Teste de corrida', 'status': 'requested'})
            def join():
                begun.set()
                return api.post(f'/reservations/{replacement}/join', json={'input_device': 'gamepad'})
            future = pool.submit(join)
            assert begun.wait(5)
            deadline = time.monotonic() + 5
            waiting = None
            while time.monotonic() < deadline:
                conn.execute('select pg_stat_clear_snapshot()')
                waiting = one(conn, """select 1 from pg_stat_activity where pid<>pg_backend_pid()
                    and datname=current_database() and wait_event_type='Lock'
                    and query ilike '%reservations%for update%'""")
                if waiting:
                    break
                time.sleep(.02)
            assert waiting, 'A entrada não aguardou a trava financeira'
        result = future.result(timeout=10)
    assert result.status_code == 409
    assert not calls


def test_estorno_durante_reconexao_preserva_controle_anterior(world, freeze, monkeypatch):
    from app.core import security
    from app.services import sessions

    api, original = _falhou(world, freeze, 'card678_reconexao')
    replacement = api.post(f'/reservations/{original}/reschedule', json={}).json()['reservation_id']
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        start = one(conn, 'select starts_at from reservations where id=%s', (replacement,))['starts_at']
    freeze(start)
    first = api.post(f'/reservations/{replacement}/join', json={'input_device': 'gamepad'})
    assert first.status_code == 200, first.text
    token = first.json()['input_token']
    real = sessions.get_adapter
    def adapter(method):
        base = real(method)
        class DuringJoin:
            def __getattr__(self, name):
                return getattr(base, name)
            def start_stream(self, ref, sid):
                with tx() as conn:
                    insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
                        'amount_cents': 1, 'reason': 'Teste de corrida', 'status': 'requested'})
                return base.start_stream(ref, sid)
        return DuringJoin()
    monkeypatch.setattr(sessions, 'get_adapter', adapter)
    second = api.post(f'/reservations/{replacement}/join', json={'input_device': 'gamepad'})
    assert second.status_code == 409, second.text
    with tx() as conn:
        old = one(conn, 'select revoked_at from session_input_tokens where token_hash=%s', (security.sha256(token),))
        session = one(conn, 'select status from game_sessions where reservation_id=%s', (replacement,))
    assert old['revoked_at'] is None and session['status'] == 'active'


def test_contestacao_stripe_consultada_bloqueia_e_alerta(world, freeze, monkeypatch):
    from types import SimpleNamespace
    from app.services import stripe_gateway

    _, original = _falhou(world, freeze, 'card678_disputa')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        conn.execute("update payments set provider='stripe', provider_payment_id='pi_teste678' where id=%s", (payment['id'],))
    def request(self, method, path, **kwargs):
        if path == '/disputes/dp_teste678':
            return {'charge': 'ch_teste678'}
        assert path == '/charges/ch_teste678'
        return {'payment_intent': 'pi_teste678'}
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'request', request)
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'get_payment',
                        lambda self, value: SimpleNamespace(external_reference=str(payment['id'])))
    assert stripe_gateway._flag_dispute('dp_teste678') == 'processed'
    with tx() as conn:
        assert one(conn, 'select 1 from refund_external_uncertainties where payment_id=%s and cleared_at is null', (payment['id'],))
        assert one(conn, "select 1 from audit_logs where action='payment.stripe_divergence' and record_id=%s", (str(payment['id']),))


def test_admin_resolve_incidente_por_obrigacao_sem_incident_id(world, freeze):
    from conftest import admin_api
    from test_card657_refund_policy import _half_used_replacement

    _, original, replacement = _half_used_replacement(world, freeze)
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        incident = insert(conn, 'service_incidents', {'reservation_id': replacement,
            'console_id': world['console']['id'], 'kind': 'console_failure', 'description': 'Teste'})
        obligation = insert(conn, 'refund_obligations', {'payment_id': payment['id'],
            'reservation_id': replacement, 'incident_id': incident['id'], 'amount_due_cents': 1000})
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'obligation_id': obligation['id'], 'incident_id': None, 'legacy_uncertain': False,
            'amount_cents': 1000, 'reason': 'Incidente', 'status': 'completed', 'provider_refund_id': 'teste-admin'})
    admin, _ = admin_api('card678_incidente')
    result = admin.post(f"/admin/incidents/{incident['id']}/resolve",
                        json={'compensation': 'refund', 'compensation_notes': 'Falha confirmada', 'refund_cents': 1000})
    assert result.status_code == 200, result.text
    with tx() as conn:
        assert one(conn, 'select resolved_at from service_incidents where id=%s', (incident['id'],))['resolved_at']


def test_duas_confirmacoes_parciais_vinculadas_ao_mesmo_incidente(world, freeze):
    from app.services import payments

    _, original = _falhou(world, freeze, 'card678_duas_parciais')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        incident = insert(conn, 'service_incidents', {'reservation_id': original, 'console_id': world['console']['id'],
            'kind': 'console_failure', 'description': 'Teste'})
        first = payments._request_refund(conn, payment['id'], 200, 'Parcela um', None,
            incident_id=incident['id'], obligation_due_cents=500)
        conn.execute("update refunds set status='completed', provider_refund_id='primeira-confirmacao' where id=%s", (first['id'],))
        second = payments._request_refund(conn, payment['id'], 300, 'Parcela dois', None,
            incident_id=incident['id'], obligation_id=first['obligation_id'])
        assert second['incident_id'] is None and second['obligation_id'] == first['obligation_id']
        obligation = one(conn, 'select * from refund_obligations where id=%s', (first['obligation_id'],))
        assert obligation['amount_due_cents'] == 500 and obligation['incident_id'] == incident['id']


def test_estorno_manual_confirmado_abate_saldo_e_impede_duplicidade(world, freeze):
    from uuid import uuid4
    from conftest import admin_api

    _, original = _falhou(world, freeze, 'card678_manual_saldo')
    admin, _ = admin_api('card678_manual_admin')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        refund = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'amount_cents': 1000, 'reason': 'Teste legado', 'status': 'failed', 'created_at': at(2, 8)})
    body = {'reservation_id': original, 'amount_due_cents': 1000, 'provider_amount_cents': 1000,
            'provider_evidence_at': at(2, 8).isoformat(), 'provider_evidence': 'comprovante-teste-1000',
            'reason': 'Comprovante conferido', 'confirm_no_active_reversal': True}
    resolved = admin.post(f"/admin/refund-obligations/legacy/{refund['id']}/resolve", json=body)
    assert resolved.status_code == 200, resolved.text
    with tx() as conn:
        recorded = one(conn, 'select * from refunds where id=%s', (refund['id'],))
        assert recorded['status'] == 'completed' and recorded['provider_refund_id'] == body['provider_evidence']
    repeated = admin.post(f"/admin/payments/{payment['id']}/refund", json={
        'amount_cents': 1000, 'reason': 'Repetição de teste', 'intent_id': str(uuid4()),
        'obligation_id': str(recorded['obligation_id'])})
    assert repeated.status_code == 409
    too_much = admin.post(f"/admin/payments/{payment['id']}/refund", json={
        'amount_cents': payment['amount_cents'], 'reason': 'Valor sem descontar comprovante', 'intent_id': str(uuid4())})
    assert too_much.status_code >= 400


@pytest.mark.parametrize('ready', [False, True])
def test_reposicao_bloqueada_no_fim_vai_para_resolucao_nao_ausencia(world, freeze, ready):
    from app import worker

    api, original = _falhou(world, freeze, f'card678_prazo_{ready}')
    response = api.post(f'/reservations/{original}/reschedule', json={})
    assert response.status_code == 200, response.text
    replacement = response.json()['reservation_id']
    with tx() as conn:
        replacement_row = one(conn, 'select * from reservations where id=%s', (replacement,))
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
    if ready:
        freeze(replacement_row['starts_at'])
        worker.tick()
        worker.tick()
    with tx() as conn:
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'amount_cents': 1, 'reason': 'Teste de bloqueio', 'status': 'failed'})
    freeze(replacement_row['ends_at'])
    worker.tick()
    with tx() as conn:
        row = one(conn, 'select status from reservations where id=%s', (replacement,))
        session = one(conn, 'select end_reason from game_sessions where reservation_id=%s', (replacement,))
    assert row['status'] == 'needs_resolution'
    assert not session or session['end_reason'] != 'no_show'


def test_obrigacao_ja_coberta_nao_bloqueia_outro_estorno_legitimo(world, freeze):
    from uuid import uuid4
    from conftest import admin_api

    _, original = _falhou(world, freeze, 'card678_falha_coberta')
    admin, _ = admin_api('c678_coberta_adm')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        obligation = insert(conn, 'refund_obligations', {'payment_id': payment['id'],
            'reservation_id': original, 'amount_due_cents': 500})
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'obligation_id': obligation['id'], 'legacy_uncertain': False,
            'amount_cents': 500, 'reason': 'Recusado', 'status': 'failed'})
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'obligation_id': obligation['id'], 'legacy_uncertain': False,
            'amount_cents': 500, 'reason': 'Confirmado', 'status': 'completed', 'provider_refund_id': 'teste-coberto'})
    result = admin.post(f"/admin/payments/{payment['id']}/refund", json={
        'amount_cents': 100, 'reason': 'Outro reembolso válido', 'intent_id': str(uuid4())})
    assert result.status_code == 200, result.text


def test_superadmin_libera_incerteza_so_apos_conciliacao_sem_pendencia(world, freeze, monkeypatch):
    from conftest import admin_api
    from app.core import timeutil

    _, original = _falhou(world, freeze, 'card678_divergencia')
    superadmin, _ = admin_api('c678_diverge_adm')
    from app.services import stripe_gateway
    monkeypatch.setattr(stripe_gateway, 'confirm_no_active_reversal', lambda *args: True)
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        conn.execute("update payments set provider='stripe', provider_payment_id='pi_teste678' where id=%s", (payment['id'],))
        insert(conn, 'refund_external_uncertainties', {'payment_id': payment['id'], 'detected_at': timeutil.now()})
        pending = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'amount_cents': 100, 'reason': 'Teste', 'status': 'processing'})
    body = {'provider_refunded_cents': 0, 'provider_evidence': 'prov-ref-678',
            'provider_evidence_at': timeutil.now().isoformat(), 'reason': 'Dados conferidos',
            'confirm_no_active_reversal': True}
    url = f"/admin/refund-obligations/uncertainties/{payment['id']}/resolve"
    assert superadmin.post(url, json=body).status_code == 409
    with tx() as conn:
        conn.execute("update refunds set status='failed' where id=%s", (pending['id'],))
    monkeypatch.setattr(stripe_gateway, 'confirm_no_active_reversal', lambda *args: False)
    assert superadmin.post(url, json=body).status_code == 409
    with tx() as conn:
        assert one(conn, 'select cleared_at from refund_external_uncertainties where payment_id=%s', (payment['id'],))['cleared_at'] is None
    monkeypatch.setattr(stripe_gateway, 'confirm_no_active_reversal', lambda *args: True)
    result = superadmin.post(url, json=body)
    assert result.status_code == 200, result.text
    with tx() as conn:
        assert one(conn, 'select cleared_at from refund_external_uncertainties where payment_id=%s', (payment['id'],))['cleared_at']
        assert one(conn, "select 1 from audit_logs where action='refund.external_uncertainty_resolved' and table_name='payments' and record_id=%s", (str(payment['id']),))


def test_jogador_retenta_obrigacao_falha_sem_inventar_nova(world, freeze, monkeypatch):
    from app.core.errors import AppError
    from app.services.payment_providers import SimulatedProvider

    api, original = _falhou(world, freeze, 'card678_cliente_retry')
    real = SimulatedProvider.refund
    def reject(*args):
        raise AppError(502, 'mp_refund_error', 'Recusado em teste')
    monkeypatch.setattr(SimulatedProvider, 'refund', reject)
    first = api.post(f'/reservations/{original}/platform-refund')
    assert first.status_code == 200 and first.json()['status'] == 'failed'
    options = api.get(f'/reservations/{original}/recovery')
    assert options.status_code == 200 and options.json()['retry_obligation_id']
    monkeypatch.setattr(SimulatedProvider, 'refund', real)
    retry = api.post(f'/reservations/{original}/platform-refund',
                     json={'obligation_id': options.json()['retry_obligation_id']})
    assert retry.status_code == 200 and retry.json()['status'] == 'completed', retry.text
    with tx() as conn:
        assert one(conn, 'select count(distinct obligation_id) n from refunds where reservation_id=%s', (original,))['n'] == 1


def test_legado_integral_e_tentativa_falha_vinculam_sem_duplicar(world, freeze):
    from conftest import admin_api

    _, original = _falhou(world, freeze, 'card678_legado_integral')
    admin, _ = admin_api('c678_legacy_adm')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        incident = insert(conn, 'service_incidents', {'reservation_id': original,
            'console_id': world['console']['id'], 'kind': 'console_failure', 'description': 'Teste'})
        failed = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'incident_id': incident['id'], 'amount_cents': payment['amount_cents'],
            'reason': 'Tentativa anterior', 'status': 'failed', 'created_at': at(2, 8)})
        completed = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'incident_id': incident['id'], 'amount_cents': payment['amount_cents'],
            'reason': 'Tentativa confirmada', 'status': 'completed', 'provider_refund_id': 'legacy-678', 'created_at': at(2, 8)})
        conn.execute("update payments set status='refunded' where id=%s", (payment['id'],))
    body = {'reservation_id': original, 'incident_id': str(incident['id']), 'amount_due_cents': payment['amount_cents'],
            'provider_amount_cents': payment['amount_cents'], 'provider_evidence_at': at(2, 8).isoformat(),
            'provider_evidence': 'legacy-678', 'reason': 'Comprovante conferido', 'confirm_no_active_reversal': True}
    result = admin.post(f"/admin/refund-obligations/legacy/{failed['id']}/resolve", json=body)
    assert result.status_code == 200, result.text
    with tx() as conn:
        rows = conn.execute('select * from refunds where payment_id=%s order by status', (payment['id'],)).fetchall()
        assert len(rows) == 2 and rows[0]['obligation_id'] == rows[1]['obligation_id']
        assert sum(r['amount_cents'] for r in rows if r['status'] == 'completed') == payment['amount_cents']
        assert not any(r['legacy_uncertain'] for r in rows)
    resolved = admin.post(f"/admin/incidents/{incident['id']}/resolve", json={'compensation': 'refund', 'compensation_notes': 'Comprovante conferido'})
    assert resolved.status_code == 200 and resolved.json()['ok'], resolved.text


def test_resolucao_obrigacao_existente_registra_comprovante_sem_reenvio(world, freeze):
    from conftest import admin_api

    _, original = _falhou(world, freeze, 'card678_obrigacao_paga')
    admin, _ = admin_api('c678_obrig_adm')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        obligation = insert(conn, 'refund_obligations', {'payment_id': payment['id'], 'reservation_id': original,
            'amount_due_cents': 500})
        refund = insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
            'obligation_id': obligation['id'], 'legacy_uncertain': False, 'amount_cents': 500,
            'reason': 'Falha do provedor', 'status': 'failed', 'created_at': at(2, 8)})
    body = {'reservation_id': original, 'amount_due_cents': 500, 'provider_amount_cents': 500,
            'provider_evidence_at': at(2, 8).isoformat(), 'provider_evidence': 'resolucao-678',
            'reason': 'Comprovante conferido', 'confirm_no_active_reversal': True}
    result = admin.post(f"/admin/refund-obligations/legacy/{refund['id']}/resolve", json=body)
    assert result.status_code == 200, result.text
    with tx() as conn:
        row = one(conn, 'select * from refunds where id=%s', (refund['id'],))
        assert row['status'] == 'completed' and row['provider_refund_id'] == 'resolucao-678'


def test_cancelamento_vincula_retentativa_falha_sem_criar_outra_obrigacao(world, freeze, monkeypatch):
    from app.core.errors import AppError
    from app.services.payment_providers import SimulatedProvider
    from conftest import admin_api
    from test_card657_refund_policy import _bought, _quote, _cancel

    api, original = _bought(world, freeze, name='card678_cancelar')
    admin, _ = admin_api('card678_cancelar_admin')
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
    real = SimulatedProvider.refund
    def reject(*args): raise AppError(502, 'mp_refund_error', 'Recusado em teste')
    monkeypatch.setattr(SimulatedProvider, 'refund', reject)
    first = admin.post(f"/admin/payments/{payment['id']}/refund",
                       json={'amount_cents': payment['amount_cents'], 'reason': 'Teste de recusa'})
    assert first.status_code == 200 and first.json()['status'] == 'failed'
    quote = _quote(api, original)
    assert quote['retry_obligation_id'] == first.json()['obligation_id']
    monkeypatch.setattr(SimulatedProvider, 'refund', real)
    result = _cancel(api, original, expected_refund_cents=quote['refund_cents'], obligation_id=quote['retry_obligation_id'])
    assert result.status_code == 200, result.text
    with tx() as conn:
        rows = conn.execute('select status, obligation_id from refunds where payment_id=%s', (payment['id'],)).fetchall()
        assert {r['status'] for r in rows} == {'failed', 'completed'}
        assert len({str(r['obligation_id']) for r in rows}) == 1


def test_estorno_total_na_reposicao_agenda_encerramento_de_sessao_conectada(world, freeze):
    from app.services import payments
    from test_card657_refund_policy import _half_used_replacement

    api, original, replacement = _half_used_replacement(world, freeze)
    with tx() as conn:
        row = one(conn, 'select starts_at from reservations where id=%s', (replacement,))
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
    freeze(row['starts_at'])
    joined = api.post(f'/reservations/{replacement}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    with tx() as conn:
        payments.apply_status(conn, payment['id'], 'refunded', 'webhook')
    with tx() as conn:
        session = one(conn, 'select status, forced_end_at from game_sessions where reservation_id=%s', (replacement,))
    assert session['status'] == 'active' and session['forced_end_at'] is not None
