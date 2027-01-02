"""BUG-0079: recuperação isolada, sem console ou banco de produção."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.gamebridge.contract import AdapterError
from app.services import operational_leases as leases, preparation


def test_short_reservation_caps_preparation_deadline(monkeypatch):
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    monkeypatch.setattr(preparation, 'grace', lambda *a: timedelta(minutes=3))
    r = dict(console_id='console', starts_at=now, ends_at=now + timedelta(minutes=1))
    assert preparation.deadline(None, r) == r['ends_at']


@pytest.fixture
def pending(monkeypatch):
    from app.gamebridge import registry
    from app.services import consoles
    conn = Mock()
    row = dict(generation=7, console_id='console', agent_id='agent', binding='binding', reservation_id='reservation', preparation_id='prep', attempts=1, attempt=1, attempt_until=None)
    conn.execute.return_value.fetchall.return_value = [row]
    ref = SimpleNamespace(method='remote_play_native', settings={'central_exclusion_generation': 99})
    adapter = Mock()
    adapter.stop_preparation.return_value = SimpleNamespace(ok=True)

    @contextmanager
    def tx():
        yield conn

    monkeypatch.setattr(leases, 'tx', tx)
    monkeypatch.setattr(leases, 'one', lambda c, sql, args=(): {'ledger': True} if 'to_regclass' in sql
                        else None if 'game_sessions' in sql else row)
    monkeypatch.setattr(consoles, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(registry, 'get_adapter', lambda *a: adapter)
    return conn, ref, adapter


def test_cleanup_uses_exact_generation_and_reservation(pending):
    conn, ref, adapter = pending
    assert leases.cleanup_preparation(7, 'reservation')
    assert ref.settings['central_exclusion_generation'] == 7
    adapter.stop_preparation.assert_called_once_with(ref, 'reservation', standby=False)


def test_cancel_cleanup_preserves_requested_standby(pending):
    _, ref, adapter = pending
    assert leases.cleanup_preparation(7, 'reservation', standby=True)
    adapter.stop_preparation.assert_called_once_with(ref, 'reservation', standby=True)


def test_cancel_cleanup_does_not_report_unconfirmed_standby(pending):
    _, _, adapter = pending
    adapter.stop_preparation.return_value = SimpleNamespace(ok=True, data={'standby': False})
    assert not leases.cleanup_preparation(7, 'reservation', standby=True)


def test_cancel_uses_scoped_cleanup_and_never_falls_back(monkeypatch):
    from app.services import console_power
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = None
    @contextmanager
    def tx():
        yield conn
    ref = SimpleNamespace(method='remote_play_native', settings={'central_exclusion_enabled': True})
    monkeypatch.setattr(console_power, 'tx', tx)
    monkeypatch.setattr(console_power, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(console_power, 'should_standby', lambda *a: True)
    monkeypatch.setattr(console_power.agent_audit, 'record', lambda *a, **kw: None)
    monkeypatch.setattr(leases, '_ledger_exists', lambda *a: True)
    monkeypatch.setattr(leases, '_preparation_candidates', lambda *a, **kw: [{'generation': 7}])
    scoped = Mock(return_value=False)
    monkeypatch.setattr(leases, 'cleanup_preparation', scoped)
    generic = Mock()
    monkeypatch.setattr(console_power, 'get_adapter', generic)
    assert not console_power.standby_if_idle('console', 'reservation')
    scoped.assert_called_once_with(7, 'reservation', standby=True)
    generic.assert_not_called()


def test_offline_recovery_retries_without_releasing(monkeypatch, pending):
    conn, ref, adapter = pending
    adapter.stop_preparation.side_effect = [AdapterError('agent_unreachable', 'offline'), SimpleNamespace(ok=True)]
    release = Mock()
    monkeypatch.setattr(leases, 'release', release)
    assert not leases.recover_preparations('console')
    assert leases.recover_preparations('console')
    assert adapter.stop_preparation.call_count == 2
    release.assert_not_called()  # Só o adapter, após recibo, libera.


def test_cleanup_preserves_active_session(monkeypatch, pending):
    conn, ref, adapter = pending
    monkeypatch.setattr(leases, 'one', lambda c, sql, args=(): {'ledger': True} if 'to_regclass' in sql
                        else {'busy': True} if 'game_sessions' in sql else
                        dict(generation=7, console_id='console', agent_id='agent', binding='binding', reservation_id='reservation', attempt=1))
    assert not leases.cleanup_preparation(7, 'reservation')
    adapter.stop_preparation.assert_not_called()


def test_missing_original_generation_never_cleans_successor(monkeypatch, pending):
    conn, ref, adapter = pending
    monkeypatch.setattr(leases, 'one', lambda c, sql, args=(): {'ledger': True} if 'to_regclass' in sql else
                        {'confirmed': True} if 'confirmed_at is not null' in sql and args == (7, 'reservation') else None)
    monkeypatch.setattr(leases, '_preparation_candidates', lambda *a, **kw: [])
    assert leases.cleanup_preparation(7, 'reservation')
    adapter.stop_preparation.assert_not_called()


@pytest.mark.parametrize('raw', [
    'PS5: tela não reconhecida (jogo/outra tela); volte à tela inicial de Jogos.',
    'Prazo esgotado. Última falha: PS5: tela não reconhecida; token=segredo https://interno.invalid',
])
def test_player_message_is_allowlisted(raw):
    message = preparation.public_message(raw)
    assert 'tela inicial' in message
    assert 'segredo' not in message and 'https:' not in message


def test_unknown_player_error_never_exposes_raw_details():
    assert preparation.public_message('token=segredo em host privado') == 'O console ainda não ficou pronto. A equipe foi avisada.'


def test_reservation_end_terminates_even_while_agent_cleanup_is_pending(monkeypatch):
    from app.services import psapp_flow
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    r = dict(id='reservation', console_id='console', status='confirmed', starts_at=now-timedelta(minutes=1), ends_at=now)
    p = dict(id='prep', status='pending', last_message='PS5: tela não reconhecida')
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = [dict(console_id='console', rescheduled_from=None), r]
    monkeypatch.setattr(preparation.maintenance, 'lock', Mock())
    monkeypatch.setattr(preparation, '_row', lambda *a: p)
    monkeypatch.setattr(preparation, 'grace', lambda *a: timedelta(minutes=3))
    fail = Mock()
    monkeypatch.setattr(preparation, '_fail', fail)
    link_guard = Mock(side_effect=AssertionError('Reserva encerrada deve terminar antes da admissão PS App'))
    monkeypatch.setattr(psapp_flow, 'require_console_link', link_guard)
    assert preparation._claim(conn, r['id'], now) == 'failed'
    fail.assert_called_once()
    link_guard.assert_not_called()


def test_late_success_never_extends_ended_reservation(monkeypatch):
    from app.gamebridge.contract import AdapterResult
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    r = dict(id='reservation', console_id='console', starts_at=now-timedelta(minutes=1), ends_at=now)
    p = dict(id='prep', status='pending', last_message='aguardando')
    monkeypatch.setattr(preparation.agent_capacity, 'for_console', lambda *a: None)
    monkeypatch.setattr(preparation, 'console_ref', lambda *a: SimpleNamespace(settings={}))
    monkeypatch.setattr(preparation, 'grace', lambda *a: timedelta(minutes=3))
    fail, start_clock = Mock(), Mock()
    monkeypatch.setattr(preparation, '_fail', fail)
    monkeypatch.setattr(preparation, '_start_clock', start_clock)
    assert preparation._finish(Mock(), r, p, SimpleNamespace(simulated=False), AdapterResult(True, False), None, now) == 'failed'
    fail.assert_called_once()
    start_clock.assert_not_called()


@pytest.mark.parametrize('stage', ['reference', 'transport'])
def test_bad_lease_does_not_block_remaining_recoveries(monkeypatch, pending, caplog, stage):
    from app.services import consoles
    conn, ref, adapter = pending
    rows = [dict(generation=g, console_id=f'console-{g}', agent_id='agent', binding='binding', reservation_id=f'reservation-{g}', attempts=1)
            for g in (7, 8)]
    monkeypatch.setattr(leases, '_preparation_candidates', lambda c, console_id=None, **kw:
                        rows if not kw else [row for row in rows if row['generation'] == kw['generation']])
    if stage == 'reference':
        monkeypatch.setattr(consoles, 'console_ref', Mock(side_effect=[RuntimeError('token=segredo'), ref]))
    else:
        adapter.stop_preparation.side_effect = [RuntimeError('token=segredo'), SimpleNamespace(ok=True)]
    assert not leases.recover_preparations('console')
    assert adapter.stop_preparation.call_args.args[1] == 'reservation-8'
    assert 'segredo' not in caplog.text
    assert 'token=' not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_periodic_offline_recovery_is_spaced_and_retries(monkeypatch, pending):
    conn, ref, adapter = pending
    clock = [100.0]
    monkeypatch.setattr(leases, '_next_preparation_recovery', 0.0, raising=False)
    monkeypatch.setattr(leases.time, 'monotonic', lambda: clock[0])

    def offline(*a, **kw):
        clock[0] += 5  # O intervalo começa depois da chamada lenta.
        raise AdapterError('agent_unreachable', 'offline')

    adapter.stop_preparation.side_effect = offline
    assert not leases.recover_preparations()
    for instant in (105, 110, 134):
        clock[0] = instant
        leases.recover_preparations()
    assert adapter.stop_preparation.call_count == 1
    clock[0] = 135
    assert not leases.recover_preparations()
    assert adapter.stop_preparation.call_count == 2


def test_ensure_now_bypasses_periodic_recovery_cooldown(monkeypatch, pending):
    conn, ref, adapter = pending
    monkeypatch.setattr(leases, '_next_preparation_recovery', float('inf'), raising=False)
    monkeypatch.setattr(preparation, 'tx', leases.tx)
    conn.execute.return_value.fetchone.return_value = dict(console_id='console')
    attempt = Mock(return_value='pending')
    monkeypatch.setattr(preparation, '_ensure_now', attempt)
    for _ in range(2):
        assert preparation.ensure_now('reservation') == 'pending'
    assert adapter.stop_preparation.call_count == 4
    assert attempt.call_count == 2


@pytest.mark.parametrize('error', [False, True])
def test_prepare_binding_is_transient_but_generation_is_preserved(monkeypatch, error):
    from copy import deepcopy
    from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
    from app.gamebridge.contract import ConsoleRef
    adapter = NativePsnOrLanRemotePlayAdapter()
    ref = ConsoleRef('console', 'PS5', adapter.method, settings={'network_route': 'lan'})
    canonical = deepcopy(ref)
    canonical.settings['central_exclusion_generation'] = 7

    def call(target, action, payload):
        assert target.settings['_preparation_reservation_id'] == 'reservation'
        target.settings['central_exclusion_generation'] = 7
        if error:
            raise AdapterError('agent_unreachable', 'offline')
        return dict(ok=False, simulated=False, message='Em andamento.', data={'running': True})

    monkeypatch.setattr(adapter, '_call', call)
    if error:
        with pytest.raises(AdapterError):
            adapter.prepare_console(ref, {'reservation_id': 'reservation'})
    else:
        assert not adapter.prepare_console(ref, {'reservation_id': 'reservation'}).ok
    assert ref == canonical, 'Marcador transitório não pode descartar o preparo válido'
