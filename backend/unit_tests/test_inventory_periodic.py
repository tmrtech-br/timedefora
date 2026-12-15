"""O agendador enumera em transação curta, despacha fora dela e falha sem segredos."""
from contextlib import contextmanager
from unittest.mock import Mock

from app.services import psapp_inventory as inventory


def test_dispatch_closes_enumeration_transaction_first(monkeypatch):
    active = []
    @contextmanager
    def transaction():
        active.append(True)
        try:
            yield object()
        finally:
            active.pop()
    monkeypatch.setattr(inventory, 'tx', transaction)
    monkeypatch.setattr(inventory, 'get_settings', lambda conn: {'psapp_link_enabled': True})
    query = Mock(return_value=[{'console_id': 'a'}, {'console_id': 'b'}])
    monkeypatch.setattr(inventory, 'all_', query)
    called = []
    def launch(console_id, *, proactive):
        assert not active
        assert proactive
        called.append(console_id)
        return console_id == 'a'  # b sem vaga: não foi despachado
    monkeypatch.setattr(inventory, 'ensure_fresh_background', launch)
    assert inventory.refresh_due() == 1
    assert called == ['a', 'b']
    assert query.call_args.args[-1] == (180, 12)


def test_scheduler_failure_is_safe_and_does_not_escape(monkeypatch, caplog):
    @contextmanager
    def unavailable():
        raise RuntimeError('token=SECRET')
        yield
    monkeypatch.setattr(inventory, 'tx', unavailable)
    assert inventory.refresh_due() == 0
    assert 'RuntimeError' in caplog.text
    assert 'SECRET' not in caplog.text
