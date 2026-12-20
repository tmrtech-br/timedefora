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
from app.services import ai_assist, ai_chat, auth, legal, owners, spectator_authority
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
    assert 'inscrito no CPF 123.456.789-01' in live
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
        'starts_at': now + timedelta(minutes=30),  # abaixo de 120 min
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
