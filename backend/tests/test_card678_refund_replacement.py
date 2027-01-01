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
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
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
            'amount_cents': 500, 'reason': 'Legado', 'status': 'failed'})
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
