from app.services import owner_settlements


def test_multiplayer_coupon_refund_uses_confirmed_existing_policy():
    reservation = {'player_count': 2, 'price_cents': 20000, 'total_cents': 18000,
                   'coupon_id': 'coupon', 'owner_share_bps': 5000}
    base, amount, status, _ = owner_settlements._compute_outcome(
        reservation, {'end_reason': 'time_up'}, [], False, True, 9000, set())
    assert (base, amount, status) == (20000, 5000, 'eligible')


def test_owner_share_is_on_double_price_and_reduced_after_refund():
    reservation = {'player_count': 2, 'price_cents': 20000, 'total_cents': 20000,
                   'coupon_id': None, 'owner_user_id': 'owner', 'owner_share_bps': 5000}
    session = {'end_reason': 'time_up'}
    assert owner_settlements._compute_outcome(reservation, session, [], False, True, 0, set())[1] == 10000
    assert owner_settlements._compute_outcome(reservation, session, [], False, True, 10000, set())[1] == 5000
