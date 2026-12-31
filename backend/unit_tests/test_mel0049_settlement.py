from app.services import owner_settlements


def test_multiplayer_coupon_refund_uses_provisional_existing_policy():
    reservation = {'player_count': 2, 'price_cents': 20000, 'total_cents': 18000,
                   'coupon_id': 'coupon', 'owner_share_bps': 5000}
    base, amount, status, _ = owner_settlements._compute_outcome(
        reservation, {'end_reason': 'time_up'}, [], False, True, 9000, set())
    assert (base, amount, status) == (20000, 5000, 'eligible')
