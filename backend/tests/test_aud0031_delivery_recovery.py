from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest

from app.core import timeutil
from app.core.db import one, tx
from app.services import notifications
from conftest import make_user
from test_notificacoes import _entrega, _status


@pytest.fixture
def delivery(monkeypatch):
    monkeypatch.setattr(notifications, '_template', lambda *a: {
        'subject': 's', 'body_text': 't', 'body_html': ''})
    user = make_user('aud0031')
    return _entrega(user, 'pending', timeutil.now() - timedelta(minutes=1), 'aud0031')


def test_template_exception_does_not_stop_batch(delivery, monkeypatch):
    def broken(*args):
        raise RuntimeError('template unavailable')
    monkeypatch.setattr(notifications, '_template', broken)
    assert notifications.process_deliveries() == {'sent': 0, 'failed': 1}
    assert _status(delivery['id'])['status'] == 'failed'


def test_unexpected_failure_logs_frames_without_exception_message(delivery, monkeypatch, caplog):
    def broken(*args):
        raise RuntimeError('private-address@example.invalid secret-code-123')
    monkeypatch.setattr(notifications, '_template', broken)
    assert notifications.process_deliveries() == {'sent': 0, 'failed': 1}
    records = [r for r in caplog.records if r.name == 'locaplay.notifications']
    assert records
    message = records[0].getMessage()
    assert 'RuntimeError' in message
    assert 'test_aud0031_delivery_recovery.py:' in message and ':broken' in message
    assert 'private-address' not in message and 'secret-code' not in message
    assert records[0].exc_info is None


def test_crash_after_claim_and_lease_expiry(delivery, monkeypatch):
    def crash(*args):
        raise SystemExit('crash')
    monkeypatch.setattr(notifications, 'send_email', crash)
    with pytest.raises(SystemExit):
        notifications.process_deliveries()
    assert _status(delivery['id'])['status'] == 'sending'
    calls = []
    monkeypatch.setattr(notifications, 'send_email', lambda *a: calls.append(a) or 'pid')
    assert notifications.process_deliveries() == {'sent': 0, 'failed': 0}
    timeutil.set_now(timeutil.now() + notifications.SENDING_LEASE)
    assert notifications.process_deliveries() == {'sent': 1, 'failed': 0}
    assert len(calls) == 1


def test_expired_final_claim_no_longer_blocks_deletion(delivery):
    with tx() as conn:
        conn.execute("update notification_deliveries set status='sending', attempts=max_attempts where id=%s",
                     (delivery['id'],))
    assert notifications.process_deliveries() == {'sent': 0, 'failed': 0}
    assert _status(delivery['id'])['status'] == 'failed'


def test_workers_do_not_duplicate_even_after_lease_expiry(delivery, monkeypatch):
    entered, release = Event(), Event()
    calls = []
    def slow(*args):
        calls.append(args)
        entered.set()
        assert release.wait(10)
        return 'pid'
    monkeypatch.setattr(notifications, 'send_email', slow)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(notifications.process_deliveries)
        try:
            assert entered.wait(10)
            timeutil.set_now(timeutil.now() + notifications.SENDING_LEASE + timedelta(seconds=1))
            second = executor.submit(notifications.process_deliveries)
            assert second.result(timeout=5) == {'sent': 0, 'failed': 0}
        finally:
            release.set()
        assert first.result(timeout=5) == {'sent': 1, 'failed': 0}
    assert len(calls) == 1


@pytest.mark.parametrize('receipt', ['accepted-pid', None])
def test_failed_sent_write_preserves_receipt_and_continues(delivery, monkeypatch, receipt):
    user = make_user('aud0031_second')
    second = _entrega(user, 'pending', timeutil.now(), 'aud0031-second')
    calls = []
    monkeypatch.setattr(notifications, 'send_email', lambda *a: calls.append(a) or receipt)
    # A real DB error aborts the item's transaction after the provider accepts.
    with tx() as conn:
        conn.execute("""create function aud0031_fail_sent() returns trigger language plpgsql as $$
            begin if NEW.status='sent' then raise exception 'sent write unavailable'; end if; return NEW; end $$""")
        conn.execute('create trigger aud0031_fail_sent before update on notification_deliveries '
                     'for each row execute function aud0031_fail_sent()')
    try:
        assert notifications.process_deliveries() == {'sent': 0, 'failed': 2}
    finally:
        with tx() as conn:
            conn.execute('drop trigger aud0031_fail_sent on notification_deliveries')
            conn.execute('drop function aud0031_fail_sent()')
    with tx() as conn:
        saved = one(conn, 'select provider_message_id, sent_at from notification_deliveries where id=%s',
                    (delivery['id'],))
        assert saved['provider_message_id'] == receipt
        assert saved['sent_at'] is not None
    timeutil.set_now(timeutil.now() + timedelta(minutes=10))
    assert notifications.process_deliveries() == {'sent': 2, 'failed': 0}
    assert len(calls) == 2
    assert _status(second['id'])['status'] == 'sent'


def test_database_outage_after_accept_uses_resend_dedupe(delivery, monkeypatch):
    from app.services import email_provider
    user = make_user('aud0031_outage')
    second = _entrega(user, 'pending', timeutil.now(), 'aud0031-outage')
    monkeypatch.setattr(notifications.settings, 'email_provider', 'resend')
    monkeypatch.setattr(email_provider.settings, 'resend_api_key', 'test-placeholder')
    accepted, requests = {}, []

    class Response:
        status_code = 200
        def json(self):
            return {'id': 'resend-receipt'}

    def post(url, *, headers, json, timeout):
        key = headers['Idempotency-Key']
        requests.append(key)
        if key in accepted:
            assert accepted[key] == json
        accepted[key] = json
        return Response()

    monkeypatch.setattr(email_provider.httpx, 'post', post)
    with tx() as conn:
        conn.execute("""create function aud0031_fail_write() returns trigger language plpgsql as $$
            begin if NEW.status in ('sent','failed') then raise exception 'database unavailable';
            end if; return NEW; end $$""")
        conn.execute('create trigger aud0031_fail_write before update on notification_deliveries '
                     'for each row execute function aud0031_fail_write()')
    try:
        assert notifications.process_deliveries() == {'sent': 0, 'failed': 2}
        assert _status(delivery['id'])['status'] == 'sending'
        assert _status(second['id'])['status'] == 'sending'
    finally:
        with tx() as conn:
            conn.execute('drop trigger aud0031_fail_write on notification_deliveries')
            conn.execute('drop function aud0031_fail_write()')
    timeutil.set_now(timeutil.now() + notifications.SENDING_LEASE)
    assert notifications.process_deliveries() == {'sent': 2, 'failed': 0}
    assert requests.count(f"notification/{delivery['id']}") == 2
    assert requests.count(f"notification/{second['id']}") == 2
    assert len(accepted) == 2
