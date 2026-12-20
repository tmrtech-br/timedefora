from unittest.mock import MagicMock

from app.core import db


def test_failure_after_commit_is_logged_without_secrets_and_other_actions_run(monkeypatch, caplog):
    conn = MagicMock()
    pool = MagicMock()
    pool.connection.return_value.__enter__.return_value = conn
    monkeypatch.setattr(db, 'get_pool', lambda: pool)
    monkeypatch.setattr(db.settings, 'db_tx_slow_log_seconds', 0)
    completed = []

    def fail():
        raise RuntimeError('secret-provider-token')

    with db.tx() as active:
        db.after_commit(active, fail)
        db.after_commit(active, lambda: completed.append(True))

    assert completed == [True]
    assert 'pós-commit' in caplog.text
    assert 'secret-provider-token' not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
