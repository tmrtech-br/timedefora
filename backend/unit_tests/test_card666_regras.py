"""Card 666: prazos, permissão e retenção por fraude, sem banco."""
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.services import streamer_commissions as commissions
from app.services import streamer_partnership as partnership
from app.services import stripe_splits


def _at(day, hour=15, month=12, year=2026):
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


def test_sete_dias_uteis_pulam_fim_de_semana_e_feriado_nacional():
    # 22/12/2026 é terça; 25/12 e 01/01 são feriados.
    assert partnership.business_deadline(_at(22), 7) == date(2027, 1, 4)


def test_aviso_so_conta_quando_portal_e_email_e_vale_o_ultimo():
    assert partnership.notice_date(_at(1), None) is None
    assert partnership.notice_date(None, _at(1)) is None
    assert partnership.notice_date(_at(1), _at(3)) == partnership.business_deadline(_at(3), 7)
    assert partnership.notice_date(_at(3), _at(1)) == partnership.business_deadline(_at(3), 7)


def test_encerramento_so_depois_do_ultimo_dia_no_fuso_de_brasilia():
    last = date(2026, 12, 10)
    assert not partnership.exit_due(last, _at(11, 2))      # ainda 10/12 em Brasília
    assert partnership.exit_due(last, _at(11, 4))
    assert not partnership.exit_due(None, _at(11, 4))


def test_pausa_termina_em_trinta_dias():
    assert partnership.pause_limit(_at(1)) == _at(31)


@pytest.mark.parametrize('role,enabled,verified', [
    ('admin', True, True), ('superadmin', False, False), ('superadmin', True, False)])
def test_somente_superadmin_com_mfa(role, enabled, verified):
    principal = SimpleNamespace(has=lambda minimum: role == 'superadmin' or minimum != 'superadmin',
                                permissions={}, mfa_enabled=enabled, mfa_verified=verified)
    with pytest.raises(AppError) as error:
        partnership.require_owner_level(principal)
    assert error.value.status == 403


def test_superadmin_com_mfa_passa():
    principal = SimpleNamespace(has=lambda minimum: True, permissions={}, mfa_enabled=True, mfa_verified=True)
    partnership.require_owner_level(principal)


def _outcome(fraud, *, refunded=0, status='approved', incidents=()):
    reservation = {'total_cents': 1000, 'price_cents': 1000}
    session = {'reservation_id': 'r', 'end_reason': 'user_ended'}
    facts = {'refunded': refunded, 'incidents': list(incidents), 'statuses': {status}, 'replacement': None,
             'pending_cancel': False, 'fraud': fraud}
    return commissions._outcome(reservation, session, facts, 1000, set(), False)


def test_retencao_por_fraude_aberta_segura_a_comissao():
    assert _outcome('open') == (100, 'held', 'fraud_review')
    assert _outcome('open', status='charged_back') == (100, 'held', 'fraud_review')


def test_sem_fraude_as_retencoes_existentes_continuam():
    assert _outcome(None) == (100, 'eligible', None)
    assert _outcome(None, status='charged_back') == (100, 'held', 'chargeback')


def test_fraude_confirmada_ou_estorno_total_nao_pagam():
    assert _outcome('confirmed') == (0, 'cancelled', None)
    assert _outcome('open', refunded=1000) == (0, 'cancelled', None)


def test_retencao_por_fraude_nao_segura_a_parte_do_proprietario():
    shares = {'u': {'owner_cents': 300, 'streamer_cents': 100}}
    assert stripe_splits._entries(shares, {}, False, True) == [
        ('u', {'owner_cents': 300, 'streamer_cents': 0}, None),
        ('u', {'owner_cents': 0, 'streamer_cents': 100}, 'parte_em_analise')]
    assert stripe_splits._entries(shares, {}, False) == [('u', shares['u'], None)]
    assert stripe_splits._entries(shares, {}, True)[1][2] == 'sem_pix'
