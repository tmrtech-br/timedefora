"""Recuperação anterior ao claim, sem banco ou console real."""
from contextlib import contextmanager
from unittest.mock import Mock

from app.services import preparation, operational_leases


def test_waiting_reservation_recovers_detection_before_claim(monkeypatch):
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'console_id': 'console'}

    @contextmanager
    def transaction():
        yield conn

    monkeypatch.setattr(preparation, 'tx', transaction)
    monkeypatch.setattr(operational_leases, 'recover_preparations', Mock())
    monkeypatch.setattr(operational_leases, 'recover_unleased_preparations', Mock())
    events = []
    monkeypatch.setattr(operational_leases, 'recover_orphans',
                        lambda console_id, **kw: events.append((console_id, kw)))

    def claim(reservation_id):
        assert events == [('console', {'waiting_reservation_id': reservation_id})]
        return 'pending'

    monkeypatch.setattr(preparation, '_ensure_now', claim)
    assert preparation.ensure_now('reservation') == 'pending'


def test_unleased_recovery_failure_does_not_skip_orphan_recovery(monkeypatch):
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'console_id': 'console'}
    @contextmanager
    def transaction():
        yield conn
    monkeypatch.setattr(preparation, 'tx', transaction)
    monkeypatch.setattr(operational_leases, 'recover_preparations', Mock())
    monkeypatch.setattr(operational_leases, 'recover_unleased_preparations', Mock(side_effect=RuntimeError('offline')))
    orphans = Mock()
    monkeypatch.setattr(operational_leases, 'recover_orphans', orphans)
    monkeypatch.setattr(preparation, '_ensure_now', lambda *_: 'pending')
    assert preparation.ensure_now('reservation') == 'pending'
    assert orphans.call_count == 2
    orphans.assert_called_with('console', waiting_reservation_id='reservation')


def test_timeout_explains_previous_operation_without_exposing_raw_details():
    message = preparation.public_message(
        'Prazo de preparação esgotado. Último andamento: Console ou conta ocupado; '
        'aguarde a limpeza confirmada da operação anterior. token=segredo')
    assert 'operação anterior' in message
    assert 'segredo' not in message
