"""MEL-0054: fluxo de confirmação isolado, sem banco nem migrations."""
import ast
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).parents[1] / 'app/services'
NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def load(name, names, ns):
    tree = ast.parse((ROOT / name).read_text(encoding='utf-8'))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    for n in nodes:
        n.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), name, 'exec'), ns)
    return ns


@pytest.mark.parametrize('state', ['pending_payment', 'expired'])
def test_confirmation_revalidates_physical_occupancy_even_with_valid_hold(state):
    row = dict(id='r', console_id='c', user_id='u', code='R', status=state,
               starts_at=NOW + timedelta(hours=1), blocked_until=NOW + timedelta(hours=2),
               hold_expires_at=NOW + timedelta(minutes=10), assignment_id='a', minutes=30)
    conn = Mock()
    statements = []
    def execute(sql, params=()):
        statements.append(sql)
        result = Mock()
        result.fetchone.return_value = {'available': False} if 'physical_reservation_available' in sql else row
        return result
    conn.execute.side_effect = execute
    ns = load('scheduling.py', ['physical_slot_available', 'confirm_reservation'], {
        'timeutil': SimpleNamespace(now=lambda: NOW), 'maintenance': Mock(),
        'audit_event': Mock(), 'notifications': Mock(), '_busy': Mock(return_value=[]),
        '_start_at_payment': Mock(), 'recompute_queue': Mock(), 'fits_window': Mock(return_value=True),
        'runtime_slot_available': Mock(return_value=True), 'psycopg': Mock(),
    })
    ns['maintenance'].intersects.return_value = False
    assert ns['confirm_reservation'](conn, 'r', 'webhook', NOW) == 'needs_resolution'
    assert any('physical_reservation_available' in s for s in statements)
    assert not any("set status='confirmed'" in s for s in statements)
    ns['_start_at_payment'].assert_not_called()


def test_checkout_rejects_physical_conflict_before_reusing_payment_or_provider():
    row = dict(id='r', user_id='u', status='pending_payment', hold_expires_at=NOW + timedelta(minutes=1), total_cents=30)
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = row
    error = RuntimeError('slot_taken')
    scheduling = Mock()
    scheduling.physical_slot_available.return_value = False
    provider = Mock()
    ns = load('payments.py', ['start_checkout'], {
        'tx': lambda: nullcontext(conn), 'maintenance': Mock(), 'scheduling': scheduling, 'legal': Mock(),
        'timeutil': SimpleNamespace(now=lambda: NOW), 'conflict': lambda *a: error,
        'get_provider': provider, 'get_settings': Mock(),
    })
    with pytest.raises(RuntimeError, match='slot_taken'):
        ns['start_checkout'](SimpleNamespace(user_id='u'), 'r', 'pix')
    provider.assert_not_called()
    ns['legal'].accept_checkout_connection.assert_not_called()

# Exercita o predicado SQL de arbitragem da migration sem aplicá-la.
import re
import sqlite3

MIGRATION = Path(__file__).parents[1] / 'migrations/074_multi_game_physical_booking.sql'


@pytest.mark.parametrize('candidate_state,other_state,older,same,delta,expires,expected', [
    ('pending_payment', 'pending_payment', True, True, 0, 1, False),
    ('pending_payment', 'pending_payment', False, True, 0, 1, True),
    ('pending_payment', 'confirmed', False, True, 0, 1, False),
    ('confirmed', 'pending_payment', True, True, 0, 1, True),
    ('confirmed', 'confirmed', True, True, 0, 1, False),
    ('confirmed', 'confirmed', False, True, 0, 1, True),
    ('pending_payment', 'pending_payment', True, False, 0, 1, True),
    ('pending_payment', 'pending_payment', True, True, 60, 1, True),
    ('pending_payment', 'pending_payment', True, True, -60, 1, True),
    ('pending_payment', 'pending_payment', True, True, 0, 0, True),
    ('pending_payment', 'pending_payment', True, True, 0, -1, True),
    ('expired', 'pending_payment', False, True, 0, 1, False),
    ('expired', 'confirmed', False, True, 0, 1, False),
    ('pending_payment', 'needs_resolution', True, True, 0, 1, True),
])
def test_database_legacy_priority_hold_and_half_open_boundary(candidate_state, other_state, older, same, delta, expires, expected):
    sql = MIGRATION.read_text(encoding='utf-8').split('if exists (', 1)[1].split(') or exists (', 1)[0]
    sql = re.sub(r'candidate\.(\w+)', r':\1', sql)
    for name in ['device', 'rid', 'moment', 'candidate_live', 'candidate_paid']:
        sql = re.sub(r'\b'+name+r'\b', ':'+name, sql)
    db = sqlite3.connect(':memory:')
    db.executescript('create table reservations(id,console_id,status,hold_expires_at,starts_at,blocked_until,created_at);'
                     'create table consoles(id,physical_device_id);')
    # O SELECT usa nomes qualificados do PostgreSQL; SQLite usa main para o mesmo teste.
    sql = sql.replace('public.', 'main.')
    start = NOW + timedelta(hours=2)
    iso = lambda t: t.isoformat()
    db.execute('insert into consoles values (?,?)', ('c2', 'device' if same else 'other'))
    db.execute('insert into reservations values (?,?,?,?,?,?,?)',
               ('other','c2',other_state,iso(NOW+timedelta(seconds=expires)),
                iso(start+timedelta(minutes=delta)), iso(start+timedelta(minutes=delta+60)),
                iso(NOW+timedelta(seconds=-1 if older else 1))))
    candidate_paid = candidate_state in ('confirmed', 'active')
    row = db.execute(sql, dict(device='device', rid='self', moment=iso(NOW),
        candidate_paid=candidate_paid, candidate_live=candidate_paid or candidate_state=='pending_payment',
        starts_at=iso(start), blocked_until=iso(start+timedelta(hours=1)), created_at=iso(NOW), id='self')).fetchone()
    assert (row is None) == expected
    db.close()

@pytest.mark.parametrize('state', ['pending_payment', 'confirmed', 'active'])
def test_existing_reservation_confirmation_keeps_recognition_contract(state):
    row = dict(id='r', console_id='c', status=state, starts_at=NOW+timedelta(hours=1),
               blocked_until=NOW+timedelta(hours=2), hold_expires_at=NOW+timedelta(minutes=1))
    conn = Mock()
    conn.transaction.side_effect = nullcontext
    def execute(sql, params=()):
        result = Mock()
        result.fetchone.return_value = {'available': True} if 'physical_reservation_available' in sql else row
        return result
    conn.execute.side_effect = execute
    ns = load('scheduling.py', ['physical_slot_available', 'confirm_reservation'], {
        'timeutil': SimpleNamespace(now=lambda: NOW), 'maintenance': Mock(),
        '_start_at_payment': Mock(), 'recompute_queue': Mock(),
    })
    ns['maintenance'].intersects.return_value = False
    # Sem reconhecimento no namespace: a venda anterior não exige nova detecção.
    assert ns['confirm_reservation'](conn, 'r', 'webhook', NOW) == ('confirmed' if state=='pending_payment' else state)


def test_checkout_rechecks_after_provider_call():
    row = dict(id='r', user_id='u', status='pending_payment', hold_expires_at=NOW+timedelta(minutes=1),
               total_cents=30, title='Game')
    conn = Mock()
    queries = []
    def execute(sql, params=()):
        queries.append(sql)
        result = Mock()
        if 'from payments' in sql and 'count(*)' not in sql:
            result.fetchone.return_value = None
        elif 'count(*)' in sql:
            result.fetchone.return_value = {'n': 0}
        elif 'returning checkout_attempt_until' in sql:
            result.fetchone.return_value = {'checkout_attempt_until': NOW}
        else:
            result.fetchone.return_value = row
        return result
    conn.execute.side_effect = execute
    scheduling = Mock()
    scheduling.physical_slot_available.side_effect = [True, False]
    provider = Mock(name='provider')
    provider.create_checkout.return_value = {'checkout_url': 'url', 'preference_id': 'pref'}
    ns = load('payments.py', ['checkout_provider', 'start_checkout'], {
        'tx': lambda: nullcontext(conn), 'maintenance': Mock(), 'scheduling': scheduling, 'legal': Mock(),
        'timeutil': SimpleNamespace(now=lambda: NOW), 'conflict': lambda code, *a: RuntimeError(code),
        'get_provider': lambda *a: provider, 'get_settings': Mock(), 'insert': Mock(return_value={'id': 'p'}),
        'settings': SimpleNamespace(payment_provider='simulated', mp_env='test'),
        'without_settings_snapshot': nullcontext,
        'active_provider': lambda conn: 'simulated', '_require_simulated_access': lambda user: None,
            'stripe_provider': SimpleNamespace(selected_for=lambda conn, user_id: False),
    })
    with pytest.raises(RuntimeError, match='checkout_changed'):
        ns['start_checkout'](SimpleNamespace(user_id='u'), 'r', 'pix')
    assert scheduling.physical_slot_available.call_count == 2
    ns['legal'].accept_checkout_connection.assert_called_once_with(conn, row, None)
    provider.create_checkout.assert_called_once()
    assert not any("update payments set status='pending'" in q for q in queries)

@pytest.mark.parametrize('state', ['confirmed', 'active', 'completed'])
@pytest.mark.parametrize('available', [False, True])
def test_repeated_confirmation_preserves_paid_status_without_side_effects(state, available):
    row = dict(id='r', console_id='c', user_id='u', code='R', status=state,
               starts_at=NOW, blocked_until=NOW+timedelta(hours=1))
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = row
    physical = Mock(return_value=available)
    audit, notifications, maintenance = Mock(), Mock(), Mock()
    ns = load('scheduling.py', ['confirm_reservation'], {
        'timeutil': SimpleNamespace(now=lambda: NOW), 'physical_slot_available': physical,
        'audit_event': audit, 'notifications': notifications, 'maintenance': maintenance,
    })
    assert ns['confirm_reservation'](conn, 'r', 'repeated_webhook', NOW) == state
    assert row['status'] == state
    conn.execute.assert_called_once_with('select * from reservations where id=%s for update', ('r',))
    physical.assert_not_called()
    audit.assert_not_called()
    assert not notifications.mock_calls and not maintenance.mock_calls


@pytest.mark.parametrize('old_status,new_status,shift,tail,arbitrates,preserves', [
    ('confirmed', 'confirmed', 0, 0, False, True),
    ('active', 'active', 0, 0, False, True),
    ('confirmed', 'confirmed', 0, -1, False, True),
    ('active', 'active', 0, -1, False, True),
    ('pending_payment', 'confirmed', 0, 0, True, False),
    ('expired', 'confirmed', 0, 0, True, False),
    ('confirmed', 'active', 0, 0, False, True),
    ('confirmed', 'confirmed', 0, 1, False, False),
    ('confirmed', 'confirmed', 1, 1, False, False),
    ('pending_payment', 'active', 0, 0, False, False),
])
def test_reservation_guard_distinguishes_transition_from_paid_metadata(old_status, new_status, shift, tail, arbitrates, preserves):
    guard = MIGRATION.read_text(encoding='utf-8').split('function public.guard_physical_reservation()', 1)[1]
    update = guard.split("if TG_OP='UPDATE' then", 1)[1]
    first = update.split('if ', 1)[1].split(' then', 1)[0]
    passthrough = update.split('if OLD.console_id=', 1)[1].split(' then', 1)[0]
    predicates = [first, 'OLD.console_id='+passthrough]
    params = dict(old_status=old_status, new_status=new_status, old_console_id='c', new_console_id='c',
                  old_starts_at=10, new_starts_at=10+shift, old_blocked_until=20, new_blocked_until=20+tail)
    with sqlite3.connect(':memory:') as db:
        values = []
        for predicate in predicates:
            predicate = re.sub(r'\b(OLD|NEW)\.(\w+)', lambda m: ':'+m[1].lower()+'_'+m[2], predicate)
            values.append(bool(db.execute('select '+predicate, params).fetchone()[0]))
    assert values == [arbitrates, preserves]
