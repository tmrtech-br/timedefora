import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from consoleagent.preparation_receipts import PreparationReceipts, ReceiptRejected


def test_unleased_receipt_is_durable_and_scoped(tmp_path):
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    journal = PreparationReceipts(tmp_path / 'journal')
    journal.begin('physical', scope)
    with pytest.raises(ReceiptRejected):
        journal.begin('physical', {**scope, 'reservation_id': 'other'})
    latest = {**scope, 'attempt': 2}
    journal.begin('physical', latest)
    with pytest.raises(ReceiptRejected):
        journal.confirm('physical', scope)
    journal.confirm('physical', latest)
    assert PreparationReceipts(tmp_path / 'journal').completed('physical', scope)
    assert PreparationReceipts(tmp_path / 'journal').completed('physical', latest)
    with pytest.raises(ReceiptRejected):
        PreparationReceipts(tmp_path / 'journal').begin('physical', scope)


def test_corrupt_journal_fails_closed(tmp_path):
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    journal = PreparationReceipts(tmp_path / 'journal')
    journal.begin('physical', scope)
    next((tmp_path / 'journal').iterdir()).write_text('{', encoding='utf-8')
    with pytest.raises(ReceiptRejected):
        journal.completed('physical', scope)


def test_competing_reservations_do_not_share_physical_console(tmp_path):
    journal = PreparationReceipts(tmp_path / 'journal')
    barrier = Barrier(2)
    def begin(reservation):
        barrier.wait(timeout=5)
        try:
            journal.begin('physical', {'console_id': 'console', 'reservation_id': reservation, 'attempt': 1})
            return True
        except ReceiptRejected:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(begin, ['first', 'second']))
    assert sorted(results) == [False, True]


def test_another_journal_instance_cannot_take_inflight_console(tmp_path):
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    first = PreparationReceipts(tmp_path / 'journal')
    second = PreparationReceipts(tmp_path / 'journal')
    first.begin('physical', scope)
    with pytest.raises(ReceiptRejected):
        second.begin('physical', scope)
    first.confirm('physical', scope)


def test_manual_resolution_is_not_cleanup_and_rejects_late_prepare(tmp_path):
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    journal = PreparationReceipts(tmp_path / 'journal')
    journal.resolve_manually('physical', scope)
    assert not journal.completed('physical', scope)
    with pytest.raises(ReceiptRejected):
        journal.begin('physical', scope)


def test_wrong_manual_resolution_keeps_inflight_lock(tmp_path):
    scope = {'console_id': 'console', 'reservation_id': 'reservation', 'attempt': 1}
    journal = PreparationReceipts(tmp_path / 'journal')
    journal.begin('physical', scope)
    with pytest.raises(ReceiptRejected):
        journal.resolve_manually('physical', {**scope, 'reservation_id': 'other'})
    with pytest.raises(ReceiptRejected):
        PreparationReceipts(tmp_path / 'journal').begin('physical', scope)
    journal.confirm('physical', scope)
