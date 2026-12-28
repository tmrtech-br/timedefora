"""Ausência de candidato não constitui prova de limpeza de preparo."""
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from app.services import operational_leases as leases


@pytest.mark.parametrize('ledger,candidates', [(False, []), (True, [])])
def test_missing_cleanup_evidence_is_not_success(monkeypatch, ledger, candidates):
    @contextmanager
    def tx():
        yield Mock()

    monkeypatch.setattr(leases, 'tx', tx)
    monkeypatch.setattr(leases, '_ledger_exists', lambda conn: ledger)
    monkeypatch.setattr(leases, '_preparation_candidates', lambda *args, **kwargs: candidates)
    monkeypatch.setattr(leases, 'one', lambda *args, **kwargs: None)
    assert leases.cleanup_preparation(7, 'reservation') is False


def test_recorded_receipt_makes_retry_idempotent(monkeypatch):
    @contextmanager
    def tx():
        yield Mock()

    monkeypatch.setattr(leases, 'tx', tx)
    monkeypatch.setattr(leases, '_ledger_exists', lambda conn: True)
    monkeypatch.setattr(leases, '_preparation_candidates', lambda *args, **kwargs: [])
    monkeypatch.setattr(leases, 'one', lambda conn, sql, args: {'ok': 1} if args == (7, 'reservation') else None)
    assert leases.cleanup_preparation(7, 'reservation') is True
    assert leases.cleanup_preparation(8, 'reservation') is False
    assert leases.cleanup_preparation(7, 'other') is False
