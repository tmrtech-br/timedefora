from datetime import timedelta
from unittest.mock import patch

import pytest

from app.services import payout_deadline, legal


@pytest.mark.parametrize("days", [1, 7, 30])
def test_prazo_compartilhado_e_texto(days):
    with patch.object(payout_deadline, "get_settings", return_value={"payout_delay_days": days}):
        assert payout_deadline.delay(None) == timedelta(days=days)
    assert f"{days} dias depois da aprovação" in legal.streamer_payout_rule({"payout_delay_days": days})


@pytest.mark.parametrize("value", [0, 31, True, "7", None])
def test_prazo_invalido_bloqueia(value):
    with patch.object(payout_deadline, "get_settings", return_value={"payout_delay_days": value}):
        with pytest.raises(ValueError):
            payout_deadline.delay(None)
