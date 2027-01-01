from app.services.ai_chat import guide
from app.services.owner_settlements import FAILED_REFUND_HOLD_REASON


def test_payment_copy_does_not_assume_provider():
    for enabled in (True, False):
        text = guide({"card_payments_enabled": enabled})
        assert "Mercado Pago" not in text
        assert ("Pix ou cartão" if enabled else "somente Pix") in text
    assert "provedor do pagamento" in FAILED_REFUND_HOLD_REASON
    assert "Mercado Pago" not in FAILED_REFUND_HOLD_REASON
