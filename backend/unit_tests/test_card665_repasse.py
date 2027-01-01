from datetime import datetime, timedelta, timezone

import pytest

from app.services.stripe_splits import _mature_roles


@pytest.mark.parametrize('days', [1, 7, 30])
def test_prazo_vigente_aplica_a_ambos_ignorando_snapshots(days):
    approved = datetime(2026, 12, 1, tzinfo=timezone.utc)
    payment = {'approved_at': approved, 'owner_payout_days': 1, 'streamer_payout_days': 30}
    assert _mature_roles(payment, approved + timedelta(days=days, microseconds=-1), days) == set()
    assert _mature_roles(payment, approved + timedelta(days=days), days) == {'owner', 'streamer'}


def test_sem_aprovacao_nao_libera_stripe():
    assert _mature_roles({'approved_at': None}, datetime.now(timezone.utc), 7) == set()


def test_stripe_legado_requer_repasse_da_mesma_parcela():
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    payment = {'approved_at': None, 'owner_payout_created_at': base}
    assert _mature_roles(payment, base + timedelta(days=7, microseconds=-1), 7) == set()
    assert _mature_roles(payment, base + timedelta(days=7), 7) == {'owner'}


def test_data_de_aprovacao_exige_criacao_e_proibe_repasse_existente(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from uuid import uuid4
    from app.core.errors import AppError
    from app.routers import admin
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    payment_id = uuid4()
    row = {'id': payment_id, 'reservation_id': uuid4(), 'status': 'approved',
           'approved_at': None, 'created_at': now - timedelta(days=1), 'is_duplicate': False}
    conn = SimpleNamespace(execute=lambda *args: None)
    @contextmanager
    def fake_tx(*args):
        yield conn
    monkeypatch.setattr(admin, 'tx', fake_tx)
    monkeypatch.setattr(admin.timeutil, 'now', lambda: now)
    monkeypatch.setattr(admin, 'one', lambda conn, sql, args: row if 'for update' in sql else {'present': 1})
    principal = SimpleNamespace(user_id=uuid4())
    with pytest.raises(AppError) as error:
        admin.payout_record_approval(payment_id, admin.PayoutApprovalEvidenceIn(approved_at=now - timedelta(days=2), reason='Comprovante'), principal)
    assert error.value.status == 422
    with pytest.raises(AppError) as error:
        admin.payout_record_approval(payment_id, admin.PayoutApprovalEvidenceIn(approved_at=row['created_at'] - timedelta(microseconds=1), reason='Comprovante'), principal)
    assert error.value.status == 422
    with pytest.raises(AppError) as error:
        admin.payout_record_approval(payment_id, admin.PayoutApprovalEvidenceIn(approved_at=now - timedelta(hours=1), reason='Comprovante'), principal)
    assert error.value.status == 409



def test_cancelado_nao_define_data_de_repasse():
    from app.services import owner_payouts
    assert "po.status not in ('paid','cancelled')" in owner_payouts.MATURE_PAYMENT


def test_prazo_conta_dias_corridos_na_virada_de_mes():
    approved = datetime(2026, 12, 29, 23, 30, tzinfo=timezone(timedelta(hours=-3)))
    payment = {'approved_at': approved}
    assert _mature_roles(payment, approved + timedelta(days=7, seconds=-1), 7) == set()
    assert _mature_roles(payment, approved + timedelta(days=7), 7) == {'owner', 'streamer'}


def test_rota_revisao_exige_mfa_verificada(monkeypatch):
    from types import SimpleNamespace
    from fastapi import Request
    from app.core.deps import Principal, settings
    from app.core.errors import AppError
    from app.routers import admin

    monkeypatch.setattr(settings, 'require_admin_mfa', True)
    principal = Principal(user_id='u', session_id='s', username='u', full_name='u',
                          email='u@example.test', status='active', email_verified=True,
                          roles={'superadmin'}, mfa_enabled=True, mfa_verified=False)
    scope = {'type': 'http', 'method': 'POST', 'path': '/admin/payouts/missing-approval/1',
             'headers': [], 'route': SimpleNamespace(path='/admin/payouts/missing-approval/{payment_id}')}
    with pytest.raises(AppError) as error:
        admin.SUPER(Request(scope), principal)
    assert error.value.status == 403 and error.value.code == 'mfa_required'
    principal.mfa_verified = True
    assert admin.SUPER(Request(scope), principal) is principal
