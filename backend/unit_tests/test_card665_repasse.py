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
