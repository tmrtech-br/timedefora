from datetime import datetime, timezone

import pytest

from app.services.stripe_splits import _payout_reference


@pytest.mark.parametrize(('active', 'session_day', 'cancel_day', 'expected_day'), [
    (False, None, None, None),
    (False, 2, None, 2),
    (False, None, 5, 5),
    (False, 2, 5, 5),
    (False, 5, 2, 5),
    (True, 2, 5, None),
])
def test_referencia_mais_tardia_e_sessao_ativa(active, session_day, cancel_day, expected_day):
    def at(day):
        return datetime(2026, 12, day, tzinfo=timezone.utc) if day is not None else None

    assert _payout_reference({'active': active, 'at': at(session_day)}, at(cancel_day)) == at(expected_day)
