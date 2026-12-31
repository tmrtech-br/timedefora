from types import SimpleNamespace
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.routers.play import ReservationIn
from app.gamebridge.agent_client import AgentDelegatingAdapter
from app.services import recovery, scheduling, multiplayer, sessions


@pytest.mark.parametrize('count', [0, 3, True, '2'])
def test_reservation_rejects_invalid_player_count(count):
    with pytest.raises(ValidationError):
        ReservationIn(game_id=uuid4(), minutes=30, player_count=count)


def test_reservation_defaults_to_solo():
    assert ReservationIn(game_id=uuid4(), minutes=30).player_count == 1


@pytest.mark.parametrize(('capabilities', 'allowed'), [
    (set(), False), ({'mel0049_gate_v1'}, False), ({'mel0049_guest_v1'}, False),
    ({'mel0049_gate_v1', 'mel0049_guest_v1'}, True),
])
def test_agent_requires_both_gate_and_guest_capabilities(monkeypatch, capabilities, allowed):
    adapter = AgentDelegatingAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda ref, capability: capability in capabilities)
    assert adapter.multiplayer_supported(object()) is allowed


def test_multiplayer_refund_uses_remaining_eligibility_and_is_idempotent(monkeypatch):
    reservation = {'id': 'reservation', 'player_count': 2}
    requests = []
    eligibility = {'payment_id': 'payment', 'refund_cents': 9000}
    monkeypatch.setattr(recovery, 'lock_reservation', lambda conn, r: r)
    monkeypatch.setattr(recovery, 'eligibility', lambda conn, r: eligibility.copy() if eligibility else None)
    monkeypatch.setattr(recovery.payments, 'create_refund', lambda *args: requests.append(args) or {'id': 'refund'})
    conn = SimpleNamespace(execute=lambda *args: None)
    assert recovery.refund_multiplayer_failure(conn, reservation) == {'id': 'refund'}
    assert requests[0][1:3] == ('payment', 9000)
    eligibility.clear()
    assert recovery.refund_multiplayer_failure(conn, reservation) is None
    assert len(requests) == 1


def test_invalidated_multiplayer_reservation_keeps_manual_resolution(monkeypatch):
    monkeypatch.setattr(recovery, 'lock_reservation', lambda conn, r: r)
    monkeypatch.setattr(recovery, 'eligibility', lambda *args: pytest.fail('Não deve solicitar estorno automático'))
    assert recovery.refund_multiplayer_failure(None, {'id': 'r', 'player_count': 2,
                                                       'multiplayer_resolution_required': True}) is None


@pytest.mark.parametrize(('status', 'seconds_used', 'expected'), [
    ('needs_resolution', 0, 18000),
    ('completed', 600, 12000),
])
def test_multiplayer_refund_amount_uses_paid_value_and_unplayed_minutes(monkeypatch, status, seconds_used, expected):
    r = {'id': 'r', 'player_count': 2, 'status': status, 'minutes': 30, 'resolution_notes': None}
    monkeypatch.setattr(recovery, 'lock_reservation', lambda conn, value: value)
    monkeypatch.setattr(recovery, '_paid', lambda conn, value: {'id': 'p', 'amount_cents': 18000})
    amounts = []
    monkeypatch.setattr(recovery.payments, 'create_refund', lambda conn, pid, amount, *args:
                        amounts.append(amount) or {'id': 'refund'})
    class Conn:
        def execute(self, sql, args=()):
            if sql.startswith('select * from game_sessions'):
                row = {'seconds_used': seconds_used, 'end_reason': 'failure', 'uncredited_seconds': 0}
            elif sql.startswith('select coalesce(sum(amount_cents)'):
                row = {'s': 0}
            else:
                row = None
            return SimpleNamespace(fetchone=lambda: row)
    recovery.refund_multiplayer_failure(Conn(), r)
    assert amounts == [expected]


def test_sale_doubles_before_coupon_and_filters_ineligible_consoles(monkeypatch):
    from app.services import consoles, game_offerings, owner_terms, payout_deadline, stripe_readiness
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    refs = {'eligible': object(), 'ineligible': object()}
    rows = [{'id': key, 'owner_user_id': None} for key in refs]
    settings = {'queue_mode_enabled': True, 'scheduled_mode_enabled': True, 'coupons_enabled': True,
                'sales_paused': False, 'max_pending_holds_per_user': 3, 'max_future_reservations_per_user': 3,
                'booking_rate_cents_per_minute': 10, 'setup_minutes': 0, 'hold_minutes': 10,
                'owner_share_bps': 5000}
    for obj, name, value in [
        (owner_terms, 'lock', lambda *a: None), (owner_terms, 'require_sale_acceptance', lambda *a: None),
        (scheduling.maintenance, 'require_booking_open', lambda *a: {'state': 'normal'}),
        (scheduling, 'get_settings', lambda *a: settings), (scheduling, 'game_sellable', lambda *a: None),
        (scheduling.timeutil, 'now', lambda: now), (scheduling, 'eligible_consoles', lambda *a: rows),
        (scheduling, 'lock_consoles_for_capacity', lambda *a: None), (game_offerings, 'lock_recognition', lambda *a: None),
        (stripe_readiness, 'booking_ready', lambda *a: True), (scheduling, 'expire_stale_holds', lambda *a: None),
        (multiplayer, 'require_access', lambda *a: None),
        (multiplayer, 'prepare_guest_context', lambda conn, r, ref: {'player_count': 2}),
        (consoles, 'console_ref', lambda conn, cid: refs[cid]),
        (scheduling.mel0049_gate, 'storage_present', lambda *a: True),
        (scheduling.mel0049_gate, 'gate_for_operation', lambda *a: {'state': 'ready'}),
        (scheduling, 'resolve_package', lambda *a: {'id': 'package', 'price_cents': 10000}),
        (scheduling, 'runtime_slot_available', lambda *a, **kw: True),
        (payout_deadline, 'sale_snapshot', lambda *a: {}), (scheduling, 'audit_event', lambda *a, **kw: None),
        (scheduling, '_coupon_streamer', lambda *a: (None, False)),
    ]:
        monkeypatch.setattr(obj, name, value)
    slot = SimpleNamespace(console_id='eligible', assignment_id='assignment', console_code='PS5',
                           start=now, end=now + timedelta(minutes=30), blocked_until=now + timedelta(minutes=30))
    def find_slots(*args, **kwargs):
        assert [row['id'] for row in kwargs['consoles']] == ['eligible']
        return [slot]
    monkeypatch.setattr(scheduling, 'find_slots', find_slots)
    coupon_prices = []
    monkeypatch.setattr(scheduling, 'apply_coupon', lambda conn, code, uid, gid, minutes, price, *args:
                        (coupon_prices.append(price) or ({'id': 'coupon'}, 2000)))
    written = []
    def insert(conn, table, values):
        written.append((table, values))
        return {**values, 'id': 'reservation'}
    monkeypatch.setattr(scheduling, 'insert', insert)
    class Result:
        def __init__(self, row=None, rows=None): self.row, self.rows = row, rows or []
        def fetchone(self): return self.row
        def fetchall(self): return self.rows
    class Conn:
        def transaction(self): return nullcontext()
        def execute(self, sql, args=()):
            if 'select * from games' in sql: return Result({'id': 'game'})
            if 'select count(*)' in sql: return Result({'n': 0})
            if 'select platform_id, owner_user_id from consoles' in sql:
                return Result({'platform_id': 'ps5', 'owner_user_id': None})
            return Result()
    result = scheduling.create_reservation(SimpleNamespace(user_id='user'), 'game', 30, 'queue', None, 'SAVE', True,
                                           conn=Conn(), player_count=2, multiplayer_refs={'eligible': refs['eligible']})
    assert coupon_prices == [20000]
    assert (result['player_count'], result['price_cents'], result['discount_cents'], result['total_cents']) == (2, 20000, 2000, 18000)


@pytest.mark.parametrize(('reason', 'expected'), [('failure', True), ('user_ended', False)])
def test_session_refunds_only_platform_failure(monkeypatch, reason, expected):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    s = {'id': 's', 'reservation_id': 'r', 'console_id': 'c', 'user_id': 'u', 'status': 'active',
         'direct_only_sale': False, 'uncredited_seconds': 0}
    calls = []
    monkeypatch.setattr(sessions.timeutil, 'now', lambda: now)
    monkeypatch.setattr(sessions, 'lock_session', lambda *a: s)
    monkeypatch.setattr(sessions, 'close_on_end', lambda conn, value, *a: value)
    monkeypatch.setattr(sessions.capacity_compensation, 'close_on_end', lambda conn, value, *a: value)
    monkeypatch.setattr(sessions, 'used_seconds', lambda *a: 300)
    monkeypatch.setattr(sessions, '_event', lambda *a: None)
    monkeypatch.setattr(sessions, 'incident', lambda *a: None)
    monkeypatch.setattr(sessions.owner_settlements, 'refresh', lambda *a: None)
    monkeypatch.setattr(sessions.scheduling, 'recompute_queue', lambda *a: None)
    monkeypatch.setattr(sessions.scheduling, 'compact_queue', lambda *a: None)
    monkeypatch.setattr(sessions.notifications, 'notify', lambda *a, **kw: None)
    monkeypatch.setattr(recovery, 'refund_multiplayer_failure', lambda conn, r: calls.append(r['id']))
    class Conn:
        def execute(self, sql, args=()):
            if sql.startswith('select * from reservations'): row = {'id': 'r', 'player_count': 2}
            elif sql.startswith('select r.code, g.title'): row = {'code': 'R', 'title': 'J'}
            else: row = None
            return SimpleNamespace(rowcount=1, fetchone=lambda: row)
    sessions.end_session(Conn(), s, reason)
    assert bool(calls) is expected
