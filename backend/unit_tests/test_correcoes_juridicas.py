"""Testes unitários das correções jurídicas e operacionais (sem banco externo)."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, Response

from app.core import timeutil
from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import admin, me, play
from app.services import ai_assist, ai_chat, auth, legal, owner_payouts, owner_settlements, owners, payments, refund_policy, spectator_authority
from app.services.settings_store import DEFAULTS

ROOT = Path(__file__).resolve().parents[1]


def _principal(user_id=None, roles=('client',)):
    return Principal(
        user_id=str(user_id or uuid4()),
        session_id=str(uuid4()),
        username='usuario_teste',
        full_name='Usuario Teste',
        email='usuario@exemplo.com',
        status='active',
        email_verified=True,
        roles=set(roles),
        mfa_enabled='superadmin' in roles,
        mfa_verified='superadmin' in roles,
    )


def _facts(now, cents, starts_at):
    return refund_policy.Facts({'id': uuid4(), 'amount_cents': cents}, cents,
                               now - timedelta(days=30), starts_at, False)


def test_migration_113_has_five_unpublished_drafts_without_pii_or_minuta():
    sql = (ROOT / 'migrations' / '113_documentos_juridicos_revisados.sql').read_text(encoding='utf-8')
    assert 'add column if not exists adult_confirmed_at timestamptz' in sql
    assert 'add column if not exists request_kind text not null default' in sql
    for kind, version in (
        ('terms', '2.0-revisao-juridica'),
        ('privacy', '2.0-revisao-juridica'),
        ('cancellation', '2.0-revisao-juridica'),
        ('cancellation', 'MEL-0015-v2'),
        ('owner_terms', '2.2-revisao-juridica'),
    ):
        assert f"'{kind}'" in sql and f"'{version}'" in sql
    assert 'is_current, requires_legal_review, published_at' in sql
    assert 'is_current = true' not in sql.lower()
    assert 'MINUTA' not in sql
    assert 'nao-responda@' not in sql.lower()
    for placeholder in ('{empresa}', '{empresa_documento}', '{empresa_endereco}', '{email_suporte}',
                        '{email_privacidade}', '{encarregado_lgpd}', '{parcela_proprietario}',
                        '{parcela_plataforma}', '{antecedencia_reembolso}', '{prazo_repasse_operacional}'):
        assert placeholder in sql
    # Sem percentuais fixos no texto dos Termos do Proprietário
    owner_section = sql.split('$owner_v22$')[1]
    assert '30%' not in owner_section and '70%' not in owner_section


def test_supplier_and_email_validation():
    assert legal.validate_monitored_email('nao-responda@timedefora.com.br') is not None
    assert legal.validate_monitored_email('noreply@timedefora.com.br') is not None
    assert legal.validate_monitored_email('no-reply@timedefora.com.br') is not None
    assert legal.validate_monitored_email('invalido') is not None
    assert legal.validate_monitored_email('suporte@timedefora.com.br') is None
    assert legal.validate_monitored_email('') is None

    assert legal.document_kind('123.456.789-01') == 'CPF'
    assert legal.document_kind('12.345.678/0001-90') == 'CNPJ'
    assert legal.document_kind('000.000.000-00') is None
    assert legal.document_kind('12345') is None
    assert legal.validate_company_document('12345') is not None
    assert legal.validate_company_document('12.345.678/0001-90') is None

    incomplete = legal.supplier_readiness(DEFAULTS)
    assert incomplete['ready'] is False
    assert set(incomplete['missing']) == {'company_legal_name', 'company_document', 'company_address', 'support_email'}

    complete = legal.supplier_readiness({
        **DEFAULTS,
        'company_legal_name': 'Empresa Exemplo Ltda.',
        'company_document': '12.345.678/0001-90',
        'company_address': 'Rua Exemplo, 100, Fortaleza/CE',
        'support_email': 'suporte@exemplo.com.br',
    })
    assert complete == {'ready': True, 'missing': []}


def test_admin_put_setting_rejects_noreply_and_invalid_document(monkeypatch):
    sup = _principal(roles=('superadmin',))
    for key in ('support_email', 'privacy_email'):
        with pytest.raises(AppError) as exc:
            admin.put_setting(key, admin.SettingIn(value='nao-responda@timedefora.com.br', reason='teste'), sup)
        assert exc.value.status == 422
    with pytest.raises(AppError) as exc:
        admin.put_setting('company_document', admin.SettingIn(value='12345', reason='teste'), sup)
    assert exc.value.status == 422
    with pytest.raises(AppError) as exc:
        admin.put_setting('company_address', admin.SettingIn(value='CE', reason='teste'), sup)
    assert exc.value.status == 422


def test_dynamic_variables_and_historical_acceptance_snapshot(monkeypatch):
    st = {
        **DEFAULTS,
        'company_legal_name': 'Fornecedor A Ltda.',
        'company_document': '12.345.678/0001-90',
        'company_address': 'Rua A, 10, Fortaleza/CE',
        'support_email': 'atendimento@exemplo.com.br',
        'privacy_email': 'privacidade@exemplo.com.br',
        'dpo_contact': 'Encarregado A',
        'owner_share_bps': 2500,
        'cancel_full_refund_min_minutes_before': 120,
    }
    monkeypatch.setattr(legal, 'get_settings', lambda conn: st)
    doc = {
        'id': uuid4(),
        'version': '2.0-revisao-juridica',
        'title': 'Termos de Uso',
        'body': 'Operado por {empresa}{empresa_documento}{empresa_endereco}. Contato: {email_suporte}. Privacidade: {email_privacidade}. Repasse: {parcela_proprietario}/{parcela_plataforma}.',
    }
    snap = legal.snapshot_details(None, doc)
    assert 'Fornecedor A Ltda., inscrita no CNPJ 12.345.678/0001-90, com sede em Rua A, 10, Fortaleza/CE' in snap['body']
    assert 'atendimento@exemplo.com.br' in snap['body']
    assert 'privacidade@exemplo.com.br' in snap['body']
    assert '25%/75%' in snap['body']
    assert len(snap['text_hash']) == 64

    # Alterar parâmetros atualiza texto vigente sem alterar o snapshot histórico aceito.
    st['support_email'] = 'novo-suporte@exemplo.com.br'
    st['company_document'] = '123.456.789-01'
    st['owner_share_bps'] = 4000
    live = legal.render(None, doc['body'])
    # Card 530: o CPF não é publicado e, sem CNPJ, o sufixo "Ltda" sai do nome.
    assert 'Operado por Fornecedor A, com endereço em Rua A, 10, Fortaleza/CE' in live
    assert 'CPF' not in live
    assert st['company_document'] not in live
    assert 'com sede em' not in live
    assert 'novo-suporte@exemplo.com.br' in live
    assert '40%/60%' in live
    assert 'atendimento@exemplo.com.br' in snap['body']
    assert '25%/75%' in snap['body']


def test_checkout_connection_policy_switches_to_revised_version(monkeypatch):
    st = {
        **DEFAULTS,
        'checkout_connection_consent_enabled': True,
        'checkout_connection_policy_version': 'MEL-0015-v2',
        'company_legal_name': 'Operadora Exemplo Ltda.',
        'company_document': '12.345.678/0001-90',
        'company_address': 'Rua Exemplo, 100, Fortaleza/CE',
        'support_email': 'suporte@exemplo.com.br',
        'min_download_mbps': 60,
    }
    queried_versions = []

    def fake_one(conn, sql, params=()):
        queried_versions.append(params[0])
        return {
            'id': 'policy-v2',
            'version': params[0],
            'title': 'Requisitos de Conexão e Pagamento',
            'body': 'Operadora {empresa}, contato {email_suporte}, {min_download_mbps} Mbps, {antecedencia_reembolso} min.',
            'requires_legal_review': False,
        }

    monkeypatch.setattr(legal, 'get_settings', lambda conn: st)
    monkeypatch.setattr(legal, 'one', fake_one)
    policy = legal.checkout_connection_policy(None)
    assert queried_versions == ['MEL-0015-v2']
    assert policy['version'].startswith('MEL-0015-v2:')
    assert 'Operadora Exemplo Ltda.' in policy['body']
    assert 'suporte@exemplo.com.br' in policy['body']
    assert '60 Mbps' in policy['body']
    assert '120 min' in policy['body']

    # Defesa em profundidade: bloqueia MEL-0015-v2 se requires_legal_review=True ou fornecedor incompleto
    monkeypatch.setattr(legal, 'one', lambda conn, sql, params=(): {
        'id': 'policy-v2', 'version': 'MEL-0015-v2', 'title': 'Requisitos', 'body': 'Texto ok',
        'requires_legal_review': True,
    })
    with pytest.raises(AppError) as exc_rev:
        legal.checkout_connection_policy(None)
    assert exc_rev.value.status == 409

    monkeypatch.setattr(legal, 'one', fake_one)
    monkeypatch.setattr(legal, 'get_settings', lambda conn: {**st, 'company_document': ''})
    with pytest.raises(AppError) as exc_sup:
        legal.checkout_connection_policy(None)
    assert exc_sup.value.status == 409


@pytest.mark.parametrize('res_status', ['confirmed', 'active', 'completed', 'no_show'])
def test_cancel_never_auto_denies_short_notice_or_started_session(monkeypatch, res_status):
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    uid = uuid4()
    rid = uuid4()
    inserted = []
    audited = []
    refreshed = []
    reservation = {
        'id': rid,
        'user_id': uid,
        'console_id': uuid4(),
        'code': 'RES-001',
        'status': res_status,
        'starts_at': now - timedelta(minutes=10),  # card 657: depois do início nada é automático
    }

    def fake_one(conn, sql, params=()):
        if 'from reservations' in sql:
            return reservation
        if 'from payments' in sql:
            return {'id': uuid4(), 'amount_cents': 3000, 'status': 'approved'}
        if 'from cancellation_requests' in sql:
            return None
        return None

    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'one', fake_one)
    monkeypatch.setattr(play, 'get_settings', lambda conn: {**DEFAULTS, 'cancel_full_refund_min_minutes_before': 120})
    monkeypatch.setattr(play, 'insert', lambda conn, table, data: inserted.append((table, data)) or data)
    monkeypatch.setattr(play, 'audit_event', lambda *a, **k: audited.append((a, k)))
    monkeypatch.setattr(play.owner_settlements, 'refresh', lambda conn, r_id: refreshed.append(r_id))
    monkeypatch.setattr(play.refund_policy, 'load', lambda conn, r: _facts(now, 3000, r['starts_at']))
    monkeypatch.setattr(timeutil, 'now', lambda: now)

    # Arrependimento (art. 49 CDC) aceita motivo vazio (sem exigência de justificativa)
    out = play.cancel(rid, play.CancelIn(reason='', request_kind='withdrawal'), BackgroundTasks(), _principal(uid))
    assert out['status'] == 'requested'
    assert out['request_kind'] == 'withdrawal'
    assert len(inserted) == 1
    assert inserted[0][0] == 'cancellation_requests'
    assert inserted[0][1]['request_kind'] == 'withdrawal'
    assert 'art. 49' in inserted[0][1]['reason']
    assert refreshed == [rid]


def test_cancel_voluntary_still_requires_reason():
    with pytest.raises(AppError) as exc:
        play.cancel(uuid4(), play.CancelIn(reason='ab', request_kind='cancellation'), BackgroundTasks(), _principal())
    assert exc.value.status == 422
    assert 'reason' in exc.value.extra['fields']


def test_adult_eligibility_enforced_across_auth_google_booking_and_owner(monkeypatch):
    # 1. Cadastro por senha recusa sem confirm_adult=True
    with pytest.raises(AppError) as exc:
        auth.register({
            'full_name': 'Pessoa Teste',
            'username': 'pessoateste',
            'email': 'pessoa@exemplo.com',
            'password': 'SenhaForte2026!',
            'password_confirm': 'SenhaForte2026!',
            'accept_terms': True,
            'accept_privacy': True,
            'confirm_adult': False,
        }, '127.0.0.1', 'pytest')
    assert exc.value.status == 422
    assert 'confirm_adult' in exc.value.extra['fields']

    # 2. Aceite Google recusa sem confirm_adult=True
    with pytest.raises(AppError) as exc:
        me.accept_terms(me.AcceptTermsIn(accept_terms=True, accept_privacy=True, confirm_adult=False),
                        SimpleNamespace(headers={}, client=None), _principal())
    assert exc.value.status == 422
    assert 'confirm_adult' in exc.value.extra['fields']

    # 3. Confirmação dedicada recusa False
    with pytest.raises(AppError) as exc:
        me.confirm_adult(me.ConfirmAdultIn(confirm_adult=False), _principal())
    assert exc.value.status == 422

    # 4. Reserva bloqueada se adult_confirmed for False
    monkeypatch.setattr(play.security, 'rate_limit', lambda *a, **k: None)
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'one', lambda *a: {'booking_blocked_at': None})
    monkeypatch.setattr(play.legal, 'terms_pending', lambda *a: False)
    monkeypatch.setattr(play.legal, 'adult_confirmed', lambda *a: False)
    with pytest.raises(AppError) as exc:
        play.create_reservation(
            play.ReservationIn(game_id=uuid4(), minutes=10, mode='queue', accept_policy=True),
            SimpleNamespace(headers={}, client=None),
            BackgroundTasks(),
            _principal(),
        )
    assert exc.value.status == 403
    assert exc.value.code == 'adult_confirmation_required'

    # 5. Adesão de proprietário bloqueada se adult_confirmed_at for None
    monkeypatch.setattr(owners.owner_terms, 'lock', lambda *a, **k: None)
    monkeypatch.setattr(owners, 'one', lambda *a: {'password_hash': 'h', 'full_name': 'X', 'username': 'x', 'email': 'x@e.com', 'adult_confirmed_at': None})
    with pytest.raises(AppError) as exc:
        owners._accept_terms(object(), _principal(), uuid4(), [0], 'pw', '127.0.0.1', 'hash', renewal=False)
    assert exc.value.status == 403
    assert exc.value.code == 'adult_confirmation_required'


def test_spectator_mode_defaults_disabled_and_blocks_preference_endpoints(monkeypatch):
    assert DEFAULTS['spectator_mode_enabled'] is False

    fake_conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchall=lambda: []))
    assert spectator_authority.settings(fake_conn)['spectator_mode_enabled'] is False

    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'one', lambda *a: {'user_id': 'owner'})
    monkeypatch.setattr(play.settings_store, 'get_settings', lambda conn: {'spectator_mode_enabled': False})
    with pytest.raises(AppError) as exc_get:
        play.spectator_preference_info(uuid4(), Response(), _principal('owner'))
    assert exc_get.value.status == 403 and exc_get.value.code == 'spectator_unavailable'

    with pytest.raises(AppError) as exc_put:
        play.spectator_preference(uuid4(), play.SpectatorPreferenceIn(allowed=True), Response(), BackgroundTasks(), _principal('owner'))
    assert exc_put.value.status == 403 and exc_put.value.code == 'spectator_unavailable'


def test_ai_guide_and_assist_use_dynamic_settings_and_block_attachments_by_default(monkeypatch):
    assert DEFAULTS['ai_send_ticket_attachments_enabled'] is False

    custom = {**DEFAULTS, 'owner_share_bps': 2500, 'cancel_full_refund_min_minutes_before': 90, 'card_payments_enabled': False}
    text = ai_chat.guide(custom)
    assert '25%' in text and '30%' not in text
    assert '90 minutos' in text
    assert 'art. 49 do CDC' in text
    assert 'maiores de 18 anos' in text
    assert 'repasse processado manualmente' in text
    assert 'não há autorização comercial da sony' in text.lower()
    assert 'somente Pix' in text

    # draft_ticket_reply não envia imagens quando ai_send_ticket_attachments_enabled=False e usa settings dinâmicos
    monkeypatch.setattr(ai_assist, 'get_settings', lambda conn: {**custom, 'ai_ticket_draft_enabled': True, 'ai_send_ticket_attachments_enabled': False})
    monkeypatch.setattr(ai_assist, '_cfg', lambda conn: {'provider': 'openai', 'model': 'gpt-test', 'enabled': True, 'api_key_enc': 'enc'})
    monkeypatch.setattr(ai_assist, 'one', lambda *a: {'id': uuid4(), 'category': 'geral', 'subject': 'Teste'})
    monkeypatch.setattr(ai_assist, '_ticket_text', lambda conn, t: '<chamado>oi</chamado>')
    monkeypatch.setattr(ai_assist, '_ticket_images', lambda conn, tid: pytest.fail('não deve ler anexos quando desligado'))
    monkeypatch.setattr(ai_chat, 'get_settings', lambda conn: custom)

    job = ai_assist.draft_ticket_reply(None, uuid4(), uuid4())
    assert isinstance(job['content'], str)
    assert '25%' in job['system'] and '30%' not in job['system']
    # Item 3 & 9: sem promessa falsa de confirmação/reembolso de fila e explicação fiel do teste de conexão direta
    assert 'pedimos confirmação' not in text.lower()
    assert 'conexão direta antes do pagamento' in text.lower()
    assert DEFAULTS['payout_delay_days'] == 7
    assert 'prazo vigente contado da aprovação do pagamento' in DEFAULTS['owner_payout_sla_text']
    assert 'pelo menos 24 horas após o encerramento da sessão' in DEFAULTS['owner_payout_sla_text']
    assert 'Pix manual' in DEFAULTS['owner_payout_sla_text']


def test_pre_migration_113_compatibility(monkeypatch):
    # adult_confirmed retorna True quando a coluna da migração 113 ainda não existe (sem 500)
    conn_missing = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: {'has_col': False, 'confirmed': False}))
    assert legal.adult_confirmed(conn_missing, str(uuid4())) is True

    conn_unconfirmed = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: {'has_col': True, 'confirmed': False}))
    assert legal.adult_confirmed(conn_unconfirmed, str(uuid4())) is False

    # POST /me/confirm-adult não dá erro 500 se migração 113 ainda não foi aplicada (audita e responde ok)
    executed = []
    audited = []
    monkeypatch.setattr(me, 'tx', lambda *a, **k: nullcontext(SimpleNamespace(execute=lambda *a: executed.append(a))))
    monkeypatch.setattr(me.legal, 'has_column', lambda conn, table, col: False)
    monkeypatch.setattr(me, 'audit_event', lambda *a, **k: audited.append((a, k)))
    assert me.confirm_adult(me.ConfirmAdultIn(confirm_adult=True), _principal()) == {'ok': True, 'adult_confirmed': True}
    assert executed == []
    assert len(audited) == 1

    # play.cancel omite request_kind se a coluna ainda não existe no banco
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    uid, rid = uuid4(), uuid4()
    inserted = []
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play.legal, 'has_column', lambda conn, table, col: False)
    monkeypatch.setattr(play, 'one', lambda conn, sql, params=(): (
        {'id': rid, 'user_id': uid, 'console_id': uuid4(), 'code': 'RES-X', 'status': 'completed', 'starts_at': now}
        if 'from reservations' in sql else (
            {'id': uuid4(), 'amount_cents': 1000, 'status': 'approved'} if 'from payments' in sql else None
        )
    ))
    monkeypatch.setattr(play, 'get_settings', lambda conn: DEFAULTS)
    monkeypatch.setattr(play, 'insert', lambda conn, table, data: inserted.append(data) or data)
    monkeypatch.setattr(play, 'audit_event', lambda *a, **k: None)
    monkeypatch.setattr(play.owner_settlements, 'refresh', lambda *a: None)
    monkeypatch.setattr(play.refund_policy, 'load', lambda conn, r: _facts(now, 1000, r['starts_at']))
    monkeypatch.setattr(timeutil, 'now', lambda: now)
    out = play.cancel(rid, play.CancelIn(reason='', request_kind='withdrawal'), BackgroundTasks(), _principal(uid))
    assert out['status'] == 'requested'
    assert 'request_kind' not in inserted[0]


def test_settlement_held_while_cancel_or_approved_refund_pending(monkeypatch):
    # Cobre: (a) pedido requested retém repasse; (b) pedido approved com estorno requested/processing continua retendo;
    # (c) consulta exige vínculo com cancellation_requests (preservando BUG-287 quando não há pedido).
    for scenario in ('requested_cancel', 'approved_with_pending_refund'):
        writes = []
        reconciled = []
        executed_sql = []

        def fake_one(conn, query, args):
            if 'from reservations' in query:
                return dict(id='r', owner_user_id='o', owner_share_bps=3000, total_cents=2000)
            if 'from game_sessions' in query:
                return dict(id='s', ended_at=True, end_reason='time_up')
            if 'from owner_settlements' in query and not query.lstrip().startswith('insert'):
                return dict(id='st', status='eligible', owner_cents=600)
            if 'sum(' in query and 'refunds' in query:
                return dict(refunded_cents=0)
            if 'from payments' in query:
                return {'?column?': 1}
            if query.lstrip().startswith('insert'):
                writes.append(args)
                return dict(id='st')
            raise AssertionError(query)

        def fake_execute(query, args=()):
            executed_sql.append(query)
            if 'from cancellation_requests' in query:
                if scenario == 'approved_with_pending_refund':
                    assert "cr.status='approved'" in query
                    assert "rf.cancellation_request_id=cr.id" in query
                    assert "rf.status='completed'" in query
                return SimpleNamespace(fetchall=lambda: [{'?column?': 1}])
            return SimpleNamespace(fetchall=lambda: [])

        monkeypatch.setattr(owner_settlements, 'one', fake_one)
        monkeypatch.setattr(owner_settlements, 'all_', lambda *a: [])
        monkeypatch.setattr(owner_settlements, 'audit_event', lambda *a, **k: None)
        monkeypatch.setattr(owner_payouts, 'cancel_stale', lambda conn, **kw: reconciled.append(kw))
        owner_settlements.refresh(SimpleNamespace(execute=fake_execute), 'r')
        assert writes[-1][-2:] == ('held', None)
        assert reconciled == [{'settlement_id': 'st'}]
        assert any('from cancellation_requests' in q for q in executed_sql)


def test_failed_refund_recalculates_owner_settlement(monkeypatch):
    # 1. _hold_reversed_refund quando marca failed recalcula owner_settlements antes de auditar
    events = []

    class FakeConn:
        def execute(self, query, args=()):
            if 'update refunds' in query:
                events.append(('refund_updated', args[0]))
                return SimpleNamespace(fetchone=lambda: {'id': 'rf-1'})
            return SimpleNamespace(fetchone=lambda: None)

    monkeypatch.setattr(payments.owner_settlements, 'refresh', lambda conn, rid, **kw: events.append(('refresh', rid)))
    monkeypatch.setattr(payments, 'audit_event', lambda conn, action, *a, **k: events.append(('audit', action)))
    payments._hold_reversed_refund(
        FakeConn(),
        {'id': 'p-1', 'reservation_id': 'r-1', 'status': 'rejected'},
        {'id': 'rf-1', 'status': 'requested'},
    )
    assert events == [('refund_updated', 'failed'), ('refresh', 'r-1'), ('audit', 'refund.payment_reversed')]

    # 2. _dispatch_refund em mp_refund_error marca failed e recalcula owner_settlements
    monkeypatch.setattr(payments.forced_end, 'sync', lambda *a, **k: None)   # banco simulado: sem sessões
    events.clear()
    rf_row = {'id': 'rf-2', 'payment_id': 'p-2', 'amount_cents': 1000, 'status': 'processing', 'attempt_until': 't1'}
    pay_row = {'id': 'p-2', 'reservation_id': 'r-2', 'status': 'approved', 'provider': 'mercadopago', 'provider_payment_id': 'mp-1'}

    class DispatchConn:
        status = 'requested'

        def execute(self, query, args=()):
            if 'select payment_id from refunds' in query:
                return SimpleNamespace(fetchone=lambda: {'payment_id': 'p-2'})
            if 'select * from payments' in query:
                return SimpleNamespace(fetchone=lambda: pay_row)
            if 'select * from refunds' in query:
                return SimpleNamespace(fetchone=lambda: {'id': 'rf-2', 'status': self.status, 'attempt_until': 't1'})
            if "update refunds set status='processing'" in query:
                DispatchConn.status = 'processing'
                return SimpleNamespace(fetchone=lambda: rf_row)
            if 'update refunds set status=%s' in query:
                DispatchConn.status = args[0]
                events.append(('refund_updated', args[0]))
                return SimpleNamespace(fetchone=lambda: {'id': 'rf-2'})
            return SimpleNamespace(fetchone=lambda: None)

    monkeypatch.setattr(payments, 'tx', lambda: nullcontext(DispatchConn()))
    monkeypatch.setattr(payments.maintenance, 'lock', lambda *a, **kw: None)
    monkeypatch.setattr(payments, '_lock_payment_reservation', lambda conn, pid: events.append(('lock_res', pid)) or {'id': 'r-2', 'status': 'confirmed'})
    from app.services.payment_config import EffectivePaymentConfig
    monkeypatch.setattr(payments, 'get_effective_mp_config', lambda conn: EffectivePaymentConfig('test', 'tok', '', 'env', 'nenhuma'))
    monkeypatch.setattr(
        payments,
        'get_provider',
        lambda *a: SimpleNamespace(refund=lambda *a: (_ for _ in ()).throw(AppError(502, 'mp_refund_error', 'Recusado'))),
    )
    assert payments._dispatch_refund('rf-2') is False
    assert ('refund_updated', 'failed') in events
    assert ('refresh', 'r-2') in events
    assert events.index(('refund_updated', 'failed')) < events.index(('refresh', 'r-2'))


def test_admin_decide_ends_active_session_on_approve_and_refreshes_settlement(monkeypatch):
    crid, rid, uid, cid, sid, pid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    ended, refunded, refreshed = [], [], []

    def fake_one(conn, sql, params=()):
        if 'from cancellation_requests' in sql:
            return {'id': crid, 'reservation_id': rid, 'user_id': uid, 'reason': 'Arrependimento'}
        if 'from reservations' in sql:
            return {'id': rid, 'console_id': cid, 'code': 'RES-1', 'status': 'active'}
        if 'from game_sessions' in sql:
            return {'id': sid, 'reservation_id': rid, 'status': 'active'}
        if 'from payments' in sql:
            return {'id': pid, 'amount_cents': 2500, 'status': 'approved'}
        return None

    fake_conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: {'n': 0}))
    monkeypatch.setattr(admin, 'tx', lambda *args: nullcontext(fake_conn))
    monkeypatch.setattr(admin, 'one', fake_one)
    monkeypatch.setattr(admin.sessions, 'end_session', lambda conn, s, reason, **kwargs: ended.append((s['id'], reason)))
    monkeypatch.setattr(admin.payments, 'create_refund', lambda conn, pay_id, cents, notes, by, **kw: refunded.append((pay_id, cents)))
    monkeypatch.setattr(admin.owner_settlements, 'refresh', lambda conn, r_id: refreshed.append(r_id))
    monkeypatch.setattr(admin.notifications, 'notify', lambda *a, **k: None)

    bg = BackgroundTasks()
    admin.decide(crid, admin.DecideIn(approve=True, notes='Aprovado art. 49'), bg, _principal(roles={'admin'}))
    assert ended == [(sid, 'admin')]
    assert refunded == [(pid, 2500)]
    assert refreshed == [rid]
    assert any(t.func is admin.sessions.dispatch_agent_cleanup for t in bg.tasks)

    # Negativa também recalcula repasse para liberar hold caso não haja outro bloqueio
    refreshed.clear()
    admin.decide(crid, admin.DecideIn(approve=False, notes='Pedido negado com fundamento'), BackgroundTasks(), _principal(roles={'admin'}))
    assert refreshed == [rid]


def test_policy_draft_edit_publish_and_activation_locks(monkeypatch):
    super_p = _principal(roles={'admin', 'superadmin'})
    doc_id = uuid4()
    ready_st = {
        **DEFAULTS,
        'company_legal_name': 'Operadora Exemplo Ltda.',
        'company_document': '12.345.678/0001-90',
        'company_address': 'Rua Exemplo, 100, Fortaleza/CE',
        'support_email': 'suporte@exemplo.com.br',
        'checkout_connection_policy_version': 'MEL-0015-v2',
    }
    incomplete_st = {**ready_st, 'company_document': ''}
    draft_unreviewed = {
        'id': doc_id, 'kind': 'privacy', 'version': '2.0-revisao-juridica',
        'title': 'Política de Privacidade', 'body': 'Texto com [PREENCHER: dado] pendente de revisão.',
        'is_current': False, 'requires_legal_review': True, 'published_at': None,
    }
    draft_approved = {
        **draft_unreviewed,
        'body': 'Texto integral revisado e aprovado para publicação comercial.',
        'requires_legal_review': False,
    }

    fake_conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: None, fetchall=lambda: []))
    monkeypatch.setattr(admin, 'tx', lambda *args: nullcontext(fake_conn))
    monkeypatch.setattr(admin, 'invalidate_settings_snapshots', lambda: None)
    monkeypatch.setattr(admin, 'audit_event', lambda *a, **k: None)

    # 1. PUT /admin/policies/{id} recusa concluir revisão se ainda houver [PREENCHER
    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): draft_unreviewed if 'from policy_documents' in sql else None)
    with pytest.raises(AppError) as exc_mark:
        admin.update_policy_draft(
            doc_id,
            admin.PolicyDraftUpdateIn(title='Política', body='Ainda tem [PREENCHER: lacuna] no texto.', requires_legal_review=False),
            super_p,
        )
    assert exc_mark.value.status == 422 and exc_mark.value.code == 'unresolved_placeholders'

    # 2. PUT /admin/policies/{id} permite editar rascunho limpo e desmarcar requires_legal_review
    updated_payload = {}
    monkeypatch.setattr(admin, 'update', lambda conn, table, rid, data: updated_payload.update(data) or {**draft_unreviewed, **data})
    res_edit = admin.update_policy_draft(
        doc_id,
        admin.PolicyDraftUpdateIn(title='Política de Privacidade', body='Texto completo sem pendências ou marcações.', requires_legal_review=False),
        super_p,
    )
    assert updated_payload['requires_legal_review'] is False
    assert res_edit['requires_legal_review'] is False

    # 3. PUT /admin/policies/{id} recusa editar versão já publicada ou com aceites
    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): {**draft_approved, 'is_current': True} if 'from policy_documents' in sql else None)
    with pytest.raises(AppError) as exc_imm:
        admin.update_policy_draft(doc_id, admin.PolicyDraftUpdateIn(title='Política', body='Texto alternativo longo suficiente.'), super_p)
    assert exc_imm.value.status == 409 and exc_imm.value.code == 'policy_immutable'

    # 4. POST /admin/policies/{id}/publish bloqueia requires_legal_review=True e fornecedor incompleto
    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): draft_unreviewed)
    monkeypatch.setattr(admin, 'get_settings', lambda conn: ready_st)
    with pytest.raises(AppError) as exc_rev:
        admin.publish_policy_draft(doc_id, None, super_p)
    assert exc_rev.value.status == 409 and exc_rev.value.code == 'policy_not_ready'

    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): draft_approved)
    monkeypatch.setattr(admin, 'get_settings', lambda conn: incomplete_st)
    with pytest.raises(AppError) as exc_sup:
        admin.publish_policy_draft(doc_id, None, super_p)
    assert exc_sup.value.status == 409 and exc_sup.value.code == 'policy_not_ready'

    # 5. POST /admin/policies/{id}/publish bloqueia MEL-0015-* como política principal
    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): {**draft_approved, 'kind': 'cancellation', 'version': 'MEL-0015-v2'})
    monkeypatch.setattr(admin, 'get_settings', lambda conn: ready_st)
    with pytest.raises(AppError) as exc_conn:
        admin.publish_policy_draft(doc_id, None, super_p)
    assert exc_conn.value.status == 409 and exc_conn.value.code == 'use_connection_setting'

    # 6. POST /admin/policies/{id}/publish publica quando revisado + fornecedor completo
    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): draft_approved)
    monkeypatch.setattr(admin, 'get_settings', lambda conn: ready_st)
    pub = admin.publish_policy_draft(doc_id, None, super_p)
    assert pub['is_current'] is True

    # 7. PUT /admin/settings/checkout_connection_policy_version recusa política errada (1.0), revisão pendente e fornecedor incompleto
    from app.services import owner_terms as ot
    monkeypatch.setattr(ot, 'lock', lambda *a, **k: None)
    monkeypatch.setattr(ot, 'validate_setting', lambda *a, **k: None)

    with pytest.raises(AppError) as exc_badv:
        admin.put_setting('checkout_connection_policy_version', admin.SettingIn(value='1.0'), super_p)
    assert exc_badv.value.status == 422

    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): {
        'id': doc_id, 'version': 'MEL-0015-v2', 'title': 'Conexão', 'body': 'Texto aprovado', 'requires_legal_review': True,
    })
    monkeypatch.setattr(admin, 'get_settings', lambda conn: ready_st)
    with pytest.raises(AppError) as exc_crev:
        admin.put_setting('checkout_connection_policy_version', admin.SettingIn(value='MEL-0015-v2'), super_p)
    assert exc_crev.value.status == 409 and exc_crev.value.code == 'policy_not_ready'

    # 8. Ligar checkout_connection_consent_enabled exige versão aprovada e fornecedor completo (bloqueia MEL-0015-v1-minuta)
    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): {
        'id': doc_id, 'version': 'MEL-0015-v1-minuta', 'title': 'Conexão (MINUTA)', 'body': 'Texto minuta', 'requires_legal_review': True,
    })
    monkeypatch.setattr(admin, 'get_settings', lambda conn: {**ready_st, 'checkout_connection_policy_version': 'MEL-0015-v1-minuta'})
    with pytest.raises(AppError) as exc_minuta:
        admin.put_setting('checkout_connection_consent_enabled', admin.SettingIn(value=True), super_p)
    assert exc_minuta.value.status == 409 and exc_minuta.value.code == 'policy_not_ready'

    # Aprovado + fornecedor completo -> permite ativar!
    monkeypatch.setattr(admin, 'one', lambda conn, sql, params=(): {
        'id': doc_id, 'version': 'MEL-0015-v2', 'title': 'Requisitos de Conexão', 'body': 'Texto revisado', 'requires_legal_review': False,
    })
    monkeypatch.setattr(admin, 'get_settings', lambda conn: ready_st)
    assert admin.put_setting('checkout_connection_policy_version', admin.SettingIn(value='MEL-0015-v2'), super_p) == {'ok': True}
    assert admin.put_setting('checkout_connection_consent_enabled', admin.SettingIn(value=True), super_p) == {'ok': True}
