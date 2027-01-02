"""Regras puras de liberação do crédito de uma obrigação de estorno."""
import pytest

from app.services.refund_obligations import may_release


def test_falha_sem_cobertura_permanece_bloqueada():
    assert not may_release(100, [{'status': 'failed', 'amount_cents': 100}], False, False)


def test_confirmacoes_parciais_distintas_cobrem_valor_devido():
    attempts = [{'status': 'completed', 'amount_cents': 40, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 60, 'provider_refund_id': 'b'},
                {'status': 'failed', 'amount_cents': 100}]
    assert may_release(100, attempts, False, False)


@pytest.mark.parametrize('status', ['requested', 'processing', 'uncertain'])
def test_pendencia_ou_incerteza_prevalece_sobre_confirmacao_e_resolucao_manual(status):
    attempts = [{'status': 'completed', 'amount_cents': 100, 'provider_refund_id': 'a'},
                {'status': status, 'amount_cents': 1}]
    assert not may_release(100, attempts, True, False)


def test_confirmacao_duplicada_ou_sem_identificador_nao_soma():
    attempts = [{'status': 'completed', 'amount_cents': 60, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 60, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 50, 'provider_refund_id': None}]
    assert not may_release(100, attempts, False, False)


def test_reversao_ativa_prevalece_sobre_resolucao_manual():
    assert not may_release(100, [{'status': 'failed', 'amount_cents': 100}], True, True)


def test_estado_desconhecido_e_valor_devido_invalido_bloqueiam():
    assert not may_release(100, [{'status': 'misterio', 'amount_cents': 100}], True, False)
    assert not may_release(0, [], True, False)


def test_prova_duplicada_com_valores_divergentes_bloqueia():
    attempts = [{'status': 'completed', 'amount_cents': 100, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 101, 'provider_refund_id': 'a'}]
    assert not may_release(100, attempts, True, False)


def test_estado_de_reversao_ou_resolucao_nao_confirmado_bloqueia():
    attempts = [{'status': 'failed', 'amount_cents': 100}]
    assert not may_release(100, attempts, 'sim', False)
    assert not may_release(100, attempts, True, None)


def test_migration_preserves_retention_policy_and_classifies_entry_block():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / 'migrations'
    old = (root / '150_mel0049_session_gate.sql').read_text(encoding='utf-8')
    new = (root / '155_card678_obrigacoes.sql').read_text(encoding='utf-8')
    marker = 'create or replace function public.audit_retention_days('
    def definition(text):
        start = text.index(marker)
        end = text.index('\n$$;', start) + len('\n$$;')
        return text[start:end]
    added = "'reservation.rescheduled','reservation.replacement_entry_blocked',\n        'session.admin_terminated'"
    original = "'reservation.rescheduled','session.admin_terminated'"
    assert added in definition(new)
    assert definition(new).replace(added, original) == definition(old)
    assert 'reindex index public.audit_logs_retention_idx' in new


def test_nao_permite_nova_tentativa_em_obrigacao_manualmente_quitada(monkeypatch):
    from types import SimpleNamespace
    from app.core.errors import AppError
    from app.services.refund_obligations import for_new_attempt

    class Conn:
        def execute(self, query, args=None):
            if 'with recursive tree' in query:
                row = {'id': 'r'}
            elif 'from refund_obligations where id=' in query:
                row = {'id': 'ob', 'payment_id': 'p', 'reservation_id': 'r',
                       'incident_id': None, 'amount_due_cents': 1000}
            elif 'from refund_obligation_resolutions' in query:
                row = {'id': 'resolution'}
            elif 'sum(amount_cents)' in query:
                row = {'confirmed': 0, 'pending': False}
            else:
                row = None
            return SimpleNamespace(fetchone=lambda: row)
    with pytest.raises(AppError) as exc:
        for_new_attempt(Conn(), {'id': 'p', 'reservation_id': 'r'}, 1000, obligation_id='ob')
    assert exc.value.code == 'refund_obligation_in_progress'


def test_reconciliacao_nao_marca_estorno_em_transito_como_divergente(monkeypatch):
    from app.services import stripe_gateway
    monkeypatch.setattr(stripe_gateway, '_local', lambda _: {'provider': 'stripe', 'status': 'approved',
        'amount_cents': 5000, 'refunded_cents': 1000, 'pending_refund_cents': [500]})
    intent = {'id': 'pi_teste', 'status': 'succeeded', 'amount_received': 5000,
              'latest_charge': {'amount_refunded': 1500}}
    assert stripe_gateway._compare(intent, 'p') is None


def test_contestacao_ganha_nao_cria_incerteza_falsa(monkeypatch):
    from app.services import stripe_gateway
    alerts = []
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'request',
                        lambda self, method, path: {'status': 'won', 'charge': 'ch_teste'})
    monkeypatch.setattr(stripe_gateway, '_alert', lambda *args: alerts.append(args))
    assert stripe_gateway._flag_dispute('dp_teste') == 'ignored'
    assert not alerts


def test_verificacao_externa_exige_cobranca_sem_contestacao(monkeypatch):
    from app.services import stripe_gateway
    from app.config import settings
    intent = {'metadata': {'payment_id': 'p', 'origin': settings.api_public_url}, 'status': 'succeeded',
              'latest_charge': {'disputed': False, 'amount_refunded': 500}}
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'request', lambda *a, **k: intent)
    assert stripe_gateway.confirm_no_active_reversal('p', 'pi_123', 500)
    intent['latest_charge']['disputed'] = True
    assert not stripe_gateway.confirm_no_active_reversal('p', 'pi_123', 500)
    intent['latest_charge'].pop('disputed')
    assert not stripe_gateway.confirm_no_active_reversal('p', 'pi_123', 500)


def test_trava_cadeia_reserva_raiz_antes_da_reposicao():
    from types import SimpleNamespace
    from app.services.refund_obligations import lock_chain
    sqls = []
    rows = {'child': {'id': 'child', 'rescheduled_from': 'root'},
            'root': {'id': 'root', 'rescheduled_from': None}}
    class Conn:
        def execute(self, query, args=None):
            sqls.append((query, args))
            if query.startswith('select id, rescheduled_from'):
                row = rows[args[0]]
                return SimpleNamespace(fetchone=lambda: row)
            if query.startswith('select id from reservations'):
                return SimpleNamespace(fetchone=lambda: {'id': args[0]})
            if 'with recursive tree' in query:
                return SimpleNamespace(fetchall=lambda: [{'id': 'child'}, {'id': 'root'}])
            if 'select * from reservations' in query:
                return SimpleNamespace(fetchall=lambda: list(rows.values()))
            if 'select * from payments' in query:
                return SimpleNamespace(fetchall=lambda: [])
            raise AssertionError(query)
    lock_chain(Conn(), 'child')
    locks = [(query, args) for query, args in sqls if 'for update' in query]
    assert locks[0][1] == ('root',)


def test_retorno_mp_em_mediacao_preserva_estado_externo():
    from app.services.payment_providers import MP_STATUS
    assert MP_STATUS['in_mediation'] == 'pending'
    from app.services.payment_providers import ProviderPayment
    result = ProviderPayment('mp', 'pending', '', 'p', 5000, 'pix', raw_status='in_mediation')
    assert result.raw_status == 'in_mediation'


def test_cancelamento_nao_vincula_obrigacao_ambigua():
    from types import SimpleNamespace
    from app.services.refund_obligations import retry_for_cancellation
    class Conn:
        def __init__(self, rows): self.rows = rows
        def execute(self, query, args): return SimpleNamespace(fetchall=lambda: self.rows)
    assert retry_for_cancellation(Conn([{'id': 'one'}]), 'p', 'r', 500) == 'one'
    assert retry_for_cancellation(Conn([{'id': 'one'}, {'id': 'two'}]), 'p', 'r', 500) is None
    assert retry_for_cancellation(Conn([]), 'p', 'r', 500) is None


def test_rota_admin_tem_gateway_de_conciliacao_disponivel():
    from app.routers import admin
    from app.services import stripe_gateway
    assert admin.stripe_gateway is stripe_gateway
    assert callable(admin.stripe_gateway.confirm_no_active_reversal)


def test_stripe_aceita_refund_documentado_sem_livemode(monkeypatch):
    from app.services import stripe_gateway
    data = {'id': 're_678', 'status': 'succeeded', 'payment_intent': 'pi_678', 'amount': 500, 'currency': 'brl'}
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'request', lambda *args, **kwargs: data)
    monkeypatch.setattr(stripe_gateway, 'confirm_no_active_reversal', lambda *args: True)
    assert stripe_gateway.confirm_external_refund('p', 'pi_678', 're_678', 500, 500)


def test_confirmacao_financeira_aceita_id_numerico_nao_cpf():
    from app.routers.admin import RefundLegacyResolutionIn
    obj = RefundLegacyResolutionIn(reservation_id='00000000-0000-0000-0000-000000000001', amount_due_cents=500,
        provider_amount_cents=500, provider_evidence_at='2026-12-02T11:00:00Z', provider_evidence='12345678901',
        reason='Comprovante conferido', confirm_no_active_reversal=True)
    assert obj.provider_evidence == '12345678901'


def test_mp_confirma_reembolso_externo_individual_e_pagamento(monkeypatch):
    from types import SimpleNamespace
    from app.services import payment_providers
    provider = payment_providers.MercadoPagoProvider()
    monkeypatch.setattr(provider, '_headers', lambda: {})
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **k: SimpleNamespace(
        status_code=200, json=lambda: {'id': 12, 'payment_id': 34, 'amount': 5, 'status': 'approved'}))
    assert provider.confirm_external_refund('34', '12', 500)


def test_mp_resposta_nao_objeto_nao_confirma_reembolso(monkeypatch):
    from types import SimpleNamespace
    from app.services import payment_providers
    provider = payment_providers.MercadoPagoProvider()
    monkeypatch.setattr(provider, '_headers', lambda: {})
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: [1]))
    assert not provider.confirm_external_refund('34', '12', 500)


@pytest.mark.parametrize('change', [{'status': 'in_process'}, {'payment_id': 35},
                                    {'id': 13}, {'amount': 4.99}, {'amount': None}])
def test_mp_recusa_reembolso_externo_incompleto_ou_divergente(monkeypatch, change):
    from types import SimpleNamespace
    from app.services import payment_providers
    provider = payment_providers.MercadoPagoProvider()
    monkeypatch.setattr(provider, '_headers', lambda: {})
    data = {'id': 12, 'payment_id': 34, 'amount': 5, 'status': 'approved', **change}
    monkeypatch.setattr(payment_providers.httpx, 'get', lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: data))
    assert not provider.confirm_external_refund('34', '12', 500)


@pytest.mark.parametrize('change', [{'status': 'pending'}, {'payment_intent': 'pi_other'},
    {'livemode': True}, {'amount': 499}, {'currency': 'usd'}])
def test_stripe_recusa_reembolso_externo_incompleto_ou_divergente(monkeypatch, change):
    from app.services import stripe_gateway
    data = {'id': 're_678', 'livemode': False, 'status': 'succeeded', 'payment_intent': 'pi_678',
            'amount': 500, 'currency': 'brl', **change}
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'request', lambda *a, **k: data)
    monkeypatch.setattr(stripe_gateway, 'confirm_no_active_reversal', lambda *a: True)
    assert not stripe_gateway.confirm_external_refund('p', 'pi_678', 're_678', 500, 500)


def test_confirmacao_financeira_nao_aceita_cpf_como_comprovante():
    from app.routers.admin import RefundLegacyResolutionIn
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        RefundLegacyResolutionIn(reservation_id='00000000-0000-0000-0000-000000000001', amount_due_cents=500, provider_amount_cents=500, provider_evidence_at='2026-12-02T11:00:00Z', provider_evidence='123.456.789-09', reason='Comprovante conferido', confirm_no_active_reversal=True)


def test_alerta_financeiro_nao_incentiva_estorno_manual(monkeypatch):
    from types import SimpleNamespace
    from app.services import payments
    notices = []
    class Conn:
        def execute(self, sql, args=None):
            if sql.startswith('update reservations'): row = {'id': 'r'}
            elif 'select p.provider' in sql: row = None
            else: row = None
            return SimpleNamespace(fetchone=lambda: row)
    monkeypatch.setattr(payments.scheduling, 'recompute_queue', lambda *args: None)
    monkeypatch.setattr(payments.notifications, 'notify', lambda *args, **kw: None)
    monkeypatch.setattr(payments, '_has_retrying_refund', lambda *args: False)
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda conn, kind, payload, **kw: notices.append(payload))
    payments.resolve_pending_refund_reservation(Conn(), {'id': 'r', 'console_id': 'c', 'user_id': 'u', 'code': 'R'})
    assert notices and 'estorne manualmente' not in notices[0]['detalhe'].lower()
    assert 'verifique' in notices[0]['detalhe'].lower()


def test_alerta_com_sessao_conectada_orienta_conciliacao_sem_derrubar(monkeypatch):
    from types import SimpleNamespace
    from app.services import payments
    notices = []
    class Conn:
        def execute(self, sql, args=None):
            if 'from game_sessions' in sql:
                row = {'first_connected_at': 'connected'}
            elif 'select p.provider' in sql:
                row = {'provider': 'mercadopago'}
            else:
                row = None
            return SimpleNamespace(fetchone=lambda: row)
    monkeypatch.setattr(payments, '_has_retrying_refund', lambda *args: False)
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda conn, kind, payload, **kw: notices.append(payload))
    monkeypatch.setattr(payments, 'resolve_pending_refund_reservation', lambda *args: pytest.fail('sessão conectada deve continuar'))
    payments._resolve_held_reservation(Conn(), {'id': 'r', 'console_id': 'c', 'code': 'R'})
    detalhe = notices[0]['detalhe'].lower()
    assert 'sessão continua' in detalhe and 'verifique todos os movimentos' in detalhe
    assert 'não envie outro reembolso' in detalhe and 'estorne manualmente' not in detalhe


def test_consulta_stripe_permita_cobranca_contestada_quando_todas_ganhas(monkeypatch):
    from app.config import settings
    from app.services import stripe_gateway
    def request(self, method, path, **kwargs):
        if path.startswith('/payment_intents/'):
            return {'status': 'succeeded', 'metadata': {'payment_id': 'p', 'origin': settings.api_public_url},
                    'latest_charge': {'id': 'ch_678', 'disputed': True, 'amount_refunded': 500}}
        assert path == '/disputes'
        return {'data': [{'id': 'du_678', 'charge': 'ch_678', 'status': 'won'}], 'has_more': False}
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'request', request)
    assert stripe_gateway.confirm_no_active_reversal('p', 'pi_678', 500)


@pytest.mark.parametrize('rows,has_more', [([], False), ([{'charge': 'ch_678', 'status': 'lost'}], False),
    ([{'charge': 'ch_678', 'status': 'under_review'}], False), ([{'charge': 'ch_678', 'status': 'won'}], True),
    ([{'charge': 'ch_outro', 'status': 'won'}], False)])
def test_consulta_stripe_contestacao_incompleta_ou_nao_ganha_bloqueia(monkeypatch, rows, has_more):
    from app.config import settings
    from app.services import stripe_gateway
    def request(self, method, path, **kwargs):
        if path.startswith('/payment_intents/'):
            return {'status': 'succeeded', 'metadata': {'payment_id': 'p', 'origin': settings.api_public_url},
                    'latest_charge': {'id': 'ch_678', 'disputed': True, 'amount_refunded': 500}}
        return {'data': rows, 'has_more': has_more}
    monkeypatch.setattr(stripe_gateway.StripeProvider, 'request', request)
    assert not stripe_gateway.confirm_no_active_reversal('p', 'pi_678', 500)
